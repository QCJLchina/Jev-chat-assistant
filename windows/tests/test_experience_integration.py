"""Timing integration uses synthetic services."""
from test_task_controller import rig, join
from test_review_workflow import prepare, confirm


def test_review_idle_has_no_active_stage(rig, monkeypatch):
    monkeypatch.setattr("jev_windows.task_controller.load_api_key", lambda: "key")
    task = prepare(rig)
    join(rig.workers[-1])
    assert rig.progress.poll(-1)["active_stage"] is None
    confirm(rig, task)
    join(rig.workers[-1])
    assert rig.progress.poll(-1)["active_stage"] is None


def test_session_invalidation_clears_timings(rig, monkeypatch):
    monkeypatch.setattr("jev_windows.task_controller.load_api_key", lambda: "key")
    task = prepare(rig)
    confirm(rig, task)
    join(rig.workers[-1])
    rig.controller.invalidate()
    state = rig.progress.poll(-1)
    assert state["stage_timings"] == {}
    assert state["active_stage"] is None
    assert state["active_stage_elapsed_ms"] == 0
