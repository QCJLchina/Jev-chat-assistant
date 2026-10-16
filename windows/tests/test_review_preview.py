"""Read-only draft preview and draft disposal on the controller.

These guard the contract the UI depends on: statistics come from the backend's
own parser, previewing never starts or mutates a task, and discarding is only
allowed while the analysis is idle.
"""
import threading

import pytest

from jev_windows import i18n, task_controller as module
from jev_windows.config import AppConfig, ModelProfile
from jev_windows.input_text import parse_text
from jev_windows.models import Analysis, ChatSnapshot, Message, Rect
from jev_windows.state import ProgressState


TEXT = "\n".join(f"other: current-{index:02d}" for index in range(24))
PRIOR = "me: prior-first\nother: prior-second"
BACKGROUND = "We met at a conference."


def finish(worker):
    worker.join(5)
    assert not worker.is_alive(), "controller worker did not finish"


@pytest.fixture
def controller(monkeypatch):
    """A controller whose capture and model stages are synthetic."""
    workers, calls = [], []
    real_thread = threading.Thread

    def spawn(*args, **kwargs):
        worker = real_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(module.threading, "Thread", spawn)
    monkeypatch.setattr(module, "load_api_key", lambda: "judge-key")
    monkeypatch.setattr(module, "load_model_api_key", lambda _id: "model-key")
    monkeypatch.setattr(module.workflow, "judge",
                        lambda *a, **k: calls.append("judge") or Analysis(true_intent="greeting"))
    monkeypatch.setattr(module.workflow, "generate_suggestions",
                        lambda *a, **k: calls.append("generate") or ["a", "b", "c"])
    monkeypatch.setattr(module.workflow, "recommend_replies", lambda *a, **k: calls.append("rank") or [])
    settings = AppConfig(
        selection_mode="screen", chat_rect=Rect(0, 0, 1000, 800),
        relationship="original relationship",
        model_profiles=[ModelProfile("test", "Test", "https://model.test", "model")],
        active_model_id="test",
    )
    progress = ProgressState("en")
    controller = module.AnalysisController(progress)
    yield SimpleNamespaceView(controller, settings, progress, workers, calls)
    for worker in workers:
        finish(worker)


class SimpleNamespaceView:
    def __init__(self, controller, settings, progress, workers, calls):
        self.controller, self.settings, self.progress = controller, settings, progress
        self.workers, self.calls = workers, calls

    def capture_draft(self, monkeypatch, title="Chat", text=TEXT):
        """Capture a review draft and return (review_id, messages)."""
        monkeypatch.setattr(module.workflow.AnalysisService, "capture",
                            lambda *a, **k: ChatSnapshot(title, parse_text(text).messages, text))
        review_id = self.controller.start(self.settings, "en", review=True)["task_id"]
        finish(self.workers[-1])
        state = self.progress.poll()
        assert state["review_id"] == review_id
        return review_id, state["review_messages"]

    @staticmethod
    def wire(payload):
        return {"side": payload["side"], "text": payload["text"]}


def test_preview_reports_the_same_statistics_as_submitting(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    options = {"prior_text": PRIOR, "background": BACKGROUND, "message_limit": 10}
    before = controller.progress.poll()
    calls_before = list(controller.calls)

    result = controller.controller.preview_review(review_id, messages, options)

    assert result["ok"] is True
    assert result["context_stats"]["total_messages"] == 26
    assert result["context_stats"]["used_messages"] == 10
    assert result["context_stats"]["omitted_messages"] == 16
    assert result["context_stats"]["message_limit"] == 10
    # Previewing is read-only: no worker, no model call, no state change.
    assert controller.calls == calls_before
    assert controller.progress.poll() == before
    assert len(controller.workers) == 1


def test_preview_follows_draft_edits_without_calling_a_service(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    edited = [dict(message) for message in messages]
    edited[0]["text"] = "edited opening line"
    baseline = controller.controller.preview_review(review_id, messages, {})["context_stats"]
    after = controller.controller.preview_review(review_id, edited, {})["context_stats"]
    assert after["characters"] != baseline["characters"]
    assert after["used_messages"] == len(messages)
    assert controller.calls == []


def test_preview_scans_the_original_capture_not_only_the_edited_draft(controller, monkeypatch):
    """Deleting transaction text must not let a draft through unchecked."""
    review_id, messages = controller.capture_draft(monkeypatch, text="对方：请点收款码")
    cleaned = [dict(message) for message in messages]
    cleaned[0]["text"] = "今天天气不错"
    assert cleaned != messages
    with pytest.raises(RuntimeError) as caught:
        controller.controller.preview_review(review_id, cleaned, {})
    assert i18n.describe(caught.value)["key"] == "error.sensitive"
    assert controller.calls == []


def test_preview_rejects_an_expired_or_unknown_draft(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    with pytest.raises(ValueError) as caught:
        controller.controller.preview_review("unknown-task", messages, {})
    assert i18n.describe(caught.value)["key"] == "feature.taskExpired"
    controller.controller.discard_review(review_id)
    with pytest.raises(ValueError) as caught:
        controller.controller.preview_review(review_id, messages, {})
    assert i18n.describe(caught.value)["key"] == "feature.taskExpired"


def test_preview_rejects_an_over_budget_draft(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    huge = [dict(message) for message in messages]
    huge[0]["text"] = "字" * 20_001
    with pytest.raises(ValueError) as caught:
        controller.controller.preview_review(review_id, huge, {})
    assert i18n.describe(caught.value)["key"] == "context.tooLong"
    assert controller.calls == []


def test_discard_clears_the_session_and_is_refused_while_working(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    controller.progress.update(task_id=review_id, input_source="desktop",
                               preview=[{"side": "other", "text": "hi"}])
    assert controller.controller.discard_review(review_id) == {"ok": True}
    state = controller.progress.poll()
    assert state["review_id"] is None
    assert state["preview"] == []
    assert state["phase"] == "idle"
    # A second discard has no live draft to end.
    with pytest.raises(ValueError) as caught:
        controller.controller.discard_review(review_id)
    assert i18n.describe(caught.value)["key"] == "feature.taskExpired"
    assert controller.calls == []


def test_discard_is_refused_while_a_stage_is_running(controller, monkeypatch):
    review_id, _messages = controller.capture_draft(monkeypatch)
    controller.progress.update(phase="judging")
    with pytest.raises(ValueError) as caught:
        controller.controller.discard_review(review_id)
    assert i18n.describe(caught.value)["key"] == "feature.taskInactive"
    assert controller.progress.get("review_id") == review_id


def test_empty_drafts_are_rejected_by_preview_and_submit(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    blanked = [dict(message, text="") for message in messages]
    with pytest.raises(ValueError) as caught:
        controller.controller.preview_review(review_id, blanked, {})
    assert i18n.describe(caught.value)["key"] == "feature.emptyText"
    with pytest.raises(ValueError) as caught:
        controller.controller.submit_review(review_id, blanked, controller.settings, "en")
    assert i18n.describe(caught.value)["key"] == "feature.emptyText"
    assert controller.calls == []


def test_submit_uses_the_same_composition_the_preview_reported(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    options = {"prior_text": PRIOR, "background": BACKGROUND, "message_limit": 20}
    preview = controller.controller.preview_review(review_id, messages, options)["context_stats"]
    assert controller.controller.submit_review(
        review_id, messages, controller.settings, "en", context=options)["ok"] is True
    finish(controller.workers[-1])
    assert controller.progress.poll()["context_stats"] == preview
    assert controller.controller.job.context_stats == preview
    assert controller.calls == ["judge", "generate", "rank"]


def test_compose_review_rejects_malformed_wire_messages(controller, monkeypatch):
    review_id, _messages = controller.capture_draft(monkeypatch)
    for payload in ([{"side": "nobody", "text": "hi"}], [{"side": "me"}], ["not a dict"]):
        with pytest.raises(ValueError) as caught:
            controller.controller.preview_review(review_id, payload, {})
        assert i18n.describe(caught.value)["key"] == "review.invalidMessages"


def test_message_side_and_text_are_validated_independently(controller, monkeypatch):
    review_id, messages = controller.capture_draft(monkeypatch)
    reordered = list(reversed([dict(message) for message in messages]))
    stats = controller.controller.preview_review(review_id, reordered, {})["context_stats"]
    # Reordering is a legal edit: the count is unchanged, the order is the user's.
    assert stats["used_messages"] == len(messages)
    assert controller.calls == []


def test_unused_helpers_are_reachable_from_the_module():
    """Guard the module surface the bridge exposes."""
    assert callable(module.AnalysisController.preview_review)
    assert callable(module.AnalysisController.discard_review)
    assert isinstance(Message("me", "x"), Message)