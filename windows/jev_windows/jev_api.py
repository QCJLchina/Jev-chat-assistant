from __future__ import annotations

from .i18n import msg

import json
import socket
import time
from threading import Event
import urllib.error
import urllib.request

from .questions import JUDGE_QUESTIONS, build_rank_question, build_state

from .models import Analysis, ChatSnapshot


SYSTEM_ONE_URL = "https://api.typesafe.ai/v1/systemone"
JEV_MODEL = "jev-latest"


class JevApiError(RuntimeError):
    def __init__(self, message, status: int | None = None):
        super().__init__(message)
        self.status = status


class JevCancelledError(JevApiError):
    """The caller cancelled a Jev request or retry backoff."""


def _check_cancelled(cancel_event: Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JevCancelledError("Jev request cancelled")


def _retry_wait(cancel_event: Event | None) -> None:
    if cancel_event is None:
        time.sleep(1)
    elif cancel_event.wait(1):
        raise JevCancelledError("Jev request cancelled")


def _post(key: str, body: dict, timeout: float = 20, *, cancel_event: Event | None = None) -> dict:
    _check_cancelled(cancel_event)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(2):
        _check_cancelled(cancel_event)
        request = urllib.request.Request(
            SYSTEM_ONE_URL,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
                _check_cancelled(cancel_event)
                return result
        except urllib.error.HTTPError as exc:
            _check_cancelled(cancel_event)
            status = exc.code
            exc.close()
            if status in (429, 500, 502, 503, 529) and attempt == 0:
                _retry_wait(cancel_event)
                continue
            readable = {
                401: msg("error.jev401"),
                403: msg("error.jev403"),
                422: msg("error.jev422"),
                429: msg("error.jev429"),
            }.get(status, msg("error.jevHttp", status=status))
            raise JevApiError(readable, status) from None
        except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
            _check_cancelled(cancel_event)
            last_error = exc
            if attempt == 0:
                _retry_wait(cancel_event)
                continue
    if isinstance(last_error, (TimeoutError, socket.timeout)) or isinstance(getattr(last_error, "reason", None), (TimeoutError, socket.timeout)):
        raise JevApiError(msg("error.jevTimeout")) from None
    raise JevApiError(msg("error.jevConnect")) from None


def _state(snapshot: ChatSnapshot, relationship: str) -> dict:
    # Keep the calibrated question set's historical wire labels.
    messages = [("me" if message.side == "me" else "her", message.text) for message in snapshot.messages]
    if snapshot.background:
        relationship = f"{relationship}\n\nBackground (user-provided context, not chat messages):\n{snapshot.background}"
    return build_state(messages, relationship, message_limit=None)


def _choice(answers: dict, name: str) -> str:
    value = answers.get(name) or {}
    return str(value.get("choice") or value.get("answer") or "")


def _number(answers: dict, name: str, *keys: str) -> float | None:
    value = answers.get(name) or {}
    for key in keys:
        number = value.get(key)
        if isinstance(number, (int, float)):
            return float(number)
    return None


def judge(snapshot: ChatSnapshot, relationship: str, key: str, *, cancel_event: Event | None = None) -> Analysis:
    _check_cancelled(cancel_event)
    start = time.monotonic()
    response = _post(
        key,
        {"model": JEV_MODEL, "state": _state(snapshot, relationship), "questions": JUDGE_QUESTIONS},
        **({"cancel_event": cancel_event} if cancel_event is not None else {}),
    )
    answers = response.get("answers") or {}
    return Analysis(
        true_intent=_choice(answers, "true_intent"),
        danger_level=_number(answers, "danger_level", "score", "answer"),
        need=_choice(answers, "she_needs"),
        best_action=_choice(answers, "best_action"),
        should_reply_now=_number(answers, "should_reply_now", "noul", "answer"),
        tension_resolved=_number(answers, "tension_resolved", "noul", "answer"),
        latency_ms=int((time.monotonic() - start) * 1000),
    )


def recommend_replies(
    snapshot: ChatSnapshot,
    relationship: str,
    candidates: list[str],
    key: str,
    *,
    cancel_event: Event | None = None,
) -> list[dict]:
    """Return Jev's original per-candidate probabilities and selected confidence."""
    _check_cancelled(cancel_event)
    if len(candidates) != 3:
        raise ValueError("recommend_replies expects exactly three candidates")
    response = _post(
        key,
        {
            "model": JEV_MODEL,
            "state": _state(snapshot, relationship),
            "questions": build_rank_question(candidates),
        },
        **({"cancel_event": cancel_event} if cancel_event is not None else {}),
    )
    answer = (response.get("answers") or {}).get("best_reply") or {}
    keys = ["reply_a", "reply_b", "reply_c"]
    selected = str(answer.get("choice") or answer.get("answer") or "")
    confidence = answer.get("confidence")
    confidence = float(confidence) if isinstance(confidence, (int, float)) else None
    raw_probabilities = answer.get("probabilities") or {}
    probabilities = {
        item: float(raw_probabilities[item])
        for item in keys
        if isinstance(raw_probabilities.get(item), (int, float))
    }
    scored = [(index, probabilities.get(item)) for index, item in enumerate(keys)]
    present = [(index, score) for index, score in scored if score is not None]
    winner = None
    if present:
        highest = max(score for _, score in present)
        tied = [index for index, score in present if score == highest]
        selected_index = keys.index(selected) if selected in keys else None
        winner = selected_index if selected_index in tied else tied[0]
    elif selected in keys:
        winner = keys.index(selected)

    return [
        {
            "text": text,
            "probability": probabilities.get(item),
            "confidence": confidence if item == selected else None,
            "recommended": index == winner,
        }
        for index, (item, text) in enumerate(zip(keys, candidates))
    ]

