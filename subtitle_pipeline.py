#!/usr/bin/env python3
"""Compatibility wrapper for the shared core pipeline package."""

from __future__ import annotations

import sys
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parent
_CORE_SRC = _REPO_ROOT / "packages" / "core" / "src"
if _CORE_SRC.exists():
    core_src = str(_CORE_SRC)
    if core_src not in sys.path:
        sys.path.insert(0, core_src)

from subtitle_pipeline_core.pipeline import *  # noqa: F401,F403


if __name__ == "__main__":
    from subtitle_pipeline_core.pipeline import main

    raise SystemExit(main())
