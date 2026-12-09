"""Make each app importable from the repo root without installing it."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

for name in ("pir", "mosaic", "photoapp"):
    path = str(ROOT / name)
    if path not in sys.path:
        sys.path.insert(0, path)
