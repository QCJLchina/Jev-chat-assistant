from __future__ import annotations

import json
import os
import re
import sys
import threading
import tkinter as tk
import uuid
from dataclasses import replace
from pathlib import Path

import webview

from . import __version__
from .task_controller import AnalysisController
from .window_binding import WindowBindingService
from .reply_preferences import validate_preferences
from .calibration import is_usable_selection, select_region
from .config import (
    AppConfig,
    OPTIONAL_MODULES,
    ModelProfile,
    delete_api_key,
    delete_model_api_key,
    load_api_key,
    load_model_api_key,
    save_api_key,
    save_model_api_key,
)
from .deepseek_client import SUPPORTED_PROTOCOLS, REWRITE_ACTION_IDS, is_local_base_url, list_models, test_connection
from .providers import preset_data
from .reply_intent import REPLY_INTENT_IDS
from .i18n import (
    LANGUAGES,
    bridge_errors,
    msg,
    resolve_language,
    settings_lock,
    translate,
)
from .models import Rect
from .state import LIMITS, ProgressState
from .update_service import UpdateService
from .windows_api import ensure_dpi_awareness, virtual_screen_rect


def _rect_data(rect: Rect | None) -> dict | None:
    return {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom} if rect else None


def _save_jev_key(data: dict) -> None:
    """Apply the Jev credential change: an explicit clear wins over a typed key."""
    if "jev_api_key" not in data:
        return
    if data.get("clear_jev_key"):
        delete_api_key()
    elif str(data.get("jev_api_key", "")).strip():
        save_api_key(str(data["jev_api_key"]).strip())


def _model_profile(item: dict) -> ModelProfile:
    """Validate one profile payload; every rejection names the offending field."""
    profile_id = str(item.get("id") or uuid.uuid4()).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", profile_id):
        raise ValueError(msg("error.profileId"))
    base_url = str(item.get("base_url", "")).strip()
    model = str(item.get("model", "")).strip()
    if not base_url or not model:
        raise ValueError(msg("error.profileFields"))
    protocol = str(item.get("protocol", "openai-chat"))
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ValueError(msg("error.profileProtocol"))
    max_tokens = int(item["max_tokens"]) if item.get("max_tokens") not in (None, "") else None
    if max_tokens is not None and not 1 <= max_tokens <= 131072:
        raise ValueError(msg("error.tokens"))
    return ModelProfile(
        id=profile_id,
        name=str(item.get("name") or model).strip()[:80],
        base_url=base_url,
        model=model,
        max_tokens=max_tokens,
        protocol=protocol,
    )


def _sync_model_key(profile: ModelProfile, item: dict, previous: dict[str, ModelProfile]) -> None:
    """Store the typed key, or drop a saved key whose destination changed.

    A stored key belongs to one base URL and protocol pair. Retargeting a
    profile must not carry that key over to the new service.
    """
    key = str(item.get("api_key", "")).strip()
    if key:
        save_model_api_key(profile.id, key)
    elif profile.id in previous and (
        previous[profile.id].base_url.rstrip("/") != profile.base_url.rstrip("/")
        or previous[profile.id].protocol != profile.protocol
    ):
        delete_model_api_key(profile.id)


def _save_model_profiles(api, data: dict) -> tuple[list[ModelProfile], str]:
    """Validate every profile, reconcile credentials, and pick the active id."""
    previous = {p.id: p for p in api.settings.model_profiles}
    profiles: list[ModelProfile] = []
    seen: set[str] = set()
    for item in data.get("profiles", []):
        profile = _model_profile(item)
        if profile.id in seen:
            raise ValueError(msg("error.duplicateId"))
        seen.add(profile.id)
        profiles.append(profile)
        _sync_model_key(profile, item, previous)
    for profile_id in set(previous) - seen:
        delete_model_api_key(profile_id)
    active_id = str(data.get("active_model_id", ""))
    if active_id not in seen:
        active_id = profiles[0].id if profiles else ""
    return profiles, active_id


def _allowed_titles(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace("，", ",").split(",")
    return [str(title).strip() for title in value if str(title).strip()]


class DesktopApi:
    """Thin, secret-safe façade over the Windows workflows.

    Owns no domain logic: validation and orchestration live in the analysis,
    calibration, and update modules. This class only translates between the Vue
    bridge, persisted settings, and those services.
    """

    def __init__(self):
        self.settings = AppConfig.load()
        self.resolved_language = resolve_language(self.settings.language)
        from .hotkey import CaptureShortcut
        self._shortcut = CaptureShortcut()
        self._full_size = None
        self.window = None
        self._lock = threading.RLock()
        self.progress = ProgressState(self.resolved_language)
        self.updates = UpdateService(self.progress)
        self._binding_service = WindowBindingService()
        self._selection_revision = 0
        self._analysis = AnalysisController(self.progress, self._binding_service)

    # ------------------------------------------------------------------
    # Progress plumbing
    # ------------------------------------------------------------------

    def _set_progress(self, **updates: object) -> None:
        self.progress.update(**updates)

    def get_progress(self, known_revision: int = -1) -> dict:
        result = self.progress.poll(known_revision)
        if len(result) > 1:
            result.update(self.get_selection_state())
        return result

    def _render_state(self) -> dict:
        return self.progress.rendered()

    # ------------------------------------------------------------------
    # Settings and language
    # ------------------------------------------------------------------

    @bridge_errors
    def set_language(self, language: str) -> dict:
        if not isinstance(language, str) or language not in LANGUAGES:
            raise ValueError(msg("language.invalid"))
        with self._lock:
            resolved = resolve_language(language)
            candidate = replace(self.settings, language=language)
            try:
                candidate.save()
            except Exception as exc:
                raise RuntimeError(msg("language.failed")) from None
            self.settings.language = language
            self.resolved_language = resolved
            self.progress.set_language(resolved)
        # pywebview title updates marshal to the UI thread; never block the bridge.
        if self.window:
            threading.Thread(target=self._update_title, daemon=True).start()
        return {"language": language, "resolved_language": resolved}

    def _update_title(self) -> None:
        self.window.set_title(translate("app.title", self.resolved_language, version=__version__))

    def _safe_profile(self, profile: ModelProfile) -> dict:
        return {
            "id": profile.id,
            "name": profile.name,
            "base_url": profile.base_url,
            "model": profile.model,
            "max_tokens": profile.max_tokens,
            "protocol": profile.protocol,
            "key_configured": bool(load_model_api_key(profile.id)),
            "key_required": not is_local_base_url(profile.base_url),
        }

    @settings_lock
    def get_state(self) -> dict:
        with self.progress.lock:
            state = self._render_state()
            revision = self.progress.revision()
        return {
            **state,
            "revision": revision,
            "version": __version__,
            "shortcut_active": self._shortcut.active,
            "compact": self._full_size is not None,
            "language": self.settings.language,
            "resolved_language": self.resolved_language,
            "chat_rect": _rect_data(self.settings.chat_rect),
            "jev_key_configured": bool(load_api_key()),
            "relationship": self.settings.relationship,
            "reply_preferences": self.settings.reply_preferences,
            "module_visibility": dict(self.settings.module_visibility),
            "allowed_titles": self.settings.allowed_titles,
            "profiles": [self._safe_profile(item) for item in self.settings.model_profiles],
            "active_model_id": self.settings.active_model_id,
            "provider_presets": preset_data(),
            "limits": dict(LIMITS),
            "reply_intents": list(REPLY_INTENT_IDS),
            "rewrite_actions": list(REWRITE_ACTION_IDS),
            **self.get_selection_state(),
        }

    @bridge_errors
    @settings_lock
    def set_module_visibility(self, changes: dict) -> dict:
        if (not isinstance(changes, dict) or any(name not in OPTIONAL_MODULES for name in changes)
                or any(type(value) is not bool for value in changes.values())):
            raise ValueError(msg("layout.invalid"))
        visibility = {**self.settings.module_visibility, **changes}
        candidate = replace(self.settings, module_visibility=visibility)
        candidate.save()
        self.settings.module_visibility = visibility
        return {"ok": True, "module_visibility": dict(visibility)}

    @bridge_errors
    def fetch_models(self, payload: str | dict) -> dict:
        data = json.loads(payload) if isinstance(payload, str) else payload
        base_url = str(data.get("base_url", "")).strip()
        key = str(data.get("api_key", "")).strip()
        protocol = str(data.get("protocol", "openai-chat"))
        if protocol not in SUPPORTED_PROTOCOLS:
            raise ValueError(msg("error.protocolChoices"))
        profile_id = str(data.get("profile_id", "")).strip()
        if not key and profile_id:
            existing = next((p for p in self.settings.model_profiles if p.id == profile_id), None)
            # Never forward a saved (or environment-backed) key to another URL/protocol.
            if existing and existing.base_url.rstrip("/") == base_url.rstrip("/") and existing.protocol == protocol:
                key = load_model_api_key(profile_id)
        return {"models": list_models(base_url, key, protocol=protocol)}

    @bridge_errors
    def test_model(self, payload: str | dict) -> dict:
        data = json.loads(payload) if isinstance(payload, str) else payload
        base_url = str(data.get("base_url", "")).strip()
        profile_id = str(data.get("profile_id", "")).strip()
        protocol = str(data.get("protocol", "openai-chat"))
        if protocol not in SUPPORTED_PROTOCOLS:
            raise ValueError(msg("error.protocol"))
        key = str(data.get("api_key", "")).strip()
        if not key and profile_id:
            existing = next((p for p in self.settings.model_profiles if p.id == profile_id), None)
            if existing and existing.base_url.rstrip("/") == base_url.rstrip("/") and existing.protocol == protocol:
                key = load_model_api_key(profile_id)
        model = str(data.get("model", "")).strip()
        if not model or (not key and not is_local_base_url(base_url)):
            raise ValueError(msg("error.testFields"))
        return {"message": test_connection(base_url, key, model, protocol=protocol)}

    @bridge_errors
    @settings_lock
    def save_settings(self, payload: str | dict) -> dict:
        data = json.loads(payload) if isinstance(payload, str) else payload
        _save_jev_key(data)
        profiles, active_id = _save_model_profiles(self, data)
        self.settings.model_profiles = profiles
        self.settings.active_model_id = active_id
        if profiles:
            self.settings.deepseek_model = next((p for p in profiles if p.id == active_id), profiles[0]).model
        self.settings.reply_preferences = validate_preferences(
            data.get("reply_preferences", self.settings.reply_preferences))
        self.settings.relationship = str(
            data.get("relationship", self.settings.relationship)).strip()
        self.settings.allowed_titles = _allowed_titles(data.get("allowed_titles", []))
        self.settings.save()
        return self.get_state()

    # ------------------------------------------------------------------
    # Calibration
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Calibration
    # ------------------------------------------------------------------

    def _ensure_selection_idle(self):
        if self.progress.phase() not in {"idle", "error"}:
            raise ValueError(msg("error.busy"))

    @settings_lock
    def get_selection_state(self) -> dict:
        binding = (self._binding_service.status(self.settings.window_binding)
                   if self.settings.selection_mode == "window" else {"status": "none"})
        return {"selection_mode": self.settings.selection_mode, "selection_binding": binding,
                "selection_revision": self._selection_revision, "chat_rect": _rect_data(self.settings.chat_rect)}

    def _publish_selection(self):
        self.progress.update(**self.get_selection_state())

    @bridge_errors
    @settings_lock
    def set_selection_mode(self, mode: str) -> dict:
        if mode not in {"window", "screen"}:
            raise ValueError(msg("binding.invalidMode"))
        with self.progress.lock:
            self._ensure_selection_idle()
            if mode != self.settings.selection_mode:
                candidate = replace(self.settings, selection_mode=mode, chat_rect=None, window_binding=None)
                candidate.save()
                self.settings = candidate
                self._selection_revision += 1
                self._analysis.invalidate()
                self._publish_selection()
        return {"ok": True, **self.get_selection_state()}

    @bridge_errors
    @settings_lock
    def get_binding_candidates(self) -> dict:
        self._ensure_selection_idle()
        return {"ok": True, "candidates": self._binding_service.candidates(self.settings.window_binding)}

    @bridge_errors
    @settings_lock
    def confirm_binding(self, candidate_id: str) -> dict:
        with self.progress.lock:
            self._ensure_selection_idle()
            if self.settings.selection_mode != "window":
                raise ValueError(msg("binding.invalidMode"))
            descriptor = self._binding_service.confirm(self.settings.window_binding, candidate_id)
            candidate = replace(self.settings, window_binding=descriptor)
            candidate.save()
            self.settings = candidate
            self._selection_revision += 1
            self._analysis.invalidate()
            self._publish_selection()
        return {"ok": True, **self.get_selection_state()}

    @bridge_errors
    def start_calibration(self, mode: str | None = None) -> dict:
        requested = mode or self.settings.selection_mode
        if requested not in {"window", "screen"}:
            raise ValueError(msg("binding.invalidMode"))
        client = virtual_screen_rect()
        with self.progress.lock:
            self._ensure_selection_idle()
            self._set_progress(phase="calibrating", status=msg("status.calibrating"))

        def overlay() -> None:
            with self._analysis.capture_lock:
                if self.window:
                    self.window.hide()
                try:
                    select_region(client, self.resolved_language, finish)
                except Exception as exc:
                    self._set_progress(phase="error", status=msg("status.overlayFailed"), error=exc)
                    if self.window:
                        self.window.show()
                        self.window.restore()

        def finish(rect: Rect | None) -> None:
            try:
                if rect and is_usable_selection(rect):
                    descriptor = self._binding_service.bind(rect) if requested == "window" else None
                    with self._lock:
                        changed = (requested != self.settings.selection_mode or
                                   (not self._binding_service.same_target(self.settings.window_binding, descriptor)
                                    if requested == "window" else rect != self.settings.chat_rect))
                        candidate = replace(self.settings, selection_mode=requested, chat_rect=rect, window_binding=descriptor)
                        candidate.save()
                        self.settings = candidate
                        if changed:
                            self._selection_revision += 1
                            self._analysis.invalidate()
                        self._set_progress(status=msg("status.areaSaved"), phase="idle", error="")
                        self._publish_selection()
                elif rect:
                    self._set_progress(status=msg("status.areaSmall"), phase="idle")
                else:
                    self._set_progress(status=msg("status.cancelled"), phase="idle")
            except Exception as exc:
                self._set_progress(phase="error", status=exc, error=exc)
            finally:
                if self.window:
                    self.window.show()
                    self.window.restore()

        threading.Thread(target=overlay, daemon=True).start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    @bridge_errors
    def describe_image(self, payload: dict) -> dict:
        from .vision import image_payload, describe_image
        if payload.get("confirmed") is not True or payload.get("mask") is not False:
            raise ValueError(msg("personal.imageWarning"))
        with self._lock:
            profile = next((p for p in self.settings.model_profiles if p.id == self.settings.active_model_id), None)
            if not profile or (profile.id, profile.model, profile.base_url) != (
                    payload.get("id"), payload.get("model"), payload.get("base_url")):
                raise ValueError(msg("error.profileMissing"))
            key = load_model_api_key(profile.id)
            if not key and not is_local_base_url(profile.base_url):
                raise ValueError(msg("error.testFields"))
        with self._analysis.capture_lock:
            image = image_payload(payload.get("data"))
        return describe_image(profile, key, image, self.resolved_language)

    @bridge_errors
    @settings_lock
    def contact_book(self, action="list", payload=None) -> dict:
        from .personal import contacts
        return contacts(action, payload)

    @bridge_errors
    @settings_lock
    def analyze(self, preferences: dict | None = None, context: dict | None = None, intent: str = "general") -> dict:
        return self._analysis.start(self.settings, self.resolved_language, self.window,
                                    preferences=preferences, context=context, review=True, intent=intent)

    @bridge_errors
    @settings_lock
    def analyze_text(self, payload: str | dict) -> dict:
        data = json.loads(payload) if isinstance(payload, str) else payload
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise ValueError(msg("feature.emptyText"))
        return self._analysis.start(self.settings, self.resolved_language, self.window,
                                   text=data.get("text", ""), preferences=data.get("preferences"), context=data.get("context"),
                                   review=True, intent=data.get("intent", "general"))

    @bridge_errors
    @settings_lock
    def submit_review(self, payload: dict) -> dict:
        return self._analysis.submit_review(payload.get("review_id"), payload.get("messages"),
            self.settings, self.resolved_language, preferences=payload.get("preferences"),
            context=payload.get("context"), intent=payload.get("intent", "general"), window=self.window,
            streaming=payload.get("streaming", False))

    @bridge_errors
    def add_page(self, review_id: str) -> dict:
        return self._analysis.add_page(review_id, self.window)

    @bridge_errors
    def preview_review(self, payload: dict) -> dict:
        return self._analysis.preview_review(payload.get("review_id"), payload.get("messages"),
                                             payload.get("context"))

    @bridge_errors
    def get_review_preview(self, review_id: str, message_id: str) -> dict:
        return self._analysis.review_preview(review_id, message_id)

    @bridge_errors
    def reset_session(self) -> dict:
        with self.progress.lock:
            if self.progress.phase() in {"calibrating", "updating", "updateReady"}:
                raise ValueError(msg("error.busy"))
            self._analysis.invalidate()
            return {"ok": True, **self.progress.poll(-1)}

    @bridge_errors
    def discard_review(self, review_id: str) -> dict:
        return self._analysis.discard_review(review_id)

    @bridge_errors
    def rewrite_reply(self, task_id: str, index: int, action: str, revision: int) -> dict:
        return self._analysis.rewrite(task_id, index, action, revision)

    @bridge_errors
    def undo_reply(self, task_id: str, index: int, revision: int) -> dict:
        return self._analysis.undo_reply(task_id, index, revision)

    @bridge_errors
    def rank_replies(self, task_id: str, revision: int) -> dict:
        return self._analysis.rank(task_id, revision)

    @bridge_errors
    def cancel_analysis(self, task_id: str) -> dict:
        return self._analysis.cancel(task_id)

    @bridge_errors
    @settings_lock
    def retry_analysis(self, task_id: str, stage: str, streaming: bool | None = None) -> dict:
        if stage == "rewrite":
            return self._analysis.retry_rewrite(task_id)
        return self._analysis.retry(task_id, stage, self.window, self.settings.chat_rect, self.settings.window_binding, streaming)

    # ------------------------------------------------------------------
    # Window and clipboard
    # ------------------------------------------------------------------

    @bridge_errors
    @settings_lock
    def set_shortcut(self, enabled: bool) -> dict:
        from .hotkey import CaptureShortcut
        self._shortcut.close()
        if enabled is True:
            self._shortcut = CaptureShortcut()
            if not self.window or not self._shortcut.start(self.window):
                raise ValueError(msg("quick.conflict"))
        return {"ok": True, "active": self._shortcut.active}

    @bridge_errors
    @settings_lock
    def set_compact(self, enabled: bool) -> dict:
        if self.window and enabled is True and not self._full_size:
            size = (self.window.width, self.window.height, self.window.on_top)
            self.window.resize(420, 480)
            self.window.on_top = True
            self._full_size = size
        elif self.window and not enabled and self._full_size:
            width, height, pinned = self._full_size
            self.window.resize(width, height)
            self.window.on_top = pinned
            self._full_size = None
        return {"ok": True, "compact": self._full_size is not None}

    def set_on_top(self, value: bool) -> dict:
        if self.window:
            self.window.on_top = bool(value)
        return {"ok": True}

    @bridge_errors
    @settings_lock
    def set_active_model(self, profile_id: str) -> dict:
        if profile_id and profile_id not in {profile.id for profile in self.settings.model_profiles}:
            raise ValueError(msg("error.profileMissing"))
        self.settings.active_model_id = profile_id
        self.settings.save()
        return {"ok": True}

    @bridge_errors
    def copy_text(self, value: str) -> dict:
        import win32clipboard

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(str(value), win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return {"ok": True}

    # ------------------------------------------------------------------
    # In-app update
    # ------------------------------------------------------------------

    @bridge_errors
    def check_for_updates(self) -> dict:
        return self.updates.check()

    def start_background_check(self) -> None:
        self.updates.start_background_check()

    @bridge_errors
    def download_update(self) -> dict:
        self.updates.download()
        return {"ok": True}

    @bridge_errors
    def cancel_update(self) -> dict:
        self.updates.cancel_download()
        return {"ok": True}

    @bridge_errors
    def apply_update(self) -> dict:
        self.updates.apply()
        # The helper waits for this process to exit. Shut down on a timer so the
        # bridge returns first and Python can run its normal cleanup.
        threading.Timer(0.5, self._shutdown_for_update).start()
        return {"ok": True}

    def _shutdown_for_update(self) -> None:
        try:
            if self.window:
                self.window.destroy()
        except Exception:
            pass
        os._exit(0)


def show_startup_error(locale: str, detail: str) -> None:
    root = tk.Tk()
    root.title(translate("error.startup", locale))
    root.attributes("-topmost", True)
    tk.Label(root, text=detail, wraplength=520, justify="left", padx=24, pady=20).pack()
    tk.Button(root, text=translate("common.close", locale), command=root.destroy, padx=20).pack(pady=(0, 20))
    root.bind("<Escape>", lambda _: root.destroy())
    root.mainloop()


def main() -> None:
    ensure_dpi_awareness()
    api = DesktopApi()
    if getattr(sys, "frozen", False):
        frontend = Path(sys._MEIPASS) / "frontend" / "dist" / "index.html"
    else:
        frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist" / "index.html"
    if not frontend.exists():
        show_startup_error(api.resolved_language, translate("error.frontend", api.resolved_language))
        return
    window = webview.create_window(
        translate("app.title", api.resolved_language, version=__version__),
        frontend.as_uri(),
        width=980,
        height=760,
        min_size=(390, 380),
        resizable=True,
        on_top=True,
    )
    api.window = window
    # Export only the supported bridge methods; do not traverse task caches or
    # native COM objects when pywebview generates its JavaScript API.
    window.expose(*(getattr(api, name) for name in vars(DesktopApi)
                    if not name.startswith("_") and callable(getattr(api, name))))
    api.start_background_check()
    try:
        webview.start(gui="edgechromium", debug=False)
    except Exception as exc:
        show_startup_error(api.resolved_language, translate("error.webview", api.resolved_language))
    finally:
        api._shortcut.close()
        api._analysis.invalidate()


if __name__ == "__main__":
    main()
