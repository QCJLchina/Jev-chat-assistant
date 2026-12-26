"""Read bounded model event streams. Never show raw events or reasoning."""
import json
import re
import time

from .jev_api import JevCancelledError


def preview_replies(content):
    start = re.match(r'^\s*(?:\x60{3}(?:json)?\s*)?\{\s*"replies"\s*:\s*\[\s*', content, re.I)
    if not start:
        return []
    tail = content[start.end():]
    texts = []
    while tail.startswith('"') and len(texts) < 3:
        try:
            value, end = json.JSONDecoder().raw_decode(tail)
        except json.JSONDecodeError:
            # A token can split an escape sequence. Wait for a complete escape.
            try:
                value = json.loads(tail + '"')
            except json.JSONDecodeError:
                break
            end = len(tail)
        if not value.strip() or re.search(r'[\ud800-\udfff]', value):
            break
        texts.append(value)
        separator = re.match(r'\s*,\s*', tail[end:])
        if not separator:
            break
        tail = tail[end + separator.end():]
    return texts


def read_events(response, protocol, publish, cancel):
    content = ""
    last = 0
    size = 0
    while True:
        line = response.readline(262145)
        if not line:
            break
        if len(line) > 262144:
            raise ValueError("event limit")
        if cancel is not None and cancel.is_set():
            raise JevCancelledError("Reply request cancelled")
        size += len(line)
        if size > 2_000_000:
            raise ValueError("stream limit")
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        if not data:
            continue
        event = json.loads(data)
        kind = event.get("type")
        if event.get("error") or kind in {"error", "response.failed", "response.incomplete"}:
            raise ValueError("stream rejected")
        if protocol == "openai-chat":
            choices = event.get("choices")
            piece = choices[0].get("delta", {}).get("content") if choices else None
        elif protocol == "openai-responses":
            piece = event.get("delta") if kind == "response.output_text.delta" else None
        else:
            delta = event.get("delta", {})
            piece = delta.get("text") if kind == "content_block_delta" and delta.get("type") == "text_delta" else None
        if not isinstance(piece, str) or not piece:
            continue
        content += piece
        if len(content) > 65536:
            raise ValueError("reply limit")
        now = time.monotonic()
        if now - last >= 0.12:
            texts = preview_replies(content)
            if texts:
                publish(texts)
                last = now
    return content
