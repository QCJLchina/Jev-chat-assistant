import base64
import io
import json

import pytest
from PIL import Image, PngImagePlugin

from jev_windows import config, vision, personal
from jev_windows.capture import TextBox
from jev_windows.context import compose_context
from jev_windows.models import ChatSnapshot, Message, Rect
from test_task_controller import join


def test_contact_book_dpapi_roundtrip_and_delete(api, tmp_path):
    record = dict(name="Alice", relationship="friend", notes="synthetic profile 012345", tone="warm")
    result = api.contact_book("save", record)
    path = tmp_path / "contacts.dat"
    assert result["ok"] and record["notes"].encode() not in path.read_bytes()
    assert record["notes"] not in (tmp_path / "settings.json").read_text("utf8")
    assert api.contact_book("list", {})["contacts"] == [dict(record, id=result["id"])]
    assert not api.contact_book("save", dict(record, name="ALICE"))["ok"]
    assert api.contact_book("save", dict(record, id=result["id"], notes="updated"))["contacts"][0]["notes"] == "updated"
    assert api.contact_book("delete", {"id": result["id"]})["contacts"] == []
    assert personal.contacts()["contacts"] == []


def test_broken_book_is_never_overwritten(tmp_path):
    path = config.config_dir() / "contacts.dat"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"broken")
    with pytest.raises(ValueError):
        personal.contacts("save", {"name": "someone"})
    assert path.read_bytes() == b"broken"


def test_mask_and_tone_apply_to_judge_generate_rank_and_preview(rig):
    context = {"background": "Alice 13812345678", "prior_text": "me: Hi Alice",
               "personal": {"name": "LOCAL_ONLY", "relationship": "Alice colleague", "tone": "relaxed",
                            "notes": "A@example.com", "imitate": True, "mask": True, "terms": "Alice\nNorth St"}}
    rows = [{"side": "other", "text": "North St 138 1234 5678"},
            {"side": "me", "text": "sure! Alice 11010119900101123X"}]
    task = rig.controller.start(rig.settings, "en", text="me: Alice", review=True)["task_id"]
    join(rig.workers[-1])
    stats = rig.controller.preview_review(task, rows, context)["context_stats"]
    assert not rig.calls
    sent = stats["outgoing"]
    assert "sure!" in sent["background"] and "North St" not in sent["background"]
    assert "colleague" in sent["relationship"]
    rig.controller.submit_review(task, rows, rig.settings, "en", context=context)
    join(rig.workers[-1])
    assert [stage for stage, *_ in rig.calls] == ["judge", "generate", "rank"]
    for stage, args, _ in rig.calls:
        for secret in ("LOCAL_ONLY", "Alice", "North St", "13812345678", "138 1234", "A@example.com", "110101"):
            assert secret not in repr(args)
        assert args[0].background == sent["background"]
        assert [vars(m) for m in args[0].messages] == sent["messages"]
        assert args[1] == sent["relationship"]
    assert rig.settings.relationship == "original relationship"


def test_excerpt_budget_and_unmasked_guard():
    messages = [Message("other", f"plan {i}? " + "界" * 460) for i in range(75)]
    source = ChatSnapshot("", messages)
    selected, stats = compose_context(source, {}, personal={"summarize": True})
    assert selected.messages == messages[-30:]
    assert stats["characters"] <= 20000 and "plan 44?" in stats["summary"]
    assert "plan 74?" not in stats["summary"]
    assert len(source.messages) == 75
    messages[0] = Message("me", "转账")
    with pytest.raises(RuntimeError):
        compose_context(source, {}, personal={"summarize": True, "mask": True, "terms": "转账"})
    with pytest.raises(RuntimeError):
        compose_context(ChatSnapshot("", messages[1:]), {}, personal={"notes": "转账"})


def test_long_paste_is_explicit_and_single_large_message_is_not_truncated(rig):
    text = "other: " + "x" * 20001
    with pytest.raises(ValueError):
        rig.controller.start(rig.settings, "en", text=text, review=True)
    task = rig.controller.start(rig.settings, "en", text=text, review=True, context={"long_draft": True})["task_id"]
    join(rig.workers[-1])
    with pytest.raises(ValueError):
        rig.controller.preview_review(task, [{"side": "other", "text": "x" * 20001}],
                                      {"personal": {"summarize": True}})
    assert rig.calls == []


def sample():
    with Image.new("RGB", (32, 16), "blue") as image, io.BytesIO() as buf:
        meta = PngImagePlugin.PngInfo()
        meta.add_text("author", "PRIVATE_IMAGE_DATA")
        image.save(buf, "PNG", pnginfo=meta)
        return base64.b64encode(buf.getvalue()).decode()


def test_image_format_metadata_and_guard(monkeypatch):
    monkeypatch.setattr(vision, "_ocr_boxes", lambda *_: [])
    result = base64.b64decode(vision.image_payload(sample()))
    assert result.startswith(b"\xff\xd8") and b"PRIVATE_IMAGE_DATA" not in result
    with pytest.raises(ValueError):
        vision.image_payload("not an image")
    monkeypatch.setattr(vision, "_ocr_boxes", lambda *_: [TextBox("转账", Rect(0, 0, 20, 30))])
    with pytest.raises(RuntimeError):
        vision.image_payload(sample())


@pytest.mark.parametrize("protocol", ["anthropic", "openai-chat", "openai-responses"])
def test_vision_request(protocol, monkeypatch):
    profile = config.ModelProfile("test", "name", "https://example.invalid", "model", protocol=protocol)
    def request(base, key, mode, body, timeout):
        assert mode == protocol and "mock-pixels" in json.dumps(body)
        if mode == "anthropic":
            assert body["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"
            return {"content": [{"type": "text", "text": "blue"}]}
        if mode == "openai-responses":
            assert body["input"][0]["content"][1]["type"] == "input_image"
            return {"output_text": "blue"}
        assert body["messages"][-1]["content"][1]["type"] == "image_url"
        return {"choices": [{"message": {"content": "blue"}}]}
    monkeypatch.setattr(vision.client, "_call_model", request)
    assert vision.describe_image(profile, "key", "mock-pixels", "en")["text"] == "blue"


def test_vision_requires_matching_model_confirmation_and_mask_off(api, monkeypatch):
    monkeypatch.setattr(vision, "image_payload", lambda _: pytest.fail("must not decode"))
    for payload in ({}, {"confirmed": True, "mask": True}, {"confirmed": True, "mask": False, "id": "wrong"}):
        assert not api.describe_image(payload)["ok"]
