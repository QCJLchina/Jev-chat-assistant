import pytest

from jev_windows import capture, windows_api
from jev_windows.capture import TextBox, _boxes_to_messages
from jev_windows.models import Rect
from jev_windows.workflow import capture_without_overlay

from ocr_fixtures import OCR_SCENARIOS


def test_boxes_are_classified_by_side_and_center_rows_ignored():
    area = Rect(100, 100, 1100, 900)
    boxes = [
        TextBox("10:30", Rect(560, 130, 640, 150)),
        TextBox("你今天有空吗", Rect(170, 220, 360, 260)),
        TextBox("晚上可以", Rect(810, 310, 1020, 350)),
    ]

    messages = _boxes_to_messages(boxes, area)

    assert [(item.side, item.text) for item in messages] == [
        ("other", "你今天有空吗"),
        ("me", "晚上可以"),
    ]


def test_ocr_keeps_more_than_ten_messages(monkeypatch):
    area = Rect(0, 0, 1000, 1800)
    boxes = [TextBox(f"message-{index}", Rect(100, 100 + index * 100, 300, 130 + index * 100))
             for index in range(15)]
    monkeypatch.setattr(windows_api, "virtual_screen_rect", lambda: area)
    monkeypatch.setattr(capture, "_ocr_boxes", lambda rect, image: boxes)
    snapshot = capture.capture_desktop_chat(area, lambda rect: (object(), "chat"))
    assert [m.text for m in snapshot.messages] == [f"message-{index}" for index in range(15)]
    assert snapshot.raw_text == "\n".join(box.text for box in boxes)


def test_opposite_bubbles_on_one_row_keep_separate_review_sources():
    sources = []
    messages = _boxes_to_messages([
        TextBox("好", Rect(920, 203, 980, 235), 0.65),
        TextBox("明天", Rect(150, 200, 210, 230), 0.99),
        TextBox("见", Rect(220, 201, 250, 231), 0.98),
    ], Rect(100, 100, 1100, 900), sources)
    assert [(m.side, m.text) for m in messages] == [("other", "明天 见"), ("me", "好")]
    assert [s["bounds"] for s in sources] == [[150, 200, 250, 231], [920, 203, 980, 235]]
    assert [s["confidence"] for s in sources] == [0.98, 0.65]


def test_same_visual_row_is_joined_left_to_right():
    area = Rect(0, 0, 1000, 800)
    boxes = [
        TextBox("明天", Rect(100, 200, 180, 230)),
        TextBox("见", Rect(190, 201, 230, 231)),
    ]

    messages = _boxes_to_messages(boxes, area)

    assert messages[0].text == "明天 见"
    assert messages[0].side == "other"


def test_wrapped_lines_from_one_bubble_are_merged():
    area = Rect(0, 0, 1000, 800)
    boxes = [
        TextBox("这个任务最后", Rect(680, 200, 900, 228)),
        TextBox("需要什么格式", Rect(690, 232, 900, 260)),
    ]

    messages = _boxes_to_messages(boxes, area)

    assert [(item.side, item.text) for item in messages] == [
        ("me", "这个任务最后 需要什么格式")
    ]


@pytest.mark.parametrize("scenario", OCR_SCENARIOS, ids=[s["name"] for s in OCR_SCENARIOS])
def test_frozen_ocr_samples_produce_the_expected_transcript(scenario):
    """Locked baseline for the grouping/merging constants in capture.py.

    A failure here means the row tolerance, merge gap, edge alignment, center
    dead zone changed behaviour for a recorded real layout. The legacy cap
    fixture now explicitly expects all messages under the full-context contract.
    """
    messages = _boxes_to_messages(scenario["boxes"], scenario["area"])

    expected = scenario["expected"]
    if scenario["name"] == "only_the_last_messages_are_sent":
        expected = [("other" if index % 2 == 0 else "me", f"消息{index:02d}")
                    for index in range(14)]
    assert [(item.side, item.text) for item in messages] == expected


def test_frozen_ocr_samples_flow_through_the_desktop_capture(monkeypatch):
    """The same samples must survive the OCR entry point, not just the splitter."""
    scenario = next(s for s in OCR_SCENARIOS if s["name"] == "centered_timestamp_is_not_a_speaker")
    monkeypatch.setattr(windows_api, "virtual_screen_rect", lambda: scenario["area"])
    monkeypatch.setattr(capture, "_ocr_boxes", lambda rect, image: list(scenario["boxes"]))

    snapshot = capture.capture_desktop_chat(
        scenario["area"], capture_frame=lambda rect: (object(), "标题栏"),
    )

    assert snapshot.title == "标题栏"
    assert [(message.side, message.text) for message in snapshot.messages] == scenario["expected"]
    assert "10:30" in snapshot.raw_text, "raw_text keeps every box for the safety scan"


def test_desktop_window_is_restored_before_ocr(monkeypatch):
    area = Rect(0, 0, 1000, 800)
    frame = object()
    events = []
    monkeypatch.setattr(windows_api, "virtual_screen_rect", lambda: area)

    def recognize(rect, image):
        assert rect == area
        assert image is frame
        events.append("ocr")
        return [TextBox("你好", Rect(100, 200, 200, 230))]

    monkeypatch.setattr(capture, "_ocr_boxes", recognize)

    def capture_frame(rect):
        assert rect == area
        return capture_without_overlay(
            lambda: events.append("hide"),
            lambda: events.append("show"),
            lambda: (frame, "聊天窗口"),
            settle=lambda _: None,
        )

    snapshot = capture.capture_desktop_chat(area, capture_frame)

    assert events == ["hide", "show", "ocr"]
    assert snapshot.title == "聊天窗口"
    assert [(message.side, message.text) for message in snapshot.messages] == [("other", "你好")]
