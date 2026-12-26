"""In-memory analysis checkpoints with generation-guarded publication."""
from __future__ import annotations

import copy
import threading
import uuid
from dataclasses import dataclass, field

from . import analysis as workflow
from .config import AppConfig, ModelProfile, load_api_key, load_model_api_key
from .deepseek_client import is_local_base_url
from .deepseek_client import REWRITE_ACTION_IDS, rewrite_reply
from .i18n import LocalizedError, Message as LocalizedMessage, msg, translate
from .input_text import parse_text
from .reply_preferences import resolve_preferences, validate_preferences
from .models import Analysis, ChatSnapshot, Message
from .reply_intent import REPLY_INTENT_IDS, validate_intent
from .context import normalize_context, compose_context
from .review_limits import validate_draft, MAX_DRAFT_CHARACTERS
from .pages import prepend_page
from .safety import assert_safe_chat

_RETRY_TIMING_PHASES: dict[str, tuple[str, ...]] = {
    "capture": ("capturing", "recognizing"),
    "judge": ("judging",),
    "generate": ("generating",),
    "rank": ("ranking",),
    "rewrite": ("rewriting",),
}


def _review_wire_messages(snapshot: ChatSnapshot) -> list[dict]:
    preview_ok = bool(snapshot.review_preview and snapshot.review_preview.available)
    sources = snapshot.review_sources or []
    rows: list[dict] = []
    for index, message in enumerate(snapshot.messages):
        source = sources[index] if index < len(sources) else {}
        message_id = source.get("id", "")
        rows.append({
            "id": message_id,
            "side": message.side,
            "text": message.text,
            "confidence": source.get("confidence"),
            "hints": list(source.get("hints") or []),
            "preview": bool(message_id and preview_ok),
        })
    return rows


@dataclass
class Job:
    settings: AppConfig
    locale: str
    source: str
    preferences: dict
    key: str
    model_key: str
    profile: ModelProfile | None
    context_options: dict = field(default_factory=dict)
    context_prepared: bool = False
    context_stats: dict | None = None
    snapshot: ChatSnapshot | None = None
    judgment: Analysis | None = None
    replies: list[str] = field(default_factory=list)
    stage: str = "capture"
    task_id: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    streaming: bool = False
    review: bool = False
    original_snapshot: ChatSnapshot | None = None
    intent: str = "general"
    histories: list[list[str]] = field(default_factory=list)
    reply_revision: int = 0
    rewrite_request: tuple[int, str, int] | None = None


class GuardedProgress:
    def __init__(self, controller, job):
        self.controller, self.job = controller, job

    def update(self, **values):
        self.controller.publish(self.job, **values)


class AnalysisController:
    def __init__(self, progress, binding_service=None):
        self.progress = progress
        self.binding_service = binding_service
        self.job = None
        self.capture_lock = threading.RLock()

    def _release_preview(self, job):
        if job is None:
            return
        for snapshot in (job.snapshot, job.original_snapshot):
            if snapshot is not None and snapshot.review_preview is not None:
                snapshot.review_preview.close()

    def review_preview(self, review_id, message_id):
        with self.progress.lock:
            job = self._lookup(review_id)
            if not job.review or job.cancel.is_set() or self.progress.get('review_id') != review_id:
                raise ValueError(msg('feature.taskExpired'))
            snapshot = job.original_snapshot
            if not isinstance(message_id, str) or snapshot is None or not any(s['id'] == message_id for s in snapshot.review_sources):
                raise ValueError(msg('review.invalidMessages'))
            preview = snapshot.review_preview
        image = preview.crop(message_id) if preview else None
        return {'ok': True, 'review_id': review_id, 'message_id': message_id, 'image': image}

    def _current(self, job):
        return self.job is job and not job.cancel.is_set()

    def publish(self, job, **values):
        with self.progress.lock:
            if not self._current(job):
                return False
            self.progress.update(**values)
            return True

    def start(self, settings, locale, window=None, text=None, preferences=None, context=None,
              review=False, intent="general"):
        frozen = copy.deepcopy(settings)
        selected = validate_preferences({**frozen.reply_preferences, **(preferences or {})})
        selected = resolve_preferences(selected, locale)
        options = normalize_context(context)
        if review and text is not None and context and context.get("long_draft") is True:
            snapshot = parse_text(text, limit=MAX_DRAFT_CHARACTERS)
        else:
            snapshot = parse_text(text) if text is not None else None
        key = load_api_key()
        if not key and not review:
            raise ValueError(msg("error.jevKey"))
        if text is None:
            if self.binding_service is not None and frozen.selection_mode == "window":
                if not frozen.window_binding:
                    raise ValueError(msg("binding.selectFirst"))
            elif not frozen.chat_rect:
                raise ValueError(msg("error.selectFirst"))
        profile = next((p for p in frozen.model_profiles if p.id == frozen.active_model_id), None)
        model_key = load_model_api_key(profile.id) if profile else ""
        if profile and not (model_key or is_local_base_url(profile.base_url)):
            profile = None
        job = Job(frozen, locale, "text" if text is not None else "desktop", selected,
                  key, model_key, profile, context_options=options, snapshot=snapshot, stage="judge" if snapshot else "capture")
        job.review = review
        job.intent = validate_intent(intent)
        with self.progress.lock:
            if self.progress.phase() not in {"idle", "error"}:
                raise ValueError(msg("error.busy"))
            if self.job:
                self.job.cancel.set()
                self._release_preview(self.job)
            self._launch(job, window, fresh=True, reset_timings=True)
        return {"ok": True, "task_id": job.task_id}

    def _launch(self, job, window, fresh=False, reset_timings=False, clear_timing_stage: str | None = None):
        if reset_timings:
            self.progress.reset_stage_timings()
        elif clear_timing_stage:
            self.progress.reset_stage_timings(clear_stages=_RETRY_TIMING_PHASES.get(clear_timing_stage, ()))
        job.task_id = uuid.uuid4().hex
        job.cancel = threading.Event()
        self.job = job
        phases = {"capture": "capturing", "judge": "judging", "generate": "generating", "rank": "ranking"}
        statuses = {"capture": msg("status.capturing"),
                    "judge": msg("status.judging", count=len(job.snapshot.messages) if job.snapshot else 0),
                    "generate": msg("status.generating"), "rank": msg("status.ranking")}
        values = dict(task_id=job.task_id, input_source=job.source, failed_stage=None,
                      retryable_stages=[], error="", phase=phases[job.stage], status=statuses[job.stage])
        if fresh:
            values.update(preview=[], analysis=None, suggestions=[], context_stats=None,
                          review_id=None, review_messages=[], task_intent=job.intent,
                          reply_revision=job.reply_revision, reply_histories=[], ranking_valid=False)
        self.progress.update(**values)
        threading.Thread(target=self._run, args=(job, window), daemon=True).start()

    def cancel(self, task_id):
        with self.progress.lock:
            job = self._lookup(task_id)
            if self.progress.phase() not in {"capturing", "recognizing", "judging", "generating", "ranking", "rewriting"}:
                raise ValueError(msg("feature.taskInactive"))
            job.cancel.set()
            self._release_preview(job)
            self.progress.update(phase="idle", status=msg("feature.cancelled"), error="",
                                 failed_stage=job.stage, retryable_stages=[job.stage])
        return {"ok": True}

    def _lookup(self, task_id):
        if not self.job or task_id != self.job.task_id:
            raise ValueError(msg("feature.taskExpired"))
        return self.job

    def retry(self, task_id, stage, window=None, selected_rect=None, selected_binding=None, streaming=None):
        with self.progress.lock:
            old = self._lookup(task_id)
            if self.progress.phase() not in {"idle", "error"}:
                raise ValueError(msg("error.busy"))
            if stage not in self.progress.get("retryable_stages", []):
                raise ValueError(msg("feature.invalidRetry"))
            job = copy.copy(old)
            if stage == "generate" and type(streaming) is bool:
                job.streaming = streaming
            if stage == "capture":
                self._release_preview(old)
                job.original_snapshot = None
                job.snapshot = None
                job.context_prepared = False
                job.context_stats = None
                if (selected_binding is not None and self.binding_service is not None
                        and job.settings.selection_mode == "window"
                        and self.binding_service.same_target(old.settings.window_binding, selected_binding)):
                    job.settings = copy.deepcopy(old.settings)
                    job.settings.window_binding = copy.deepcopy(selected_binding)
                if selected_rect is not None and job.settings.selection_mode == "screen":
                    job.settings = copy.deepcopy(old.settings)
                    job.settings.chat_rect = selected_rect
            job.stage = stage
            self._launch(job, window, clear_timing_stage=stage)
        return {"ok": True, "task_id": job.task_id}

    def invalidate(self):
        """Changing capture targets ends the previous in-memory session."""
        with self.progress.lock:
            if self.job:
                self.job.cancel.set()
                self._release_preview(self.job)
            self.job = None
            self.progress.reset_stage_timings()
            self.progress.update(task_id=None, input_source=None, failed_stage=None,
                                 retryable_stages=[], preview=[], analysis=None, suggestions=[], context_stats=None,
                                 review_id=None, review_messages=[], reply_histories=[], reply_revision=0,
                                 ranking_valid=False, task_intent="general",
                                 stage_timings={}, active_stage=None, active_stage_elapsed_ms=0,
                                 error="", status=msg("status.initial"), phase="idle")

    def _compose_review(self, old, messages, context):
        """Shared validation + composition for previewing and submitting a draft.

        Returns the effective snapshot and its statistics. The backend owns the
        prefix parser and the character budget, so the UI never recomputes them.
        """
        validate_draft(messages, wire=True)
        options = normalize_context(context)
        corrected = []
        for message in messages:
            if (not isinstance(message, dict) or message.get("side") not in {"me", "other"}
                    or not isinstance(message.get("text"), str)):
                raise ValueError(msg("review.invalidMessages"))
            if message["text"].strip():
                corrected.append(Message(message["side"], message["text"]))
        if not corrected:
            raise ValueError(msg("feature.emptyText"))
        original = old.original_snapshot
        # Scan the original capture, the initial supplements and the edited
        # draft together, so deleting transaction text cannot bypass the check.
        raw = original.raw_text + "\n" + "\n".join(m.text for m in original.messages)
        raw += "\n" + old.context_options.get("prior_text", "") + "\n" + old.context_options.get("background", "")
        raw += "\n" + "\n".join(m.text for m in corrected)
        return compose_context(ChatSnapshot(original.title, corrected, raw), options,
                               personal=(context or {}).get("personal"), relationship=old.settings.relationship)

    def add_page(self, review_id, window):
        with self.progress.lock:
            job = self._lookup(review_id)
            if (not job.review or job.source != "desktop" or not self._current(job)
                    or self.progress.get("review_id") != review_id or self.progress.phase() != "idle"):
                raise ValueError(msg("feature.taskExpired"))
            self.progress.update(phase="capturing", status=msg("status.capturing"))
        earlier = None
        try:
            with self.capture_lock:
                earlier = workflow.AnalysisService(job.settings, GuardedProgress(self, job), window,
                    binding_service=self.binding_service).capture(job.settings.chat_rect)
            merged, overlap = prepend_page(earlier, job.original_snapshot)
            with self.progress.lock:
                if not self._current(job) or job.task_id != review_id:
                    raise ValueError(msg("feature.taskExpired"))
                job.snapshot = job.original_snapshot = merged
                job.task_id = uuid.uuid4().hex
                self.progress.update(task_id=job.task_id, review_id=job.task_id,
                    review_messages=_review_wire_messages(merged))
                return {"ok": True, "overlap": overlap}
        finally:
            if earlier and earlier.review_preview:
                earlier.review_preview.close()
            self.publish(job, phase="idle", status=msg("review.ready"))

    def preview_review(self, review_id, messages, context=None):
        """Statistics for an edited draft. Read-only: starts nothing, changes nothing."""
        with self.progress.lock:
            old = self._lookup(review_id)
            if not old.review or old.original_snapshot is None:
                raise ValueError(msg("feature.taskExpired"))
            effective, stats = self._compose_review(old, messages, context)
            if "relationship" in stats:
                stats["outgoing"] = {"relationship": stats.pop("relationship"),
                                     "background": effective.background,
                                     "messages": [vars(m) for m in effective.messages]}
        return {"ok": True, "context_stats": stats}

    def discard_review(self, review_id: str):
        """End an unconfirmed draft, keeping the busy/idle rule in one place."""
        with self.progress.lock:
            job = self._lookup(review_id)
            if not job.review or self.progress.phase() not in {"idle", "error"}:
                raise ValueError(msg("feature.taskInactive"))
            self.invalidate()
        return {"ok": True}

    def submit_review(self, review_id, messages, settings, locale, preferences=None, context=None, intent="general", window=None, streaming=False):
        """Original text is held by the backend and cannot be overwritten by edits."""
        with self.progress.lock:
            old = self._lookup(review_id)
            if self.progress.phase() not in {"idle", "error"}:
                raise ValueError(msg("error.busy"))
            if not old.review or old.original_snapshot is None:
                raise ValueError(msg("feature.taskExpired"))
            snapshot, stats = self._compose_review(old, messages, context)
            key = load_api_key()
            if not key:
                raise ValueError(msg("error.jevKey"))
            frozen = copy.deepcopy(settings)
            frozen.relationship = stats.pop("relationship", frozen.relationship)
            profile = next((p for p in frozen.model_profiles if p.id == frozen.active_model_id), None)
            model_key = load_model_api_key(profile.id) if profile else ""
            if profile and not (model_key or is_local_base_url(profile.base_url)):
                profile = None
            selected = resolve_preferences(validate_preferences({**frozen.reply_preferences, **(preferences or {})}), locale)
            job = Job(frozen, locale, old.source, selected, key, model_key, profile,
                      snapshot=snapshot, context_prepared=True, context_stats=stats, stage="judge",
                      intent=validate_intent(intent), streaming=streaming is True)
            old.cancel.set()
            self._release_preview(old)
            self._launch(job, window, fresh=True, reset_timings=True)
            self.progress.update(context_stats=stats)
            return {"ok": True, "task_id": job.task_id}

    def _reply_job(self, task_id, revision):
        job = self._lookup(task_id)
        if self.progress.phase() not in {"idle", "error"}:
            raise ValueError(msg("error.busy"))
        if type(revision) is not int or revision != job.reply_revision or not job.replies:
            raise ValueError(msg("feature.taskExpired"))
        return job

    def _unranked(self, job):
        return [{"text": r, "probability": None, "confidence": None, "recommended": False}
                for r in job.replies]

    def _changed_replies(self, job):
        self.progress.update(suggestions=self._unranked(job), reply_revision=job.reply_revision,
                             reply_histories=[len(h) for h in job.histories], ranking_valid=False,
                             failed_stage=None, retryable_stages=[], error="", phase="idle",
                             status=msg("review.pendingRank"))

    def undo_reply(self, task_id, index, revision):
        with self.progress.lock:
            job = self._reply_job(task_id, revision)
            if type(index) is not int or not 0 <= index < len(job.histories) or not job.histories[index]:
                raise ValueError(msg("review.invalidAction"))
            job.replies[index] = job.histories[index].pop()
            job.reply_revision += 1
            job.rewrite_request = None
            self._changed_replies(job)
        return {"ok": True}

    def rewrite(self, task_id, index, action, revision):
        with self.progress.lock:
            old = self._reply_job(task_id, revision)
            if (type(index) is not int or not 0 <= index < len(old.replies)
                    or action not in REWRITE_ACTION_IDS or not old.profile):
                raise ValueError(msg("review.invalidAction"))
            job = copy.copy(old)
            job.cancel = threading.Event()
            job.replies = list(old.replies)
            job.histories = copy.deepcopy(old.histories)
            job.stage = "rewrite"
            job.rewrite_request = (index, action, revision)
            old.cancel.set()
            self.job = job
            self.progress.update(phase="rewriting", status=msg("review.rewriting"),
                                 error="", failed_stage=None, retryable_stages=[])
            threading.Thread(target=self._run_rewrite, args=(job,), daemon=True).start()
        return {"ok": True, "task_id": job.task_id}

    def retry_rewrite(self, task_id):
        with self.progress.lock:
            old = self._lookup(task_id)
            if "rewrite" not in self.progress.get("retryable_stages", []) or not old.rewrite_request:
                raise ValueError(msg("feature.invalidRetry"))
            return self.rewrite(task_id, *old.rewrite_request[:2], old.rewrite_request[2])

    def rank(self, task_id, revision):
        with self.progress.lock:
            old = self._reply_job(task_id, revision)
            job = copy.copy(old)
            job.replies = list(old.replies)
            job.stage = "rank"
            old.cancel.set()
            self._launch(job, None)
        return {"ok": True, "task_id": job.task_id}

    def _run_rewrite(self, job):
        try:
            index, action, revision = job.rewrite_request
            p = job.profile
            result = rewrite_reply(job.snapshot, job.settings.relationship, job.judgment,
                job.replies[index], action, job.model_key, p.model, p.base_url, p.max_tokens, p.protocol,
                preferences=job.preferences, intent=job.intent, cancel_event=job.cancel)
            if not isinstance(result, str) or not result.strip():
                raise ValueError(msg("review.invalidReply"))
            assert_safe_chat(result)
            if action == "regenerate":
                normalized = " ".join(result.split()).casefold()
                if any(normalized == " ".join(text.split()).casefold() for text in job.replies):
                    raise ValueError(msg("review.repeatedReply"))
            with self.progress.lock:
                if not self._current(job) or job.reply_revision != revision:
                    return
                job.histories[index].append(job.replies[index])
                job.replies[index] = result.strip()
                job.reply_revision += 1
                job.rewrite_request = None
                self._changed_replies(job)
        except Exception as exc:
            # The user needs to know a rewrite failed and can retry; the cause
            # text stays out of the bridge. Known local errors keep their message.
            failure = exc.args[0] if exc.args and isinstance(exc.args[0], LocalizedMessage) else msg("review.rewriteFailed")
            self.publish(job, phase="idle", status=msg("review.rewriteFailed"), error=LocalizedError(failure),
                         failed_stage="rewrite", retryable_stages=["rewrite"])

    def _checkpoint(self, job, **values):
        with self.progress.lock:
            if not self._current(job):
                return False
            for name, value in values.items():
                setattr(job, name, value)
            return True

    def _run(self, job, window):
        try:
            if job.snapshot is None:
                with self.capture_lock:
                    if not self._current(job):
                        return
                    snapshot = workflow.AnalysisService(job.settings, GuardedProgress(self, job), window, binding_service=self.binding_service).capture(job.settings.chat_rect)
                if not self._checkpoint(job, snapshot=snapshot, stage="judge"):
                    return
            if job.review:
                validate_draft(job.snapshot.messages, raw_text=job.snapshot.raw_text)
                if job.source == "desktop" and job.settings.allowed_titles and not any(t in job.snapshot.title for t in job.settings.allowed_titles):
                    raise RuntimeError(msg("error.allowlist", name=job.snapshot.title))
                if not self._checkpoint(job, original_snapshot=job.snapshot):
                    return
                self.publish(job, phase="idle", status=msg("review.ready"),
                             review_id=job.task_id,
                             review_messages=_review_wire_messages(job.snapshot))
                return
            if not job.context_prepared:
                snapshot, stats = compose_context(job.snapshot, job.context_options)
                if not self._checkpoint(job, snapshot=snapshot, context_prepared=True, context_stats=stats):
                    return
                self.publish(job, context_stats=stats)
            assert_safe_chat(job.snapshot.raw_text)
            if job.source == "desktop" and job.settings.allowed_titles and not any(t in job.snapshot.title for t in job.settings.allowed_titles):
                raise RuntimeError(msg("error.allowlist", name=job.snapshot.title or translate("capture.desktopTitle", job.locale)))
            if job.judgment is None:
                if not self.publish(job, phase="judging", status=msg("status.judging", count=len(job.snapshot.messages)),
                                    preview=[{"side": m.side, "text": m.text} for m in job.snapshot.messages]):
                    return
                result = workflow.judge(job.snapshot, job.settings.relationship, job.key, cancel_event=job.cancel)
                if not self._checkpoint(job, judgment=result, stage="generate"):
                    return
                self.publish(job, analysis=workflow.analysis_data(result))
            if not job.profile:
                self.publish(job, phase="idle", status=msg("review.judgedOnly"))
                return
            if not job.replies:
                if not self.publish(job, phase="generating", status=msg("status.generating")):
                    return
                p = job.profile
                replies = workflow.generate_suggestions(job.snapshot, job.settings.relationship, job.judgment,
                    job.model_key, p.model, p.base_url, p.max_tokens, p.protocol, preferences=job.preferences, cancel_event=job.cancel,
                    **({"on_preview": lambda texts: self.publish(job, stream_preview=texts)} if job.streaming else {}),
                    **({"intent": job.intent} if job.intent != "general" else {}))
                if not self._checkpoint(job, replies=replies, histories=[[] for _ in replies], stage="rank"):
                    return
                self.publish(job, suggestions=[{"text": r, "probability": None, "confidence": None, "recommended": False} for r in replies])
            if not self.publish(job, phase="ranking", status=msg("status.ranking")):
                return
            suggestions = workflow.recommend_replies(job.snapshot, job.settings.relationship, job.replies, job.key, cancel_event=job.cancel)
            self.publish(job, phase="idle", status=msg("status.complete"), suggestions=suggestions,
                         ranking_valid=True, reply_revision=job.reply_revision,
                         reply_histories=[len(h) for h in job.histories], retryable_stages=[], failed_stage=None)
        except Exception as exc:
            known = exc.args[0] if exc.args and isinstance(exc.args[0], LocalizedMessage) else None
            surfaced = known if known is not None else msg("error.unexpectedGeneric")
            self.publish(job, phase="idle" if job.stage == "rank" else "error",
                         status=msg("status.rankFailed") if job.stage == "rank" else exc,
                         error=LocalizedError(msg("status.rankFailed") if job.stage == "rank" and known is None
                                              else surfaced),
                         failed_stage=job.stage, retryable_stages=[job.stage])
