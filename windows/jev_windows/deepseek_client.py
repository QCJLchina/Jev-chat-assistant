from __future__ import annotations

from .i18n import msg

import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from .models import Analysis, ChatSnapshot
from .reply_preferences import build_reply_prompt, resolve_preferences
from .reply_intent import intent_prompt
from .safety import assert_safe_chat


DEFAULT_API_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_PROTOCOL = "openai-chat"
SUPPORTED_PROTOCOLS = {"openai-chat", "openai-responses", "anthropic"}
ANTHROPIC_VERSION = "2023-06-01"


class DeepSeekError(RuntimeError):
    """Model-service failure. Carries the HTTP status as data, not as prose."""

    def __init__(self, message, status: int | None = None):
        super().__init__(message)
        self.status = status


def is_local_base_url(base_url: str) -> bool:
    """Only explicit HTTP(S) loopback hosts may omit model-service credentials."""
    try:
        parsed = urllib.parse.urlsplit(base_url.strip())
        return parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


def _endpoint(base_url: str, endpoint: str, protocol: str = DEFAULT_PROTOCOL) -> str:
    value = (base_url or DEFAULT_API_BASE_URL).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise DeepSeekError(msg("error.url"))
    if parsed.scheme == "http" and not is_local_base_url(value):
        raise DeepSeekError(msg("error.https"))
    if protocol not in SUPPORTED_PROTOCOLS:
        raise DeepSeekError(msg("error.protocol"))
    path = parsed.path.rstrip("/")
    suffixes = {"/models", "/chat/completions", "/responses", "/messages"}
    for suffix in suffixes:
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    if not path and parsed.hostname == "api.anthropic.com":
        path = "/v1"
    elif not path and parsed.hostname == "api.openai.com":
        path = "/v1"
    path = f"{path}/{endpoint}" if path else f"/{endpoint}"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def _headers(key: str, protocol: str, *, json_body: bool = False) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if json_body:
        headers["Content-Type"] = "application/json; charset=utf-8"
    if protocol == "anthropic":
        headers["anthropic-version"] = ANTHROPIC_VERSION
        if key:
            headers["x-api-key"] = key
    else:
        if key:
            headers["Authorization"] = f"Bearer {key}"
    return headers


def _request_json(
    base_url: str,
    path: str,
    key: str,
    protocol: str,
    *,
    body: dict | None = None,
    timeout: float = 35,
    query: dict[str, str] | None = None,
    on_preview=None, cancel_event=None,
) -> dict:
    url = _endpoint(base_url, path, protocol)
    if query:
        parsed = urllib.parse.urlsplit(url)
        old_query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
            urllib.parse.urlencode([*old_query, *query.items()]), ""))
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method="POST" if body is not None else "GET",
        headers=_headers(key, protocol, json_body=body is not None),
    )
    if on_preview:
        request.add_header("Accept", "text/event-stream, application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if on_preview and "text/event-stream" in response.headers.get("Content-Type", "").lower():
                from .streaming import read_events
                try:
                    return {"_stream": read_events(response, protocol, on_preview, cancel_event)}
                except (ValueError, AttributeError, IndexError, TypeError):
                    raise DeepSeekError(msg("error.repliesInvalid")) from None
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in {404, 405} and path == "models":
            raise DeepSeekError(msg("error.noModelsEndpoint")) from None
        message = {
            401: msg("error.model401"),
            403: msg("error.model403"),
            402: msg("error.model402"),
            404: msg("error.model404"),
            429: msg("error.model429"),
        }.get(exc.code, msg("error.modelHttp", status=exc.code))
        # Carry the status code as machine-readable data. Callers must not have to
        # parse it back out of localized text, which changes with the UI language.
        raise DeepSeekError(message, exc.code) from None
    except (TimeoutError, socket.timeout) as exc:
        raise DeepSeekError(msg("error.modelTimeout")) from None
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
            raise DeepSeekError(msg("error.modelTimeout")) from None
        raise DeepSeekError(msg("error.modelConnect")) from None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DeepSeekError(msg("error.modelData")) from exc


def error_status(error: Exception) -> int | None:
    """Return the HTTP status carried by a model-service error, if any."""
    return getattr(error, "status", None)


def list_models(base_url: str, key: str = "", timeout: float = 12, protocol: str = DEFAULT_PROTOCOL) -> list[str]:
    # Some gateways expose /models publicly, others require the API key.
    # Try unauthenticated first; retry once with the user's key on 401.
    try:
        payload = _request_json(base_url, "models", "", protocol, timeout=timeout)
    except DeepSeekError as exc:
        if not key or error_status(exc) != 401:
            raise
        payload = _request_json(base_url, "models", key, protocol, timeout=timeout)
    try:
        data = payload["data"]
        models = sorted({str(item["id"]).strip() for item in data if item.get("id")})
    except (KeyError, TypeError, AttributeError) as exc:
        raise DeepSeekError(msg("error.modelListFormat")) from exc

    if protocol == "anthropic" and payload.get("has_more") and models:
        after_id = str(payload.get("last_id") or models[-1])
        for _ in range(9):
            page = _request_json(base_url, "models", key, protocol, timeout=timeout, query={"after_id": after_id})
            try:
                page_models = [str(item["id"]).strip() for item in page["data"] if item.get("id")]
            except (KeyError, TypeError, AttributeError) as exc:
                raise DeepSeekError(msg("error.modelPagination")) from exc
            models.extend(page_models)
            if not page.get("has_more") or not page_models:
                break
            after_id = str(page.get("last_id") or page_models[-1])
    models = sorted(set(models))
    if not models:
        raise DeepSeekError(msg("error.emptyModels"))
    return models


def _message_body(protocol: str, model: str, system: str, user: str, max_tokens: int) -> dict:
    if protocol == "openai-responses":
        return {
            "model": model,
            "instructions": system,
            "input": [{"role": "user", "content": user}],
            "max_output_tokens": max_tokens,
            "store": False,
        }
    if protocol == "anthropic":
        return {
            "model": model,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": max_tokens,
        }
    return {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "max_tokens": max_tokens,
        "stream": False,
    }


def _call_model(base_url: str, key: str, protocol: str, body: dict, timeout: float) -> dict:
    endpoint = {"openai-chat": "chat/completions", "openai-responses": "responses", "anthropic": "messages"}[protocol]
    return _request_json(base_url, endpoint, key, protocol, body=body, timeout=timeout)


def _response_text(response: dict, protocol: str) -> str:
    if protocol == "openai-chat":
        content = response["choices"][0]["message"]["content"]
        if isinstance(content, str):
            return content
        return "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    if protocol == "openai-responses":
        if response.get("output_text"):
            return str(response["output_text"])
        texts: list[str] = []
        for item in response.get("output", []):
            for part in item.get("content", []):
                if part.get("type") in {"output_text", "text"}:
                    texts.append(str(part.get("text", "")))
        return "".join(texts)
    return "".join(str(item.get("text", "")) for item in response.get("content", []) if item.get("type") == "text")


def test_connection(base_url: str, key: str, model: str, protocol: str = DEFAULT_PROTOCOL) -> str:
    body = _message_body(protocol, model, "Reply with OK.", "Reply with OK.", 16)
    response = _call_model(base_url, key, protocol, body, 15)
    try:
        return _response_text(response, protocol).strip()[:100] or msg("model.success")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise DeepSeekError(msg("error.modelResponse")) from None


def _parse_suggestions(content: str) -> list[str]:
    cleaned_content = content.strip()
    if cleaned_content.startswith("```"):
        cleaned_content = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned_content, flags=re.I)
    parsed = json.loads(cleaned_content)
    replies = parsed["replies"]
    return [str(item).strip() for item in replies if str(item).strip()]


def generate_suggestions(
    snapshot: ChatSnapshot,
    relationship: str,
    analysis: Analysis,
    key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_API_BASE_URL,
    max_tokens: int | None = None,
    protocol: str = DEFAULT_PROTOCOL,
    *,
    preferences: dict[str, str] | None = None,
    interface_language: str = "zh-CN",
    cancel_event=None,
    intent: str = "general",
    on_preview=None,
) -> list[str]:
    if protocol not in SUPPORTED_PROTOCOLS:
        raise DeepSeekError(msg("error.protocol"))
    transcript = "\n".join(f"{'我' if message.side == 'me' else '对方'}：{message.text}" for message in snapshot.messages)
    judgment = {
        "true_intent": analysis.true_intent,
        "danger_level_0_to_9": analysis.danger_level,
        "need": analysis.need,
        "best_action": analysis.best_action,
        "should_reply_probability": analysis.should_reply_now,
        "tension_resolved_probability": analysis.tension_resolved,
    }
    resolved = resolve_preferences(preferences, interface_language)
    system = build_reply_prompt(resolved)
    system += " " + intent_prompt(intent)
    user = f"关系：{relationship}\nJev判断：{json.dumps(judgment, ensure_ascii=False)}\n对话：\n{transcript}"
    if snapshot.background:
        user += f"\n\nBackground (user-provided context, not chat messages):\n{snapshot.background}"
    token_limit = max_tokens if max_tokens is not None else (1200 if resolved["length"] == "detailed" else 400)
    body = _message_body(protocol, model or DEFAULT_MODEL, system, user, token_limit)
    if cancel_event is not None and cancel_event.is_set():
        from .jev_api import JevCancelledError
        raise JevCancelledError("Reply request cancelled")
    if on_preview:
        body["stream"] = True
        endpoint = {"openai-chat": "chat/completions", "openai-responses": "responses", "anthropic": "messages"}[protocol]
        response = _request_json(base_url, endpoint, key, protocol, body=body,
                                 on_preview=on_preview, cancel_event=cancel_event)
    else:
        response = _call_model(base_url, key, protocol, body, 35)
    try:
        replies = _parse_suggestions(response["_stream"] if on_preview and "_stream" in response
                                     else _response_text(response, protocol))
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise DeepSeekError(msg("error.repliesInvalid")) from exc
    if len(replies) != 3:
        raise DeepSeekError(msg("error.repliesCount"))
    return replies


REWRITE_INSTRUCTIONS = {
    "shorter": "Make this reply shorter while preserving its meaning.",
    "natural": "Make this reply more natural and conversational.",
    "gentle": "Make this reply more tactful and considerate.",
    "regenerate": "Draft a fresh alternative using a different angle. Do not repeat the supplied reply.",
}

# Single declaration of the ids; the bridge publishes this list so the UI never
# keeps a second copy that can drift from what the backend accepts.
REWRITE_ACTION_IDS = tuple(REWRITE_INSTRUCTIONS)


def rewrite_reply(snapshot, relationship, analysis, reply, action, key,
                  model=DEFAULT_MODEL, base_url=DEFAULT_API_BASE_URL,
                  max_tokens=None, protocol=DEFAULT_PROTOCOL, *,
                  preferences=None, intent="general", cancel_event=None):
    """Generate exactly one replacement using the frozen task context."""
    if action not in REWRITE_INSTRUCTIONS or protocol not in SUPPORTED_PROTOCOLS:
        raise ValueError(msg("review.invalidAction"))
    assert_safe_chat(reply)
    resolved = resolve_preferences(preferences)
    system = build_reply_prompt(resolved).replace(
        "Provide exactly three distinct suggestions.", "Rewrite exactly one reply.").replace(
        'Output only JSON: {"replies":["...","...","..."]}.',
        'Output only JSON: {"reply":"..."}.')
    system += " " + intent_prompt(intent) + " " + REWRITE_INSTRUCTIONS[action]
    if action != "regenerate":
        system += " Preserve the original meaning."
    system += " Add no unsupported facts or promises."
    user = json.dumps({"relationship": relationship, "judgment": vars(analysis),
                       "messages": [vars(message) for message in snapshot.messages],
                       "background": snapshot.background, "reply": reply}, ensure_ascii=False)
    tokens = max_tokens if max_tokens is not None else (1200 if resolved["length"] == "detailed" else 400)
    if cancel_event is not None and cancel_event.is_set():
        from .jev_api import JevCancelledError
        raise JevCancelledError("Reply request cancelled")
    response = _call_model(base_url, key, protocol,
                           _message_body(protocol, model, system, user, tokens), 35)
    try:
        content = _response_text(response, protocol).strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I)
        value = json.loads(content)["reply"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("empty reply")
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise DeepSeekError(msg("review.invalidReply")) from exc
    assert_safe_chat(value)
    return value.strip()
