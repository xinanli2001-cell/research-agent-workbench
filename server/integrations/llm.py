"""One-shot adapters for OpenAI-style, Anthropic and Gemini APIs.

The runner owns authorization, budgeting, idempotency and reconciliation.  This
module performs exactly one HTTP request and preserves provider-native messages
for subsequent rounds.  It intentionally never retries or switches protocol.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from typing import Any, Callable
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

PROTOCOLS = {"responses", "chat_completions", "anthropic", "gemini"}
REASONING_EFFORTS = {"default", "none", "low", "medium", "high", "max"}


class ModelRequestError(RuntimeError):
    def __init__(self, message: str, *, uncertain: bool, code: str, raw: Any = None):
        super().__init__(message)
        self.uncertain = bool(uncertain)
        self.code = code
        self.raw = raw


def _redact(value: Any, secret: str | None) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]")
    if isinstance(value, dict):
        return {key: _redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    return value


def _normalise_base(value: Any, protocol: str) -> str:
    defaults = {"responses": "https://api.openai.com/v1", "chat_completions": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com/v1", "gemini": "https://generativelanguage.googleapis.com/v1beta"}
    base = str(value or defaults[protocol]).strip()
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", base):
        base = "https://" + base
    parts = urlsplit(base)
    path = (parts.path or "").rstrip("/")
    if re.search(r"/models/[^/]+:generatecontent$", path, re.I):
        path = re.sub(r"/models/[^/]+:generatecontent$", "", path, flags=re.I)
    else:
        for suffix in ("/chat/completions", "/responses", "/messages", "/generatecontent"):
            if path.lower().endswith(suffix):
                path = path[: -len(suffix)].rstrip("/")
                break
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, "")).rstrip("/")


def _provider_id(settings: dict[str, Any]) -> str:
    provider = str(settings.get("provider_id") or "").strip().lower()
    if provider and provider not in {"auto", "custom"}:
        return provider
    base = str(settings.get("api_base") or "").lower()
    if not base:
        return "openai"
    try:
        from .providers import infer_provider_id  # type: ignore

        inferred = str(infer_provider_id(base) or "custom").strip().lower()
        if inferred != "custom":
            return inferred
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    return provider or "custom"


def _resolve_protocol(settings: dict[str, Any]) -> str:
    explicit = str(settings.get("api_protocol") or "auto").strip().lower()
    if explicit not in {"auto", *PROTOCOLS}:
        raise ModelRequestError("unknown api_protocol", uncertain=False, code="invalid_settings")
    if explicit != "auto":
        return explicit
    try:
        from .providers import resolve_protocol  # type: ignore
        resolved = str(resolve_protocol(settings)).strip().lower()
        if resolved in PROTOCOLS:
            return resolved
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    provider = _provider_id(settings)
    if provider in {"anthropic", "claude"}:
        return "anthropic"
    if provider in {"gemini", "google", "google_gemini"}:
        return "gemini"
    if provider in {"chat", "chat_completions", "openai_chat"}:
        return "chat_completions"
    return "responses"


def _timeout(settings: dict[str, Any]) -> float:
    value = settings.get("timeout_seconds", settings.get("timeout", 180))
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ModelRequestError("timeout_seconds is invalid", uncertain=False, code="invalid_settings") from exc
    if result <= 0:
        raise ModelRequestError("timeout_seconds must be positive", uncertain=False, code="invalid_settings")
    return result


def _nonnegative(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ModelRequestError(f"provider usage field {field} is invalid", uncertain=True, code="invalid_usage")
    return value


def _usage(input_tokens: Any = None, output_tokens: Any = None, **optional: Any) -> dict[str, Any]:
    result = {"input_tokens": _nonnegative(input_tokens, "input_tokens"), "output_tokens": _nonnegative(output_tokens, "output_tokens")}
    for key in ("cached_input_tokens", "cache_creation_input_tokens", "reasoning_tokens"):
        if optional.get(key) is not None:
            result[key] = _nonnegative(optional[key], key)
    return result


def _content_text(content: Any, include_refusal: bool = False) -> tuple[str, list[str]]:
    if isinstance(content, str):
        return content, []
    texts: list[str] = []
    refusals: list[str] = []
    if not isinstance(content, list):
        return "", []
    for part in content:
        if not isinstance(part, dict):
            continue
        typ = str(part.get("type") or "").lower()
        if part.get("thought") is True or typ in {"thinking", "redacted_thinking", "reasoning"}:
            continue
        value = part.get("text")
        if value is None and include_refusal:
            value = part.get("refusal")
        if value:
            (refusals if "refusal" in typ else texts).append(str(value))
    return "".join(texts), refusals


def _extract_output(output: Any) -> tuple[str, list[dict[str, Any]], list[str]]:
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    refusals: list[str] = []
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        typ = str(item.get("type") or "")
        if typ == "native_message":
            provider = item.get("provider")
            message = item.get("message") if isinstance(item.get("message"), dict) else {}
            if provider == "chat_completions":
                text, refusal = _content_text(message.get("content"), True)
                texts.append(text); refusals.extend(refusal)
                for call in message.get("tool_calls") or []:
                    if isinstance(call, dict):
                        fn = call.get("function") if isinstance(call.get("function"), dict) else call
                        calls.append({"name": fn.get("name", ""), "arguments": fn.get("arguments", ""), "call_id": call.get("id") or call.get("call_id")})
            elif provider == "anthropic":
                text, refusal = _content_text(message.get("content"), True)
                texts.append(text); refusals.extend(refusal)
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        calls.append({"name": block.get("name", ""), "arguments": json.dumps(block.get("input", {}), ensure_ascii=False, separators=(",", ":")), "call_id": block.get("id")})
            elif provider == "gemini":
                metadata = item.get("call_ids") if isinstance(item.get("call_ids"), list) else []
                metadata_ids = [entry.get("id") for entry in metadata if isinstance(entry, dict)]
                function_index = 0
                for part in message.get("parts") or []:
                    if not isinstance(part, dict) or part.get("thought") is True:
                        continue
                    if part.get("text"):
                        texts.append(str(part["text"]))
                    fn = part.get("functionCall")
                    if isinstance(fn, dict):
                        name = str(fn.get("name", ""))
                        call_id = fn.get("id") or part.get("id") or (metadata_ids[function_index] if function_index < len(metadata_ids) else f"{name}:{function_index}")
                        function_index += 1
                        calls.append({"name": name, "arguments": json.dumps(fn.get("args", {}), ensure_ascii=False, separators=(",", ":")), "call_id": call_id})
            continue
        if typ in {"function_call", "tool_call"} or (item.get("call_id") and item.get("name")):
            calls.append({"name": item.get("name", ""), "arguments": item.get("arguments", ""), "call_id": item.get("call_id") or item.get("id")})
        if typ in {"reasoning", "thinking"} or item.get("thought") is True:
            continue
        if typ == "refusal" and item.get("refusal"):
            refusals.append(str(item["refusal"]))
        if typ == "message":
            content = item.get("content")
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    part_type = part.get("type")
                    if part_type == "output_text" and part.get("text"):
                        texts.append(str(part["text"]))
                    elif part_type == "refusal" and part.get("refusal"):
                        refusals.append(str(part["refusal"]))
    return "".join(texts), calls, refusals


def _normalise_response(raw: dict[str, Any], *, usage: dict[str, Any], output: list[dict[str, Any]] | None = None, status: str | None = None, provider_model: str | None = None, api_protocol: str | None = None) -> dict[str, Any]:
    actual = raw.get("output", []) if output is None else output
    text, calls, refusals = _extract_output(actual)
    final_status = status or str(raw.get("status") or "failed")
    if refusals:
        final_status = "refused"
        if not text:
            text = "".join(refusals)
    result = {"id": raw.get("id"), "status": final_status, "text": text, "output": actual, "tool_calls": calls, "usage": usage, "raw": raw}
    if provider_model:
        result["provider_model"] = provider_model
    if api_protocol:
        result["api_protocol"] = api_protocol
    return result


def _reported_model(raw: dict[str, Any], requested: str) -> str:
    value = raw.get("model") or raw.get("modelVersion") or requested
    return str(value)


def _reasoning_effort(settings: dict[str, Any]) -> str:
    effort = str(settings.get("reasoning_effort") or "default").lower()
    if effort not in REASONING_EFFORTS:
        raise ModelRequestError("reasoning_effort is invalid", uncertain=False, code="invalid_settings")
    return effort


def _known_reasoning(settings: dict[str, Any], protocol: str) -> bool:
    model = str(settings.get("model") or "").lower()
    provider = _provider_id(settings)
    if protocol == "responses":
        return provider in {"openai", "deepseek", "xai", "doubao", "volcengine"} or model.startswith(("deepseek", "o1", "o3", "o4", "gpt-5"))
    if protocol == "chat_completions":
        return (provider == "openai" and model.startswith(("o1", "o3", "o4", "gpt-5"))) or provider in {"minimax", "minimax_intl"}
    if protocol == "anthropic":
        return provider in {"anthropic", "claude"} or "claude" in model
    if protocol == "gemini":
        return provider in {"gemini", "google", "google_gemini"} or "gemini-2" in model or "gemini-3" in model
    return False


def _claude_effort_mode(model: str, effort: str) -> str | None:
    """Return adaptive/manual for models documented to accept effort.

    The adapter does not infer support from a provider brand alone.  Unknown
    Claude model IDs therefore fail locally when a non-default effort is
    requested instead of silently dropping the setting.
    """

    model = model.lower()
    adaptive = bool(
        re.search(r"claude-(?:opus|sonnet)-4-(?:6|7|8)", model)
        or re.search(r"claude-(?:opus|sonnet|fable|mythos)-5(?:[.-]|$)", model)
    )
    if adaptive:
        return "adaptive" if effort != "none" else "disabled"
    # Opus 4.5 is the documented legacy model that supports effort together
    # with a fixed thinking budget.  Other 4.5/earlier model families do not
    # have a determined mapping for this generic effort contract.
    if re.search(r"claude-opus-4-5", model):
        if effort == "max":
            return None
        return "manual" if effort != "none" else "disabled"
    return None


def _tools_responses(tools: list | None) -> list | None:
    return copy.deepcopy(tools) if tools is not None else None


def _tools_chat(tools: list | None) -> list | None:
    if tools is None:
        return None
    result = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            result.append(copy.deepcopy(tool))
        elif tool.get("type") == "function":
            result.append({"type": "function", "function": {k: copy.deepcopy(tool[k]) for k in ("name", "description", "parameters", "strict") if k in tool}})
    return result


def _tools_anthropic(tools: list | None) -> list | None:
    if tools is None:
        return None
    result = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        if tool.get("type") not in {None, "function"} and not isinstance(tool.get("function"), dict):
            continue
        if fn.get("name"):
            result.append({"name": fn["name"], "description": fn.get("description", ""), "input_schema": copy.deepcopy(fn.get("parameters") or {"type": "object", "properties": {}})})
    return result


def _tools_gemini(tools: list | None) -> list | None:
    if tools is None:
        return None
    functions = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        if fn.get("name"):
            # Gemini's current API accepts full JSON Schema through
            # parametersJsonSchema.  This retains fields such as
            # additionalProperties that are outside its older OpenAPI subset.
            functions.append({"name": fn["name"], "description": fn.get("description", ""), "parametersJsonSchema": copy.deepcopy(fn.get("parameters") or {"type": "object", "properties": {}})})
    return [{"functionDeclarations": functions}] if functions else []


def _unwrap_native(item: Any, provider: str) -> Any:
    if isinstance(item, dict) and item.get("type") == "native_message" and item.get("provider") == provider:
        return copy.deepcopy(item.get("message"))
    return None


def _as_messages(items: str | list, instructions: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": instructions}] if instructions else []
    source = [{"role": "user", "content": items}] if isinstance(items, str) else (items if isinstance(items, list) else [items])
    pending: list[dict[str, Any]] = []
    for item in source:
        if not isinstance(item, dict):
            messages.append({"role": "user", "content": str(item)}); continue
        native = _unwrap_native(item, "chat_completions")
        if native is not None:
            messages.append(native); continue
        typ = item.get("type")
        if typ == "function_call":
            pending.append({"id": item.get("call_id") or item.get("id"), "type": "function", "function": {"name": item.get("name", ""), "arguments": item.get("arguments", "")}}); continue
        if typ == "function_call_output":
            messages.append({"role": "tool", "tool_call_id": item.get("call_id"), "content": item.get("output", "")}); continue
        role = item.get("role")
        if role in {"user", "assistant", "system", "developer", "tool"}:
            converted = copy.deepcopy(item)
            if pending:
                converted.setdefault("tool_calls", []).extend(pending); pending = []
            messages.append(converted); continue
        if typ == "message":
            messages.append({"role": item.get("role", "user"), "content": copy.deepcopy(item.get("content", ""))})
    if pending:
        messages.append({"role": "assistant", "content": None, "tool_calls": pending})
    return messages


def _json_object(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return {"value": value}
    return {"value": value}


def _request(settings: dict[str, Any], url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    api_key = str(settings.get("api_key") or "")
    try:
        response = httpx.post(url, json=body, headers=headers, timeout=_timeout(settings))
    except httpx.TimeoutException as exc:
        raise ModelRequestError(_redact(str(exc) or "model request timed out", api_key), uncertain=True, code="timeout") from exc
    except httpx.TransportError as exc:
        raise ModelRequestError(_redact(str(exc) or "model transport failed", api_key), uncertain=True, code="transport_error") from exc
    except Exception as exc:
        raise ModelRequestError(_redact(str(exc) or "model request failed", api_key), uncertain=True, code="request_error") from exc
    try:
        raw = response.json()
    except Exception as exc:
        raise ModelRequestError("provider returned invalid JSON", uncertain=True, code="invalid_json") from exc
    raw = _redact(raw, api_key)
    if response.status_code >= 400:
        error = raw.get("error", {}) if isinstance(raw, dict) else {}
        message = error.get("message") if isinstance(error, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        uncertain = response.status_code >= 500 or response.status_code in {408, 409, 425, 429}
        raise ModelRequestError(str(message or f"provider HTTP {response.status_code}"), uncertain=uncertain, code=str(code or f"http_{response.status_code}"), raw=raw)
    if not isinstance(raw, dict):
        raise ModelRequestError("provider response is not an object", uncertain=True, code="invalid_response", raw=raw)
    return raw


def _responses_request(settings: dict[str, Any], input_items: str | list, instructions: str, tools: list | None, request_id: str | None) -> dict[str, Any]:
    api_key, model = str(settings["api_key"]), str(settings["model"])
    body: dict[str, Any] = {"model": model, "input": copy.deepcopy(input_items), "store": False}
    if instructions: body["instructions"] = instructions
    if tools is not None: body["tools"] = _tools_responses(tools)
    if settings.get("max_output_tokens") is not None: body["max_output_tokens"] = int(settings["max_output_tokens"])
    effort = _reasoning_effort(settings)
    if effort != "default":
        if not _known_reasoning(settings, "responses"):
            raise ModelRequestError("reasoning_effort is unsupported for this model/protocol", uncertain=False, code="unsupported_reasoning_effort")
        body["reasoning"] = {"effort": effort}
    if _provider_id(settings) == "openai": body["include"] = ["reasoning.encrypted_content"]
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if _provider_id(settings) == "azure":
        headers = {"api-key": api_key, "Content-Type": "application/json"}
    if request_id: headers["X-Client-Request-Id"] = request_id
    raw = _request(settings, _normalise_base(settings.get("api_base"), "responses") + "/responses", body, headers)
    output = raw.get("output")
    if not isinstance(output, list): raise ModelRequestError("provider response has invalid output structure", uncertain=True, code="invalid_response", raw=raw)
    status = str(raw.get("status") or "failed")
    if status == "incomplete" or raw.get("incomplete_details"): status = "truncated"
    elif status not in {"completed", "refused", "truncated", "failed"}: status = "failed"
    usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    details_in = usage_raw.get("input_tokens_details") if isinstance(usage_raw.get("input_tokens_details"), dict) else {}
    details_out = usage_raw.get("output_tokens_details") if isinstance(usage_raw.get("output_tokens_details"), dict) else {}
    usage = _usage(usage_raw.get("input_tokens"), usage_raw.get("output_tokens"), cached_input_tokens=details_in.get("cached_tokens"), reasoning_tokens=details_out.get("reasoning_tokens"))
    return _normalise_response(raw, usage=usage, status=status, provider_model=_reported_model(raw, model), api_protocol="responses")


def _chat_request(settings: dict[str, Any], input_items: str | list, instructions: str, tools: list | None, request_id: str | None) -> dict[str, Any]:
    api_key, model = str(settings["api_key"]), str(settings["model"])
    body: dict[str, Any] = {"model": model, "messages": _as_messages(input_items, instructions)}
    converted = _tools_chat(tools)
    if converted is not None: body["tools"] = converted
    if settings.get("max_output_tokens") is not None:
        parameter = str(settings.get("max_tokens_parameter") or "auto")
        if parameter not in {"auto", "max_tokens", "max_completion_tokens"}: raise ModelRequestError("max_tokens_parameter is invalid", uncertain=False, code="invalid_settings")
        if parameter == "auto": parameter = "max_completion_tokens" if model.lower().startswith(("o1", "o3", "o4", "gpt-5")) else "max_tokens"
        body[parameter] = int(settings["max_output_tokens"])
    effort = _reasoning_effort(settings)
    if effort != "default":
        if not _known_reasoning(settings, "chat_completions"):
            raise ModelRequestError("reasoning_effort is unsupported for this model/protocol", uncertain=False, code="unsupported_reasoning_effort")
        body["reasoning_effort"] = effort
    # MiniMax needs this switch to keep the chain of thought in its dedicated
    # field, otherwise it can be concatenated to normal message content.
    if _provider_id(settings) in {"minimax", "minimax_intl"}: body["reasoning_split"] = True
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if _provider_id(settings) == "azure": headers = {"api-key": api_key, "Content-Type": "application/json"}
    if request_id: headers["X-Client-Request-Id"] = request_id
    raw = _request(settings, _normalise_base(settings.get("api_base"), "chat_completions") + "/chat/completions", body, headers)
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict): raise ModelRequestError("provider response has invalid choices structure", uncertain=True, code="invalid_response", raw=raw)
    choice, message = choices[0], choices[0].get("message")
    if not isinstance(message, dict): raise ModelRequestError("provider response has invalid message structure", uncertain=True, code="invalid_response", raw=raw)
    output = [{"type": "native_message", "provider": "chat_completions", "message": copy.deepcopy(message)}]
    finish_value = choice.get("finish_reason")
    finish = str(finish_value).lower() if finish_value is not None else ""
    status = "failed" if finish_value is None else "truncated" if finish in {"length", "max_tokens"} else "refused" if finish in {"content_filter", "refusal"} or message.get("refusal") else "completed" if finish in {"stop", "tool_calls", "function_call"} else "failed"
    usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    details = usage_raw.get("completion_tokens_details") if isinstance(usage_raw.get("completion_tokens_details"), dict) else {}
    prompt_details = usage_raw.get("prompt_tokens_details") if isinstance(usage_raw.get("prompt_tokens_details"), dict) else {}
    usage = _usage(usage_raw.get("prompt_tokens", usage_raw.get("input_tokens")), usage_raw.get("completion_tokens", usage_raw.get("output_tokens")), cached_input_tokens=prompt_details.get("cached_tokens"), reasoning_tokens=details.get("reasoning_tokens"))
    return _normalise_response(raw, usage=usage, output=output, status=status, provider_model=_reported_model(raw, model), api_protocol="chat_completions")


def _anthropic_request(settings: dict[str, Any], input_items: str | list, instructions: str, tools: list | None, request_id: str | None) -> dict[str, Any]:
    api_key, model = str(settings["api_key"]), str(settings["model"])
    source = [{"role": "user", "content": input_items}] if isinstance(input_items, str) else (input_items if isinstance(input_items, list) else [input_items])
    messages: list[dict[str, Any]] = []
    systems = [instructions] if instructions else []
    for item in source:
        if not isinstance(item, dict): messages.append({"role": "user", "content": str(item)}); continue
        native = _unwrap_native(item, "anthropic")
        if native is not None: messages.append(native); continue
        typ = item.get("type")
        if typ == "function_call_output":
            block = {"type": "tool_result", "tool_use_id": item.get("call_id"), "content": str(item.get("output", ""))}
            if messages and messages[-1].get("role") == "user" and isinstance(messages[-1].get("content"), list):
                messages[-1]["content"].append(block)
            else:
                messages.append({"role": "user", "content": [block]})
            continue
        if typ == "function_call": messages.append({"role": "assistant", "content": [{"type": "tool_use", "id": item.get("call_id") or item.get("id"), "name": item.get("name", ""), "input": _json_object(item.get("arguments", "{}"))}]}); continue
        role = item.get("role")
        if role in {"system", "developer"}:
            text, _ = _content_text(item.get("content"));
            if text: systems.append(text)
        elif role in {"user", "assistant"}: messages.append(copy.deepcopy(item))
        elif typ == "message": messages.append({"role": item.get("role", "user"), "content": copy.deepcopy(item.get("content", ""))})
    max_tokens = settings.get("max_output_tokens", 4096)
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1: raise ModelRequestError("max_output_tokens is invalid", uncertain=False, code="invalid_settings")
    body: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if systems: body["system"] = "\n\n".join(systems)
    converted = _tools_anthropic(tools)
    if converted is not None: body["tools"] = converted
    effort = _reasoning_effort(settings)
    if effort != "default":
        mode = _claude_effort_mode(model, effort) if _known_reasoning(settings, "anthropic") else None
        if mode is None:
            raise ModelRequestError("reasoning_effort is unsupported for this Claude model", uncertain=False, code="unsupported_reasoning_effort")
        if mode == "disabled":
            body["thinking"] = {"type": "disabled"}
        elif mode == "adaptive":
            body["thinking"] = {"type": "adaptive"}
            body["output_config"] = {"effort": effort}
        else:
            if max_tokens <= 1024:
                raise ModelRequestError("Claude manual thinking requires max_output_tokens > 1024", uncertain=False, code="unsupported_reasoning_effort")
            budget = max(1024, int(max_tokens * {"low": .25, "medium": .5, "high": .75, "max": .9}[effort]))
            if budget >= max_tokens:
                raise ModelRequestError("Claude manual thinking budget must leave room for final output", uncertain=False, code="unsupported_reasoning_effort")
            body["thinking"] = {"type": "enabled", "budget_tokens": budget}
            body["output_config"] = {"effort": effort}
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
    if request_id: headers["X-Client-Request-Id"] = request_id
    raw = _request(settings, _normalise_base(settings.get("api_base"), "anthropic") + "/messages", body, headers)
    content = raw.get("content")
    if not isinstance(content, list): raise ModelRequestError("provider response has invalid content structure", uncertain=True, code="invalid_response", raw=raw)
    output = [{"type": "native_message", "provider": "anthropic", "message": {"role": raw.get("role", "assistant"), "content": copy.deepcopy(content)}}]
    stop_value = raw.get("stop_reason")
    stop = str(stop_value) if stop_value is not None else ""
    status = "failed" if stop_value is None else "truncated" if stop == "max_tokens" else "refused" if stop == "refusal" else "completed" if stop in {"end_turn", "tool_use", "stop_sequence"} else "failed"
    usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    cache_read, cache_create = usage_raw.get("cache_read_input_tokens"), usage_raw.get("cache_creation_input_tokens")
    base_input = usage_raw.get("input_tokens")
    base_input = _nonnegative(base_input, "input_tokens")
    cache_read = _nonnegative(cache_read, "cache_read_input_tokens")
    cache_create = _nonnegative(cache_create, "cache_creation_input_tokens")
    total_input = None if base_input is None else base_input + (cache_read or 0) + (cache_create or 0)
    usage = _usage(total_input, usage_raw.get("output_tokens"), cached_input_tokens=cache_read, cache_creation_input_tokens=cache_create)
    return _normalise_response(raw, usage=usage, output=output, status=status, provider_model=_reported_model(raw, model), api_protocol="anthropic")


def _gemini_request(settings: dict[str, Any], input_items: str | list, instructions: str, tools: list | None, request_id: str | None) -> dict[str, Any]:
    api_key, model = str(settings["api_key"]), str(settings["model"])
    source = [{"role": "user", "content": input_items}] if isinstance(input_items, str) else (input_items if isinstance(input_items, list) else [input_items])
    contents: list[dict[str, Any]] = []
    function_names: dict[str, str] = {}
    synthetic_index = 0
    for prior in source:
        if not isinstance(prior, dict):
            continue
        native = _unwrap_native(prior, "gemini")
        if not isinstance(native, dict):
            continue
        metadata = prior.get("call_ids") if isinstance(prior.get("call_ids"), list) else []
        metadata_ids = [entry.get("id") for entry in metadata if isinstance(entry, dict)]
        metadata_index = 0
        for part in native.get("parts") or []:
            if not isinstance(part, dict) or not isinstance(part.get("functionCall"), dict):
                continue
            fn = part["functionCall"]
            call_id = fn.get("id") or part.get("id") or (metadata_ids[metadata_index] if metadata_index < len(metadata_ids) else f"{fn.get('name', '')}:{synthetic_index}")
            if call_id and fn.get("name"):
                function_names[str(call_id)] = str(fn["name"])
            synthetic_index += 1
            metadata_index += 1
    for item in source:
        if not isinstance(item, dict): contents.append({"role": "user", "parts": [{"text": str(item)}]}); continue
        native = _unwrap_native(item, "gemini")
        if native is not None: contents.append(native); continue
        typ = item.get("type")
        if typ == "function_call_output":
            call_id = str(item.get("call_id") or "")
            fr = {"name": item.get("name") or function_names.get(call_id) or call_id, "response": _json_object(item.get("output", ""))}
            # Synthetic IDs only pair local history; Gemini expects an id in a
            # functionResponse only when its native functionCall had one.
            if item.get("call_id") and not str(item["call_id"]).startswith("gemini:"):
                fr["id"] = item["call_id"]
            part = {"functionResponse": fr}
            if contents and contents[-1].get("role") == "user" and isinstance(contents[-1].get("parts"), list):
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
            continue
        if typ == "function_call":
            fn = {"name": item.get("name", ""), "args": _json_object(item.get("arguments", "{}"))}
            if item.get("call_id"): fn["id"] = item["call_id"]
            contents.append({"role": "model", "parts": [{"functionCall": fn}]}); continue
        role = item.get("role")
        if role in {"user", "model", "assistant"}:
            content = copy.deepcopy(item); content["role"] = "model" if role in {"model", "assistant"} else "user"
            if "parts" not in content:
                text = content.pop("content", ""); content["parts"] = [{"text": text}] if isinstance(text, str) else copy.deepcopy(text)
            content.pop("type", None); contents.append(content); continue
        if typ == "message": contents.append({"role": "model" if item.get("role") == "assistant" else "user", "parts": [{"text": item.get("content", "")}]})
    body: dict[str, Any] = {"contents": contents}
    if instructions: body["systemInstruction"] = {"parts": [{"text": instructions}]}
    converted = _tools_gemini(tools)
    if converted is not None: body["tools"] = converted
    generation: dict[str, Any] = {}
    if settings.get("max_output_tokens") is not None: generation["maxOutputTokens"] = int(settings["max_output_tokens"])
    effort = _reasoning_effort(settings)
    if effort != "default":
        if not _known_reasoning(settings, "gemini"):
            raise ModelRequestError("reasoning_effort is unsupported for this model/protocol", uncertain=False, code="unsupported_reasoning_effort")
        if re.search(r"gemini-3", model.lower()):
            if effort == "none":
                raise ModelRequestError("reasoning_effort=none is unsupported by Gemini 3 thinkingLevel", uncertain=False, code="unsupported_reasoning_effort")
            generation["thinkingConfig"] = {"thinkingLevel": {"low": "LOW", "medium": "MEDIUM", "high": "HIGH", "max": "HIGH"}[effort]}
        else:
            generation["thinkingConfig"] = {"thinkingBudget": 0 if effort == "none" else max(0, int(int(settings.get("max_output_tokens") or 4096) * {"low": .25, "medium": .5, "high": .75, "max": .9}[effort]))}
    if generation: body["generationConfig"] = generation
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    if request_id: headers["X-Client-Request-Id"] = request_id
    model_id = str(model).strip()
    if model_id.startswith("/models/"):
        model_id = model_id[len("/models/"):]
    elif model_id.startswith("models/"):
        model_id = model_id[len("models/"):]
    raw = _request(settings, _normalise_base(settings.get("api_base"), "gemini") + f"/models/{quote(model_id, safe='-_.~')}:generateContent", body, headers)
    candidates = raw.get("candidates")
    prompt_feedback = raw.get("promptFeedback") if isinstance(raw.get("promptFeedback"), dict) else {}
    if prompt_feedback.get("blockReason") and (not isinstance(candidates, list) or not candidates):
        usage_raw = raw.get("usageMetadata") if isinstance(raw.get("usageMetadata"), dict) else {}
        usage = _usage(_nonnegative(usage_raw.get("promptTokenCount"), "promptTokenCount"), None, cached_input_tokens=_nonnegative(usage_raw.get("cachedContentTokenCount"), "cachedContentTokenCount"))
        return _normalise_response(raw, usage=usage, output=[], status="refused", provider_model=_reported_model(raw, model), api_protocol="gemini")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict): raise ModelRequestError("provider response has invalid candidates structure", uncertain=True, code="invalid_response", raw=raw)
    candidate, content = candidates[0], candidates[0].get("content")
    finish_value = candidate.get("finishReason")
    finish = str(finish_value).upper() if finish_value is not None else ""
    if finish in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"} and not isinstance(content, dict):
        return _normalise_response(raw, usage=_usage(), output=[], status="refused", provider_model=_reported_model(raw, model), api_protocol="gemini")
    if not isinstance(content, dict) or not isinstance(content.get("parts"), list): raise ModelRequestError("provider response has invalid content structure", uncertain=True, code="invalid_response", raw=raw)
    native_message = {"role": content.get("role", "model"), "parts": copy.deepcopy(content["parts"])}
    call_ids = []
    synthetic_index = 0
    response_key = str(raw.get("responseId") or raw.get("id") or uuid.uuid4().hex)
    for part in content["parts"]:
        if not isinstance(part, dict) or not isinstance(part.get("functionCall"), dict):
            continue
        fn = part["functionCall"]
        call_id = fn.get("id") or part.get("id") or f"gemini:{response_key}:{synthetic_index}"
        call_ids.append({"id": call_id, "name": fn.get("name", "")})
        synthetic_index += 1
    native_output = {"type": "native_message", "provider": "gemini", "message": native_message}
    if call_ids:
        native_output["call_ids"] = call_ids
    output = [native_output]
    status = "failed" if finish_value is None else "truncated" if finish in {"MAX_TOKENS", "RECITATION"} else "refused" if finish in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"} else "completed" if finish in {"STOP", "TOOL_CALLS"} else "failed"
    usage_raw = raw.get("usageMetadata") if isinstance(raw.get("usageMetadata"), dict) else {}
    prompt = _nonnegative(usage_raw.get("promptTokenCount"), "promptTokenCount")
    candidates_tokens = _nonnegative(usage_raw.get("candidatesTokenCount"), "candidatesTokenCount")
    thoughts = _nonnegative(usage_raw.get("thoughtsTokenCount"), "thoughtsTokenCount")
    cached = _nonnegative(usage_raw.get("cachedContentTokenCount"), "cachedContentTokenCount")
    output_tokens = None if candidates_tokens is None and thoughts is None else (candidates_tokens or 0) + (thoughts or 0)
    usage = _usage(prompt, output_tokens, cached_input_tokens=cached, reasoning_tokens=thoughts)
    return _normalise_response(raw, usage=usage, output=output, status=status, provider_model=_reported_model(raw, model), api_protocol="gemini")


def responses_request(settings: dict[str, Any], input_items: str | list, *, instructions: str = "", tools: list | None = None, request_id: str | None = None) -> dict[str, Any]:
    if not isinstance(settings, dict): raise ModelRequestError("settings must be an object", uncertain=False, code="invalid_settings")
    if not settings.get("api_key"): raise ModelRequestError("API key is not configured", uncertain=False, code="missing_api_key")
    if not settings.get("model"): raise ModelRequestError("model is not configured", uncertain=False, code="missing_model")
    protocol = _resolve_protocol(settings)
    handlers: dict[str, Callable[..., dict[str, Any]]] = {"responses": _responses_request, "chat_completions": _chat_request, "anthropic": _anthropic_request, "gemini": _gemini_request}
    return handlers[protocol](settings, input_items, instructions, tools, request_id)
