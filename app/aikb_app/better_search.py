"""Search by meaning, offered while AIKB is set up: a ticked box, then one download while the window is already in use.

Nothing is downloaded unless the person left the box ticked or asks for it later. The wish is kept, so a download
that was cut short starts again the next time AIKB opens.
"""
from __future__ import annotations

import threading

from aikb_app import platform_dirs, semantic

MEGABYTES = 135
_lock = threading.Lock()
_running: threading.Thread | None = None
_result: dict[str, str] | None = None


def offer() -> int | None:
    """How many megabytes to offer, or None when there is nothing to download."""
    return MEGABYTES if semantic.download_status()["status"] == "missing" else None


def want(yes: bool) -> None:
    config = platform_dirs.load_config()
    if (config.get("search_model") == "wanted") == yes:
        return
    config.pop("search_model", None)
    if yes:
        config["search_model"] = "wanted"
    platform_dirs.save_config(config)


def begin() -> None:
    """Download in the background if it was asked for and is not here yet."""
    global _running, _result
    failed = _result is not None and _result["status"] == "error"  # also when the files came but could not be used
    if platform_dirs.load_config().get("search_model") != "wanted" or offer() is None and not failed:
        return
    with _lock:
        if _running and _running.is_alive():
            return
        _result = None
        _running = threading.Thread(target=_download, name="search-model", daemon=True)
        _running.start()


def _download() -> None:
    global _result
    result = semantic.download_model()
    _result = None if result["status"] == "busy" else result  # another AIKB window is already on it


def status() -> dict[str, str]:
    """As semantic.download_status, plus how the background download is doing."""
    if _running and _running.is_alive():
        return {"status": "downloading", "message": f"Downloading {MEGABYTES} MB. You can keep working."}
    now = semantic.download_status()
    if _result and _result["status"] == "error" and platform_dirs.load_config().get("search_model") == "wanted":
        return {**_result, "asked": "yes"}
    return now


class BetterSearchOwner:
    def search_model_choice(self, choice: str) -> dict[str, str]:
        """'again' starts the download once more; 'later' stops asking. Settings can still download it."""
        try:
            want(choice == "again")
        except OSError:
            return {"status": "error", "message": "AIKB could not remember that. Try again."}
        begin()
        return status()
