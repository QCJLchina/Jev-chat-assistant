"""Re-export of the calibrated question set, which now lives in the app package.

The shipped application imports ``jev_windows.questions`` directly. The
calibration scripts under ``tools/jev`` still add this directory to ``sys.path``
and import ``questions`` as a top-level module, so this shim keeps a single
source of truth for both entry points.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "windows"))

from jev_windows.questions import (  # noqa: E402,F401
    JUDGE_QUESTIONS,
    build_rank_question,
    build_state,
)

__all__ = ["JUDGE_QUESTIONS", "build_rank_question", "build_state"]