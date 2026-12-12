"""Kokoro-ONNX native English voiceover generator for 5 Reels channels."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Tuple

import soundfile as sf

from config import MODELS_DIR, TMP_DIR

SUPPORTED_VOICES = ("af_heart", "am_michael", "af_bella", "bm_george", "bm_lewis")


def synthesize_voiceover(
    text: str,
    voice: str,
    out_wav: Path,
    speed: float = 1.04,
) -> Tuple[Path, float]:
    """Generate WAV using kokoro-onnx and return (wav_path, duration_seconds)."""
    chosen_voice = voice if voice in SUPPORTED_VOICES else "af_heart"
    model_path = Path(
        os.environ.get("KOKORO_MODEL_PATH", str(MODELS_DIR / "kokoro-v1.0.onnx"))
    )
    voices_path = Path(
        os.environ.get("KOKORO_VOICES_PATH", str(MODELS_DIR / "voices-v1.0.bin"))
    )

    if not model_path.exists() or not voices_path.exists():
        raise FileNotFoundError(
            f"Kokoro model files not found ({model_path}, {voices_path}). "
            "Download kokoro-v1.0.onnx and voices-v1.0.bin in workflow step."
        )

    from kokoro_onnx import Kokoro  # lazy import so syntax checks work anywhere

    kokoro = Kokoro(str(model_path), str(voices_path))
    samples, sample_rate = kokoro.create(
        text, voice=chosen_voice, speed=speed, lang="en-us"
    )
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), samples, sample_rate)
    duration = float(len(samples)) / float(sample_rate)
    return out_wav, round(duration, 2)


if __name__ == "__main__":
    sample_out = TMP_DIR / "tts_test.wav"
    print(f"Kokoro voices configured: {', '.join(SUPPORTED_VOICES)} -> {sample_out}")
