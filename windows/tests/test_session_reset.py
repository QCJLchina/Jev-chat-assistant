"""New-session reset keeps settings while clearing in-memory work."""
import time

from jev_windows import task_controller as module
from jev_windows.config import AppConfig
from jev_windows.models import ChatSnapshot, Message, Rect
from test_task_controller import rig, join


def test_reset_session_bridge(api, monkeypatch):
    monkeypatch.setattr(AppConfig, "load", classmethod(lambda cls: api.settings))
    monkeypatch.setattr(module, "load_api_key", lambda: "fixture-key")
    snapshot = ChatSnapshot("fixture", [Message("other", "hello")], "hello")
    monkeypatch.setattr(module.workflow.AnalysisService, "capture", lambda *a, **k: snapshot)
    api.settings.chat_rect = Rect(0, 0, 800, 600)
    api.settings.selection_mode = "screen"
    rect_before = api.settings.chat_rect
    assert api.analyze()["ok"] is True
    for _ in range(100):
        if api.get_progress()["review_id"]:
            break
        time.sleep(0.01)
    assert api.get_progress()["review_id"]
    reset = api.reset_session()
    assert reset["ok"] is True
    progress = api.get_progress(-1)
    assert progress["review_id"] is None
    assert progress["task_id"] is None
    assert progress["stage_timings"] == {}
    assert api.settings.chat_rect == rect_before


def test_reset_session_refuses_during_calibration(api):
    api._set_progress(phase="calibrating")
    result = api.reset_session()
    assert result["ok"] is False


def test_stale_publish_after_invalidate_is_ignored(rig, monkeypatch):
    monkeypatch.setattr(module, "load_api_key", lambda: "key")
    from test_review_workflow import prepare

    task = prepare(rig)
    join(rig.workers[-1])
    rig.controller.invalidate()
    stale = module.Job(rig.settings, "en", "text", {}, "key", "", None, review=True)
    stale.task_id = task
    rig.controller.publish(stale, suggestions=[{"text": "stale", "probability": None, "confidence": None, "recommended": False}])
    assert rig.progress.get("suggestions") == []
