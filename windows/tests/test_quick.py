import io
import json
import threading

import pytest

from jev_windows import deepseek_client as client, task_controller
from jev_windows.jev_api import JevCancelledError
from jev_windows.models import ChatSnapshot, Message, Analysis, Rect
from jev_windows.pages import prepend_page
from jev_windows.streaming import preview_replies, read_events
from test_task_controller import join


def page(*texts, title="chat"):
    return ChatSnapshot(title, [Message("me", s) for s in texts], "\n".join(texts))


@pytest.mark.parametrize("older,expected,overlap", [
    (["A", "B", "C"], ["A", "B", "C", "D"], 2),
    (["A", "B"], ["A", "B", "B", "C", "D"], 0),
    (["A", "X"], ["A", "X", "B", "C", "D"], 0),
])
def test_join(older, expected, overlap):
    merged, count = prepend_page(page(*older), page("B", "C", "D"))
    assert [m.text for m in merged.messages] == expected
    assert count == overlap


def test_page_failure_and_original_guard(rig, monkeypatch):
    rig.settings.chat_rect = Rect(0, 0, 800, 600)
    pages = iter([page("B", "C"), page("B", "C"), page("X", title="other"), page("请转账", "B", "C")])
    monkeypatch.setattr(task_controller.workflow.AnalysisService, "capture", lambda *a: next(pages))
    task = rig.controller.start(rig.settings, "en", review=True)["task_id"]
    join(rig.workers[-1])
    for _ in range(2):
        with pytest.raises(ValueError):
            rig.controller.add_page(task, None)
        assert rig.progress.phase() == "idle" and rig.progress.get("review_id") == task
    assert rig.controller.add_page(task, None)["overlap"] == 2
    new = rig.progress.get("review_id")
    assert new != task
    with pytest.raises(ValueError):
        rig.controller.add_page(task, None)
    with pytest.raises(RuntimeError):
        rig.controller.preview_review(new, [{"side": "me", "text": "safe"}])
    assert rig.calls == []


@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses", "anthropic"])
def test_stream_wire(protocol, monkeypatch):
    text = '{"replies":["你好","B","C"]}'
    def event(piece):
        return {"openai-chat": {"choices": [{"delta": {"content": piece}}]},
                "openai-responses": {"type": "response.output_text.delta", "delta": piece},
                "anthropic": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": piece}}}[protocol]
    def request(req, **kwargs):
        assert json.loads(req.data)["stream"] is True
        events = [{"type": "thinking", "thinking": "private"}, event(text[:14]), event(text[14:])]
        response = io.BytesIO(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + b"data: [DONE]\n")
        response.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
        return response
    monkeypatch.setattr(client.urllib.request, "urlopen", request)
    previews = []
    assert client.generate_suggestions(page("hi"), "", Analysis(), "test", protocol=protocol,
                                       on_preview=previews.append) == ["你好", "B", "C"]
    assert previews[0][0].startswith("你")
    assert "private" not in str(previews)


def test_partial_and_cancel():
    assert preview_replies('{"replies":["A","B') == ["A", "B"]
    assert preview_replies('{"replies":["A","\\uD83D') == ["A"]
    assert preview_replies('{"reasoning":"hidden"}') == []
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(JevCancelledError):
        read_events(io.BytesIO(b"data: {}"), "openai-chat", pytest.fail, cancel)


def test_loopback_stream_and_json_fallback():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import time

    requests = []
    finished = threading.Event()
    seen = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body["stream"], self.headers["Accept"]))
            self.send_response(200)
            if len(requests) == 1:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ['{"replies":["你好', '呀","B","C"]}']:
                    event = {"choices": [{"delta": {"content": piece}}]}
                    self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(.15)
                finished.set()
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                content = '{"replies":["A","B","C"]}'
                self.wfile.write(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    with HTTPServer(("127.0.0.1", 0), Model) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for expected in ["你好呀", "A"]:
                replies = client.generate_suggestions(page("hi"), "", Analysis(), "",
                    base_url=f"http://127.0.0.1:{server.server_port}/v1",
                    on_preview=lambda texts: seen.append((texts, finished.is_set())))
                assert replies == [expected, "B", "C"]
        finally:
            server.shutdown()
            worker.join(2)
    assert seen[0] == (["你好"], False)
    assert all(path == "/v1/chat/completions" and stream and "text/event-stream" in accept
               for path, stream, accept in requests)


def test_stream_failure_retry_without_rejudging(rig, monkeypatch):
    attempts = []

    def model(*args, **kwargs):
        attempts.append("on_preview" in kwargs)
        if kwargs.get("on_preview"):
            kwargs["on_preview"](["incomplete"])
            raise ValueError("stream unavailable")
        return ["A", "B", "C"]

    monkeypatch.setattr(task_controller.workflow, "generate_suggestions", model)
    task = rig.controller.start(rig.settings, "en", text="other: hello", review=True)["task_id"]
    join(rig.workers[-1])
    task = rig.controller.submit_review(task, [{"side": "other", "text": "hello"}],
                                        rig.settings, "en", streaming=True)["task_id"]
    join(rig.workers[-1])
    assert rig.progress.get("stream_preview") == []
    assert rig.progress.get("retryable_stages") == ["generate"]
    rig.controller.retry(task, "generate", streaming=False)
    join(rig.workers[-1])
    assert attempts == [True, False]
    assert [name for name, *_ in rig.calls] == ["judge", "rank"]
