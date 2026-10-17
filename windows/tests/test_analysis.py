"""Capture behaviour and the analysis contract, driven through the live controller.

Everything here exercises the code path a user actually runs:
``AnalysisController`` (orchestration) plus ``AnalysisService.capture`` (screen
access). The desktop smoke scripts cover the same seams against a real
WebView2 window; this suite keeps them runnable without a screen.
"""
from dataclasses import replace
import threading

import pytest

from jev_windows import analysis, i18n, task_controller as controller
from jev_windows.config import AppConfig, ModelProfile
from jev_windows.models import Analysis, ChatSnapshot, Message, Rect
from jev_windows.state import ProgressState


TIMEOUT = 5
REPLIES = ["你好呀", "最近怎么样", "很高兴见到你"]
RANKED = [{"text": text, "probability": 0.8 if index == 0 else 0.1,
           "confidence": 0.9, "recommended": index == 0}
          for index, text in enumerate(REPLIES)]
UNRANKED = [{"text": text, "probability": None, "confidence": None, "recommended": False}
            for text in REPLIES]


def join(worker):
    worker.join(TIMEOUT)
    assert not worker.is_alive(), "controller worker did not finish"


def snapshot(text="晚上七点一起吃饭吗？", title="朋友"):
    return ChatSnapshot(title, [Message("other", text)], text)


@pytest.fixture
def desktop(monkeypatch):
    """A controller wired to a synthetic screen and synthetic model services."""
    workers, calls = [], []
    real_thread = threading.Thread

    def spawn(*args, **kwargs):
        worker = real_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(controller.threading, "Thread", spawn)
    monkeypatch.setattr(controller, "load_api_key", lambda: "judge-key")
    monkeypatch.setattr(controller, "load_model_api_key", lambda _id: "")
    settings = AppConfig(language="zh-CN", relationship="朋友",
                         chat_rect=Rect(0, 0, 800, 600))
    progress = ProgressState("zh-CN")
    result = SimpleRig(settings, progress,
                       controller.AnalysisController(progress), workers, calls)
    yield result
    for worker in workers:
        join(worker)


class SimpleRig:
    def __init__(self, settings, progress, controller_, workers, calls):
        self.settings, self.progress, self.controller = settings, progress, controller_
        self.workers, self.calls = workers, calls

    def run(self, **kwargs):
        """Start an analysis and wait for its worker; returns the final state."""
        self.controller.start(self.settings, "zh-CN", **kwargs)
        join(self.workers[-1])
        return self.progress.poll()

    def judge(self, analysis_result=None, **kwargs):
        calls = self.calls

        def judge(snapshot_, relationship, key, **_):
            calls.append("judge")
            return analysis_result if analysis_result is not None else Analysis(true_intent="request_action")

        return judge

    def generate(self, replies=None):
        calls = self.calls

        def generate(*_args, **_kwargs):
            calls.append("generate")
            return list(replies if replies is not None else REPLIES)

        return generate

    def rank(self, result=None):
        calls = self.calls

        def rank(*_args, **_kwargs):
            calls.append("rank")
            return list(result if result is not None else RANKED)

        return rank

    def configure(self, monkeypatch, with_model=True, **overrides):
        """Attach a synthetic reply model plus the three synthetic services."""
        if with_model:
            profile = ModelProfile(id="m1", name="M", base_url="https://model.test", model="m")
            monkeypatch.setattr(self.settings, "model_profiles", [profile], raising=False)
            monkeypatch.setattr(self.settings, "active_model_id", "m1", raising=False)
            monkeypatch.setattr(controller, "load_model_api_key", lambda _id: "model-key")
        monkeypatch.setattr(controller.workflow, "judge", self.judge(**overrides.pop("judge", {})))
        monkeypatch.setattr(controller.workflow, "generate_suggestions", self.generate(**overrides.pop("generate", {})))
        monkeypatch.setattr(controller.workflow, "recommend_replies", self.rank(**overrides.pop("rank", {})))


# --- capture: the one thing analysis.py still owns -------------------------


def test_capture_hides_and_restores_the_window_around_ocr(monkeypatch):
    """The assistant must be hidden for the screenshot and restored after."""
    events = []

    class FakeWindow:
        def hide(self):
            events.append("hide")

        def show(self):
            events.append("show")

        def restore(self):
            events.append("restore")

    settings = AppConfig(language="zh-CN", chat_rect=Rect(0, 0, 800, 600))
    service = analysis.AnalysisService(settings, ProgressState("zh-CN"), FakeWindow())

    def fake_capture(area, capture_frame):
        assert area == settings.chat_rect
        capture_frame(area)
        return snapshot()

    monkeypatch.setattr(analysis, "capture_desktop_chat", fake_capture)
    monkeypatch.setattr(analysis, "screenshot", lambda area: events.append("frame") or object())
    monkeypatch.setattr(analysis, "window_title_at", lambda x, y: "标题")
    assert service.capture(settings.chat_rect).messages[0].text == "晚上七点一起吃饭吗？"
    assert events == ["hide", "frame", "show", "restore"]
    assert service.progress.get("phase") == "recognizing"


def test_missing_key_does_not_mutate_progress_phase(desktop, monkeypatch):
    """Validation failures must not leave the UI stuck in a working phase."""
    monkeypatch.setattr(controller, "load_api_key", lambda: "")
    before = desktop.progress.poll()
    with pytest.raises(ValueError) as caught:
        desktop.controller.start(desktop.settings, "zh-CN")
    assert i18n.describe(caught.value)["key"] == "error.jevKey"
    assert desktop.progress.poll() == before
    assert desktop.workers == []


# --- the analysis contract, as a user reaches it --------------------------


def test_safety_block_lands_in_error_state_without_leaking_chat_text(desktop, monkeypatch):
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot("请点收款码"))
    state = desktop.run()
    assert state["phase"] == "error"
    assert state["error_message"]["key"] == "error.sensitive"
    assert state["analysis"] is None
    assert state["suggestions"] == []
    assert desktop.calls == []


def test_allowlist_mismatch_is_reported_with_the_window_title(desktop, monkeypatch):
    desktop.settings.allowed_titles = ["工作群"]
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot("你好", title="闲聊群"))
    state = desktop.run()
    assert state["phase"] == "error"
    assert state["error_message"]["key"] == "error.allowlist"
    assert state["error_message"]["params"]["name"] == "闲聊群"
    assert desktop.calls == []


def test_analysis_without_a_model_profile_stops_after_judging(desktop, monkeypatch):
    """No reply model configured means no suggestions, and phase returns to idle."""
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot())
    monkeypatch.setattr(controller.workflow, "judge", desktop.judge())
    state = desktop.run()
    assert state["phase"] == "idle"
    assert state["analysis"]["true_intent"] == "request_action"
    assert state["suggestions"] == []
    assert desktop.calls == ["judge"]


def test_full_workflow_ranks_three_suggestions(desktop, monkeypatch):
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot())
    desktop.configure(monkeypatch)
    state = desktop.run()
    assert state["phase"] == "idle"
    assert state["error"] == ""
    assert state["suggestions"] == RANKED
    assert state["ranking_valid"] is True
    assert desktop.calls == ["judge", "generate", "rank"]


def test_ranking_failure_still_returns_unranked_candidates(desktop, monkeypatch):
    """A Jev ranking outage must not throw away the generated replies."""
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot())
    desktop.configure(monkeypatch, rank={"result": UNRANKED})

    def boom(*_args, **_kwargs):
        desktop.calls.append("rank")
        raise RuntimeError("rank down")

    monkeypatch.setattr(controller.workflow, "recommend_replies", boom)
    state = desktop.run()
    assert state["phase"] == "idle"
    assert state["suggestions"] == UNRANKED
    assert state["ranking_valid"] is False
    assert state["failed_stage"] == "rank"
    assert state["retryable_stages"] == ["rank"]


def test_review_stage_publishes_the_draft_without_calling_any_service(desktop, monkeypatch):
    """Capture first: nothing is judged or generated until the draft is confirmed."""
    monkeypatch.setattr(controller.workflow.AnalysisService, "capture", lambda *a, **k: snapshot("你好"))
    desktop.configure(monkeypatch)
    state = desktop.run(review=True)
    assert state["phase"] == "idle"
    assert state["review_id"]
    assert state["review_messages"][0]["side"] == "other"
    assert state["review_messages"][0]["text"] == "你好"
    assert state["analysis"] is None
    assert state["suggestions"] == []
    assert desktop.calls == []