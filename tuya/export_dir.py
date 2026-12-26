"""Where the private Tuya export lives (device_ids, local_keys, MACs, coordinates). Never in this repo.

Order: TUYA_EXPORT_DIR, then <repo>/private/tuya (checkout of a private repo), then tuya/tuya_export (git-ignored).
"""

import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _find():
    if os.environ.get("TUYA_EXPORT_DIR"):
        return Path(os.environ["TUYA_EXPORT_DIR"]).expanduser()
    private = _HERE.parent / "private" / "tuya"
    return private if private.is_dir() else _HERE / "tuya_export"


EXPORT_DIR = _find()
HA_DIR = EXPORT_DIR / "ha"
