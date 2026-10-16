"""The split settings-persistence helpers, driven directly.

`save_settings` is now orchestration over these helpers, so each one can be
tested on its own: profile validation, credential reconciliation, and the
Jev-key clear-vs-write precedence.
"""
import threading
from types import SimpleNamespace

import pytest

from jev_windows import app, config
from jev_windows.i18n import describe
from jev_windows.config import AppConfig, ModelProfile


class Recorder:
    """Captures credential writes so no real key is ever touched."""

    def __init__(self):
        self.saved_model_keys = {}
        self.deleted_model_keys = []
        self.saved_jev_keys = []
        self.deleted_jev = 0

    def install(self, monkeypatch):
        monkeypatch.setattr(app, "save_model_api_key", lambda pid, key: self.saved_model_keys.__setitem__(pid, key))
        monkeypatch.setattr(app, "delete_model_api_key", self.deleted_model_keys.append)
        monkeypatch.setattr(app, "save_api_key", self.saved_jev_keys.append)
        monkeypatch.setattr(app, "delete_api_key", lambda: setattr(self, "deleted_jev", self.deleted_jev + 1))
        return self


@pytest.fixture
def settings():
    return AppConfig(model_profiles=[], active_model_id="")


@pytest.fixture
def recorder(monkeypatch):
    return Recorder().install(monkeypatch)


def _unused_key(item):
    return {"id": item["id"], "base_url": item["base_url"], "model": "m",
            "protocol": item["protocol"], "api_key": item.get("api_key", "")}


def test_jev_key_clear_wins_over_a_typed_key(recorder):
    app._save_jev_key({"jev_api_key": "typed", "clear_jev_key": True})
    assert recorder.deleted_jev == 1
    assert recorder.saved_jev_keys == []


def test_jev_key_write_only_when_non_blank(recorder):
    app._save_jev_key({"jev_api_key": "  typed  "})
    assert recorder.saved_jev_keys == ["typed"]
    app._save_jev_key({"jev_api_key": "   "})
    assert recorder.saved_jev_keys == ["typed"]


def test_jev_key_untouched_when_absent(recorder):
    app._save_jev_key({"relationship": "changed"})
    assert recorder.saved_jev_keys == [] and recorder.deleted_jev == 0


@pytest.mark.parametrize("payload,key_name", [
    ({"id": "bad id!", "base_url": "https://x.test", "model": "m"}, "error.profileId"),
    ({"id": "ok", "base_url": "", "model": "m"}, "error.profileFields"),
    ({"id": "ok", "base_url": "https://x.test", "model": ""}, "error.profileFields"),
    ({"id": "ok", "base_url": "https://x.test", "model": "m", "protocol": "grpc"}, "error.profileProtocol"),
    ({"id": "ok", "base_url": "https://x.test", "model": "m", "max_tokens": 0}, "error.tokens"),
    ({"id": "ok", "base_url": "https://x.test", "model": "m", "max_tokens": 999999}, "error.tokens"),
])
def test_each_profile_rejection_names_its_field(payload, key_name):
    with pytest.raises(ValueError) as caught:
        app._model_profile(payload)
    assert describe(caught.value)["key"] == key_name


def test_profile_name_defaults_to_model_and_is_truncated():
    profile = app._model_profile({"base_url": "https://x.test", "model": "gpt-test"})
    assert profile.name == "gpt-test"
    long = app._model_profile({"name": "n" * 200, "base_url": "https://x.test", "model": "m"})
    assert len(long.name) == 80


def test_duplicate_ids_are_rejected_and_keys_reconciled(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://old.test", "m")]
    item = {"id": "a", "base_url": "https://new.test", "model": "m"}
    with pytest.raises(ValueError) as caught:
        app._save_model_profiles(SimpleNamespace(settings=settings), {"profiles": [item, dict(item)]})
    assert describe(caught.value)["key"] == "error.duplicateId"


def test_retargeting_a_profile_drops_its_saved_key(settings, recorder):
    """A stored key belongs to one destination and must not follow a retarget."""
    settings.model_profiles = [ModelProfile("a", "A", "https://old.test", "m")]
    payload = {"profiles": [{"id": "a", "base_url": "https://new.test", "model": "m", "protocol": "openai-chat"}]}
    profiles, active = app._save_model_profiles(SimpleNamespace(settings=settings), payload)
    assert [p.id for p in profiles] == ["a"] and active == "a"
    assert recorder.deleted_model_keys == ["a"]
    assert recorder.saved_model_keys == {}


def test_changing_only_the_protocol_also_drops_the_key(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://x.test", "m")]
    payload = {"profiles": [{"id": "a", "base_url": "https://x.test", "model": "m", "protocol": "anthropic"}]}
    app._save_model_profiles(SimpleNamespace(settings=settings), payload)
    assert recorder.deleted_model_keys == ["a"]


def test_an_unchanged_destination_keeps_its_saved_key(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://x.test/v1", "m")]
    payload = {"profiles": [{"id": "a", "base_url": "https://x.test/v1/", "model": "m", "protocol": "openai-chat"}]}
    app._save_model_profiles(SimpleNamespace(settings=settings), payload)
    assert recorder.deleted_model_keys == []


def test_a_typed_key_is_stored_for_a_retargeted_profile(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://old.test", "m")]
    payload = {"profiles": [{"id": "a", "base_url": "https://new.test", "model": "m",
                             "api_key": "fresh", "protocol": "openai-chat"}]}
    app._save_model_profiles(SimpleNamespace(settings=settings), payload)
    assert recorder.saved_model_keys == {"a": "fresh"}
    assert recorder.deleted_model_keys == []


def test_removed_profiles_lose_their_keys(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://x.test", "m"),
                               ModelProfile("b", "B", "https://y.test", "m")]
    profiles, active = app._save_model_profiles(SimpleNamespace(settings=settings), {"profiles": [
        {"id": "a", "base_url": "https://x.test", "model": "m", "protocol": "openai-chat"}]})
    assert [p.id for p in profiles] == ["a"] and active == "a"
    assert recorder.deleted_model_keys == ["b"]


def test_active_id_falls_back_to_the_first_profile(settings, recorder):
    payload = {"profiles": [
        {"id": "a", "base_url": "https://x.test", "model": "m"},
        {"id": "b", "base_url": "https://y.test", "model": "m"}]}
    _profiles, active = app._save_model_profiles(SimpleNamespace(settings=settings), {**payload, "active_model_id": "gone"})
    assert active == "a"


def test_clearing_every_profile_also_clears_the_active_id(settings, recorder):
    settings.model_profiles = [ModelProfile("a", "A", "https://x.test", "m")]
    profiles, active = app._save_model_profiles(SimpleNamespace(settings=settings), {"profiles": []})
    assert profiles == [] and active == ""
    assert recorder.deleted_model_keys == ["a"]


@pytest.mark.parametrize("value,expected", [
    (["工作群", " 闲聊 "], ["工作群", "闲聊"]),
    ("工作群，闲聊", ["工作群", "闲聊"]),
    ("a,b", ["a", "b"]),
    ("", []),
    ([], []),
])
def test_allowed_titles_normalisation(value, expected):
    assert app._allowed_titles(value) == expected


def test_allowed_titles_drops_blank_strings():
    assert app._allowed_titles(["x", "  ", ""]) == ["x"]


def test_profile_payload_reaches_the_helpers_through_the_bridge(tmp_path, monkeypatch, recorder):
    """End to end: persist only in the test directory, never in APPDATA."""
    user_appdata = tmp_path / "user-appdata"
    user_settings = user_appdata / config.APP_NAME / "settings.json"
    user_settings.parent.mkdir(parents=True)
    user_settings.write_text('{"relationship":"real-user-sentinel"}', encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(user_appdata))
    assert config.config_dir().is_relative_to(tmp_path)
    assert config.config_dir() != user_settings.parent
    monkeypatch.setattr(config.AppConfig, "load", classmethod(lambda cls: cls(model_profiles=[], active_model_id="")))
    monkeypatch.setattr(app, "load_api_key", lambda: "")
    monkeypatch.setattr(app, "load_model_api_key", lambda _id: "")
    api = app.DesktopApi()
    result = api.save_settings({
        "profiles": [{"id": "p1", "name": "P", "base_url": "https://x.test", "model": "m", "api_key": "typed"}],
        "active_model_id": "p1", "allowed_titles": "工作群，闲聊", "relationship": "朋友",
        "reply_preferences": {"length": "detailed"}})
    assert result.get("ok") is not False, result.get("error_message")
    assert api.settings.allowed_titles == ["工作群", "闲聊"]
    assert api.settings.relationship == "朋友"
    assert api.settings.active_model_id == "p1"
    assert recorder.saved_model_keys == {"p1": "typed"}
    assert result["limits"] == app.LIMITS
    assert (config.config_dir() / "settings.json").is_file()
    assert user_settings.read_text(encoding="utf-8") == '{"relationship":"real-user-sentinel"}'


def test_a_rejected_profile_leaves_stored_settings_untouched(tmp_path, monkeypatch, recorder):
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    original = AppConfig(model_profiles=[], active_model_id="", relationship="original")
    original.save()
    monkeypatch.setattr(app, "load_api_key", lambda: "")
    monkeypatch.setattr(app, "load_model_api_key", lambda _id: "")
    api = app.DesktopApi.__new__(app.DesktopApi)
    api.settings = original
    api.resolved_language = "zh-CN"
    api._lock = threading.RLock()
    api.progress = type("P", (), {"lock": threading.RLock(), "rendered": lambda s: {}, "revision": lambda s: 0})()
    result = api.save_settings({
        "profiles": [{"id": "bad id!", "base_url": "https://x.test", "model": "m"}],
        "relationship": "changed"})
    assert result["ok"] is False
    assert result["error_message"]["key"] == "error.profileId"
    assert api.settings.relationship == "original"
    assert config.AppConfig.load().relationship == "original"