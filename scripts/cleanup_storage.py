"""Weekly Studio Cleanup: purge temporary video/audio files and cap JSON log lengths."""

from __future__ import annotations

import shutil

from config import (
    BLUESKY_POSTED_JSON,
    DATA_DIR,
    PINTEREST_POSTED_JSON,
    POSTED_HISTORY_JSON,
    TMP_DIR,
    load_json,
    save_json,
)


def run_cleanup() -> None:
    if TMP_DIR.exists():
        for child in TMP_DIR.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    for json_path in (
        POSTED_HISTORY_JSON,
        BLUESKY_POSTED_JSON,
        PINTEREST_POSTED_JSON,
        DATA_DIR / "replied_comments.json",
    ):
        if json_path.exists():
            data = load_json(json_path, [])
            if isinstance(data, list) and len(data) > 2000:
                save_json(json_path, data[-2000:])

    print("[cleanup_storage] Studio temp media purged and JSON logs bounded.")


if __name__ == "__main__":
    run_cleanup()
