"""Revision-tracked progress state shared by every bridge operation.

The bridge only exposes a "has anything changed since revision N?" poll. Keeping
that bookkeeping in one small object stops each service from reimplementing it
and keeps the revision counter single-sourced.
"""
from __future__ import annotations

import threading
import time

from .i18n import Message, describe, msg, render
from .input_text import MAX_TEXT_LENGTH
from .review_limits import MAX_DRAFT_CHARACTERS, MAX_DRAFT_MESSAGES


# Single source for every input budget. The bridge publishes these so the UI
# never keeps a second copy that can drift from what the backend enforces.
LIMITS = {
    "text": MAX_TEXT_LENGTH,
    "draft_messages": MAX_DRAFT_MESSAGES,
    "draft_characters": MAX_DRAFT_CHARACTERS,
}

_PROCESSING_PHASES = frozenset({
    "capturing", "recognizing", "judging", "generating", "ranking", "rewriting",
})


class ProgressState:
    """Owns the mutable progress dictionary plus its revision counter."""

    def __init__(self, language: str):
        self._lock = threading.RLock()
        self._state: dict = {
            "status": msg("status.initial"),
            "phase": "idle",
            "preview": [],
            "analysis": None,
            "suggestions": [],
            "stream_preview": [],
            "error": "",
            "task_id": None,
            "input_source": None,
            "failed_stage": None,
            "retryable_stages": [],
            "context_stats": None,
            "review_id": None,
            "review_messages": [],
            "task_intent": "general",
            "reply_revision": 0,
            "reply_histories": [],
            "ranking_valid": False,
            "limits": dict(LIMITS),
            "stage_timings": {},
            "active_stage": None,
            "active_stage_elapsed_ms": 0,
        }
        self._state["status_message"] = describe(self._state["status"])
        self._state["error_message"] = None
        self._revision = 0
        self.language = language
        self._active_started: float | None = None

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def set_language(self, language: str) -> None:
        with self._lock:
            self.language = language
            self._revision += 1

    def _finish_active(self) -> None:
        active = self._state.get("active_stage")
        if not active or self._active_started is None:
            return
        elapsed = int((time.monotonic() - self._active_started) * 1000)
        timings = dict(self._state.get("stage_timings") or {})
        timings[active] = timings.get(active, 0) + elapsed
        self._state["stage_timings"] = timings
        self._state["active_stage"] = None
        self._state["active_stage_elapsed_ms"] = 0
        self._active_started = None

    def _on_phase(self, phase: str) -> None:
        if phase in _PROCESSING_PHASES:
            if self._state.get("active_stage") != phase:
                self._finish_active()
                self._state["active_stage"] = phase
                self._active_started = time.monotonic()
        elif phase in {"idle", "error", "calibrating", "updating", "updateReady"}:
            self._finish_active()

    def _timing_view(self) -> dict:
        active = self._state.get("active_stage")
        elapsed = 0
        if active and self._active_started is not None:
            elapsed = int((time.monotonic() - self._active_started) * 1000)
        return {
            "stage_timings": dict(self._state.get("stage_timings") or {}),
            "active_stage": active,
            "active_stage_elapsed_ms": elapsed,
        }

    def reset_stage_timings(
        self,
        *,
        clear_stage: str | None = None,
        clear_stages: str | Iterable[str] | None = None,
    ) -> None:
        with self._lock:
            self._finish_active()
            targets: list[str] = []
            if clear_stage:
                targets.append(clear_stage)
            if clear_stages:
                if isinstance(clear_stages, str):
                    targets.append(clear_stages)
                else:
                    targets.extend(clear_stages)
            if targets:
                timings = dict(self._state.get("stage_timings") or {})
                for stage in targets:
                    timings.pop(stage, None)
                self._state["stage_timings"] = timings
            else:
                self._state["stage_timings"] = {}
                self._state["active_stage"] = None
                self._state["active_stage_elapsed_ms"] = 0

    def update(self, **updates: object) -> None:
        """Apply progress fields, keeping messages translatable until render."""
        with self._lock:
            if "phase" in updates and updates["phase"] != "generating":
                updates["stream_preview"] = []
            for field in ("status", "error"):
                if field in updates:
                    updates[field + "_message"] = describe(updates[field])
                    if isinstance(updates[field], Exception):
                        updates[field] = render(updates[field + "_message"], self.language) if isinstance(updates[field], Message) else render(describe(updates[field]), self.language)
            if "phase" in updates:
                self._on_phase(str(updates["phase"]))
            self._state.update(updates)
            if self._state.get("active_stage"):
                self._state["active_stage_elapsed_ms"] = self._timing_view()["active_stage_elapsed_ms"]
            self._revision += 1

    def phase(self) -> str:
        with self._lock:
            return self._state.get("phase", "idle")

    def get(self, key: str, default=None):
        with self._lock:
            return self._state.get(key, default)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def revision(self) -> int:
        with self._lock:
            return self._revision

    def rendered(self) -> dict:
        state = self.snapshot()
        for field in ("status", "error"):
            state[field] = render(state.get(field + "_message"), self.language, str(state[field]))
        state.update(self._timing_view())
        return state

    def poll(self, known_revision: int = -1) -> dict:
        with self._lock:
            revision = self._revision
            timing = self._timing_view()
            if known_revision == revision:
                return {"revision": revision, **timing}
            state = dict(self._state)
        for field in ("status", "error"):
            state[field] = render(state.get(field + "_message"), self.language, str(state[field]))
        return {"revision": revision, **state, **timing}
