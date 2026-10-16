import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
WINDOWS_DIR = ROOT / "windows"
for path in (ROOT, WINDOWS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


@pytest.fixture(autouse=True)
def isolate_settings_directory(tmp_path, monkeypatch):
    """Keep every test's settings writes out of the user's application data."""
    from jev_windows import config

    monkeypatch.setattr(config, "config_dir", lambda: tmp_path / "settings")
