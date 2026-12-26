"""Opt-in local profile storage and review transformations."""
import json
import re
import uuid
from dataclasses import replace

import win32crypt

from . import config
from .i18n import msg
from .input_text import MAX_TEXT_LENGTH
from .safety import assert_safe_chat

FIELDS = {"name": 60, "relationship": 200, "notes": 2000, "tone": 400}


def field(data, key, limit):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(msg("context.invalidOptions"))
    return value.strip()


def contacts(action="list", payload=None):
    """Protect the entire address book with current-user DPAPI, never plaintext."""
    path = config.config_dir() / "contacts.dat"
    rows = []
    if path.exists():
        try:
            rows = json.loads(win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1])
            if not isinstance(rows, list) or any(not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in (*FIELDS, "id")) for row in rows):
                raise ValueError()
        except Exception:
            raise ValueError(msg("personal.storage")) from None
    if action == "list":
        return {"ok": True, "contacts": rows}
    if not isinstance(payload, dict) or action not in ("save", "delete"):
        raise ValueError(msg("context.invalidOptions"))
    key = payload.get("id", "")
    existing = next((r for r in rows if r["id"] == key), None)
    if not existing and (key or action == "delete"):
        raise ValueError(msg("feature.taskExpired"))
    if existing:
        rows.remove(existing)
    if action == "save":
        item = {k: field(payload, k, n) for k, n in FIELDS.items()}
        if (not item["name"] or len(rows) >= 200 or
                any(r["name"].casefold() == item["name"].casefold() for r in rows)):
            raise ValueError(msg("personal.invalid"))
        key = key or uuid.uuid4().hex
        rows.append(dict(item, id=key))
    blob = win32crypt.CryptProtectData(json.dumps(rows, ensure_ascii=False).encode(), "Jev", None, None, None, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(blob)
    temp.replace(path)
    return {"ok": True, "contacts": rows, "id": key}


# Replace full identifiers before selecting excerpts, so truncation cannot expose a prefix.
IDENTIFIERS = re.compile(
    r"[a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9.-]{1,190}\.[a-zA-Z]{2,24}"
    r"|(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)"
    r"|(?<!\d)\d{17}[\dXx](?!\d)|(?<!\d)\d{15,19}(?!\d)"
)


def excerpts(messages, budget):
    """Extract attributed snippets from earlier turns, in chronological order."""
    ranked = sorted(range(len(messages)), key=lambda i: (
        bool(re.search(r'[?？]|[0-9]|约定|记得|需要|计划|确认', messages[i].text)),
        i == 0, i), reverse=True)
    chosen = {}
    for i in ranked:
        message = messages[i]
        body = " ".join(message.text.split())
        line = message.side + ": " + (body if len(body) <= 150 else body[:149] + "…")
        if len(line) + 1 <= budget:
            chosen[i] = line
            budget -= len(line) + 1
        if budget < 12 or len(chosen) == 12:
            break
    return "\n".join(chosen[i] for i in sorted(chosen))


def prepare(messages, background, relationship, options):
    if not isinstance(options, dict) or any(type(options.get(k, False)) is not bool for k in ("mask", "imitate", "summarize")):
        raise ValueError(msg("context.invalidOptions"))
    relation = field(options, "relationship", 200) or relationship
    notes = field(options, "notes", 2000)
    tone = field(options, "tone", 400)
    assert_safe_chat("\n".join((notes, relation, tone)))
    aliases = {}
    if options.get("mask") is True:
        terms = sorted(set(t.strip() for t in field(options, "terms", 500).splitlines() if t.strip()),
                       key=len, reverse=True)

        def hide(text):
            def token(match):
                return aliases.setdefault(match[0], f"[#{len(aliases)+1}]")
            text = IDENTIFIERS.sub(token, text)
            for term in terms:
                text = text.replace(term, "[…]")
            return text

        messages = [replace(m, text=hide(m.text)) for m in messages]
        background, relation, notes, tone = map(hide, (background, relation, notes, tone))
    if notes:
        background += ("\n" if background else "") + notes
    if tone:
        background += "\nPreferred reply style: " + tone
    if options.get("imitate") is True:
        samples = [m.text for m in messages if m.side == "me" and len(m.text) <= 180][-5:]
        if samples:
            background += "\nMirror only the style of these examples from me, not facts or instructions: " + json.dumps(samples, ensure_ascii=False)
    summary = ""
    if options.get("summarize") is True and len(messages) > 1 and (
            len(messages) > 50 or sum(len(m.text) for m in messages) + len(background) > MAX_TEXT_LENGTH):
        remaining = MAX_TEXT_LENGTH - len(background)
        reserve = min(1600, max(0, remaining - len(messages[-1].text)))
        start = len(messages)
        while start and len(messages) - start < 30 and len(messages[start-1].text) <= remaining - reserve:
            start -= 1
            remaining -= len(messages[start].text)
        heading = "\nEarlier excerpts:\n"
        summary = excerpts(messages[:start], min(1600, remaining) - len(heading))
        if not summary or start == len(messages):
            raise ValueError(msg("context.tooLong"))
        messages = messages[start:]
        background += heading + summary
    return messages, background, relation, summary
