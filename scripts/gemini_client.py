"""Gemini API client for Repo 2 enforcing JSON Guard and multi-key rotation."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import requests

from config import DEFAULT_GEMINI_MODEL

GEMINI_ENDPOINT_TMPL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)


def collect_api_keys() -> List[str]:
    raw_keys: List[str] = []
    multi = os.environ.get("GEMINI_API_KEYS", "")
    if multi:
        raw_keys.extend([k.strip() for k in multi.split(",") if k.strip()])
    for env_name in ("GEMINI_API_KEY", "GEMINI_API_KEY_4", "GEMINI_API_KEY_5"):
        val = os.environ.get(env_name, "").strip()
        if val:
            raw_keys.append(val)

    seen = set()
    unique: List[str] = []
    for k in raw_keys:
        if k not in seen:
            seen.add(k)
            unique.append(k)
    return unique


def _extract_json(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


class GeminiClient:
    def __init__(self, model: Optional[str] = None, timeout: int = 45) -> None:
        self.model = model or DEFAULT_GEMINI_MODEL
        self.timeout = timeout
        self.keys = collect_api_keys()
        self._cursor = 0

    def has_keys(self) -> bool:
        return len(self.keys) > 0

    def _next_keys(self) -> List[str]:
        if not self.keys:
            return []
        seq = self.keys[self._cursor :] + self.keys[: self._cursor]
        self._cursor = (self._cursor + 1) % len(self.keys)
        return seq

    def generate_json(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        max_output_tokens: int = 1536,
        temperature: float = 0.4,
    ) -> Dict[str, Any]:
        """Enforces thinkingBudget=0, maxOutputTokens >= 1024, and responseMimeType='application/json'."""
        keys = self._next_keys()
        if not keys:
            raise RuntimeError("No Gemini API keys configured.")

        safe_tokens = max(int(max_output_tokens), 1024)
        payload: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": safe_tokens,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        model_candidates: List[str] = []
        for m in (self.model, "gemini-3.1-flash-lite-preview"):
            if m and m not in model_candidates:
                model_candidates.append(m)

        last_err: Optional[Exception] = None
        for model_name in model_candidates:
            url = GEMINI_ENDPOINT_TMPL.format(model=model_name)
            for idx, api_key in enumerate(keys):
                try:
                    resp = requests.post(
                        url,
                        params={"key": api_key},
                        json=payload,
                        timeout=self.timeout,
                    )
                    if resp.status_code in (429, 403, 500, 503):
                        last_err = RuntimeError(f"HTTP {resp.status_code} ({model_name}) on key #{idx + 1}")
                        time.sleep(0.8)
                        continue
                    resp.raise_for_status()
                    body = resp.json()
                    raw = (
                        body.get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [{}])[0]
                        .get("text", "")
                    )
                    return _extract_json(raw)
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.5)

        raise RuntimeError(f"All Gemini keys failed: {last_err}")
