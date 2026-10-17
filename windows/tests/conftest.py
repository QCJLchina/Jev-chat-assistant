import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WINDOWS_DIR = ROOT / "windows"
for path in (ROOT, WINDOWS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

pytest_plugins = ["test_task_controller"]


@pytest.fixture(autouse=True)
def isolate_settings_directory(tmp_path, monkeypatch):
    """Keep every test's settings writes out of the user's application data."""
    from jev_windows import config

    monkeypatch.setattr(config, "config_dir", lambda: tmp_path / "settings")


@pytest.fixture
def api(tmp_path, monkeypatch):
    from jev_windows import app, config
    from jev_windows.models import Rect

    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    settings = config.AppConfig(language="zh-CN", relationship="朋友（不翻译）", chat_rect=Rect(0, 0, 800, 600))
    settings.save()
    return app.DesktopApi()
