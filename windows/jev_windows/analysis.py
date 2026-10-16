"""Desktop capture, plus the model seams the controller drives through here.

Orchestration lives in :mod:`jev_windows.task_controller`, which imports this
module as ``workflow`` and resolves ``workflow.judge`` /
``workflow.generate_suggestions`` / ``workflow.recommend_replies`` at call
time. The desktop smoke tests patch those attributes on this module, so the
re-exports below are a live seam and must stay.

What this module owns is the one thing the workflow needs from the screen:
grab the chat text with the assistant hidden so OCR cannot read itself, and
hand back a raw snapshot that still carries every recognized line.
"""
from __future__ import annotations

from .capture import capture_desktop_chat
from .i18n import msg
from .models import Analysis, Rect
from .state import ProgressState
from .config import AppConfig
from .deepseek_client import generate_suggestions
from .jev_api import judge, recommend_replies
from .windows_api import screenshot, window_title_at, physical_window_coordinates, NativeWindowError
from .window_binding import BindingError
from .workflow import capture_without_overlay


__all__ = [
    "AnalysisService",
    "analysis_data",
    "capture_desktop_chat",
    "generate_suggestions",
    "judge",
    "recommend_replies",
]


def analysis_data(analysis: Analysis | None) -> dict | None:
    if not analysis:
        return None
    return {
        "true_intent": analysis.true_intent,
        "danger_level": analysis.danger_level,
        "need": analysis.need,
        "best_action": analysis.best_action,
        "should_reply_now": analysis.should_reply_now,
        "tension_resolved": analysis.tension_resolved,
        "latency_ms": analysis.latency_ms,
    }


class AnalysisService:
    """Captures one desktop chat snapshot and reports progress while it does."""

    def __init__(self, settings: AppConfig, progress: ProgressState, window_for_hiding=None, binding_service=None):
        self.settings = settings
        self.progress = progress
        self.window = window_for_hiding
        self.binding_service = binding_service

    def _hide(self) -> None:
        if self.window:
            self.window.hide()

    def _show(self) -> None:
        if self.window:
            self.window.show()
            self.window.restore()

    def capture(self, area: Rect):
        """Grab the chat text, hiding the assistant so OCR cannot read itself."""

        if self.binding_service is not None and self.settings.selection_mode == "window":
            def bound_frame():
                try:
                    # Querying and grabbing pixels must use the same physical
                    # coordinate context, including system-DPI-aware executables.
                    with physical_window_coordinates():
                        resolved = self.binding_service.resolve(self.settings.window_binding)
                        image = screenshot(resolved.rect)
                        self.binding_service.validate_after(self.settings.window_binding, resolved)
                        return resolved.rect, image, resolved.title
                except NativeWindowError as exc:
                    raise BindingError("binding.unavailable") from exc
            region, image, title = capture_without_overlay(self._hide, self._show, bound_frame)
            self.progress.update(phase="recognizing", status=msg("status.recognizing"))
            return capture_desktop_chat(region, lambda _: (image, title))

        def capture_frame(region: Rect) -> tuple[object, str]:
            frame = capture_without_overlay(
                self._hide,
                self._show,
                lambda: (screenshot(region), window_title_at(
                    region.left + region.width // 2, region.top + region.height // 2,
                )),
            )
            self.progress.update(phase="recognizing", status=msg("status.recognizing"))
            return frame

        return capture_desktop_chat(area, capture_frame)