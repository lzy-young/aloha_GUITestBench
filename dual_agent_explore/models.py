"""Protocol adapters: no Android or legacy agent imports.

Register an adapter implementing build(profile, request, key) and parse(payload).
HTTP transport is injectable, so protocol contracts do not need model credentials.
"""
import base64
import json
import os
import re
import queue
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from .streaming import (Stream, read_sse, chat_payload, responses_payload,
                        anthropic_payload, gemini_payload)
from .utils import request_endpoint


class ModelError(RuntimeError):
    pass


class ModelFormatError(ModelError):
    """A model reply cannot be used as the requested structured result."""


FORMAT_RETRIES = 3


class BudgetExhausted(ModelError):
    pass


class RuntimeExhausted(BudgetExhausted):
    """Normal runtime limit reached, distinct from request/model failures."""


@dataclass
class Request:
    system: str
    text: str
    images: list[str] = field(default_factory=list)
    purpose: str = "general"
    format_attempt: int = 0
    metadata: dict = field(default_factory=dict)


@dataclass
class Response:
    text: str
    model: str | None = None
    usage: dict | None = None
    finish_reason: str | None = None
    request_id: str | None = None


class Budget:
    def __init__(self, limits):
        self.limits = limits
        self.started = time.monotonic()
        self.deadline = self.started + limits.runtime_seconds
        self.actions = self.requests = 0
        self.finishing = False
        self.final_requests = 0
        self.stop_reason = None

    def check(self, action=False):
        if action and self.stop_reason == "runtime_exhausted":
            raise RuntimeExhausted("runtime limit reached")
        if time.monotonic() >= self.deadline:
            if not self.finishing:
                self.begin_finish("runtime_exhausted")
                raise RuntimeExhausted("runtime limit reached")
            raise BudgetExhausted("time budget exhausted")
        if not self.finishing and self.requests >= self.limits.max_requests:
            raise BudgetExhausted("model request budget exhausted")
        if action and (self.finishing or self.actions >= self.limits.max_actions):
            if self.stop_reason == "runtime_exhausted":
                raise RuntimeExhausted("runtime limit reached")
            raise BudgetExhausted("action budget exhausted")

    def request(self):
        self.check()
        if self.finishing:
            # Two finalization calls, each with up to three format retries.
            if self.final_requests >= 2 * (FORMAT_RETRIES + 1):
                raise BudgetExhausted("finalization request allowance exhausted")
            self.final_requests += 1
        self.requests += 1

    def begin_finish(self, reason=None):
        if not self.finishing:
            now = time.monotonic()
            if reason == "runtime_exhausted" or now >= self.deadline:
                self.stop_reason = "runtime_exhausted"
                # Waiting for an in-flight response consumes this same grace
                # period. Finalization must not start another full allowance.
                self.deadline += self.limits.finish_seconds
            else:
                self.deadline = now + self.limits.finish_seconds
            self.finishing = True


def image_data(path):
    path = Path(path)
    data = path.read_bytes()
    if data.startswith(b"\x89PNG"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8"):
        mime = "image/jpeg"
    else:
        raise ModelError("Only validated PNG/JPEG screenshots are supported")
    return mime, base64.b64encode(data).decode("ascii")


class ChatAdapter:
    def parse_stream(self, stream):
        return self.parse(chat_payload(stream))

    def build(self, p, r, key):
        content = [{"type": "text", "text": r.text}]
        for path in r.images:
            mime, encoded = image_data(path)
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
        output_field = p.options.get("output_token_field", "max_tokens")
        if output_field not in ("max_tokens", "max_completion_tokens"):
            raise ModelError("Unsupported chat output token field")
        body = {"model": p.model, "messages": [{"role": "system", "content": r.system},
                {"role": "user", "content": content}], output_field: p.max_output_tokens}
        if p.thinking is not None:
            # These are explicit profile mappings, not model-name heuristics.
            field = p.options.get("thinking_field", "thinking")
            body[field] = ({"type": "enabled" if p.thinking else "disabled"}
                           if field == "thinking" else p.thinking)
        if p.reasoning_effort:
            body["reasoning_effort"] = p.reasoning_effort
        if p.json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update({k: v for k, v in p.options.items() if k not in ("thinking_field", "output_token_field")})
        return request_endpoint(p, "openai_chat", "chat/completions"), {"Authorization": f"Bearer {key}"}, body

    def parse(self, data):
        choice = data["choices"][0]
        return Response(choice["message"].get("content") or "", data.get("model"), data.get("usage"),
                        choice.get("finish_reason"), data.get("id"))


class ResponsesAdapter:
    def parse_stream(self, stream):
        return self.parse(responses_payload(stream))

    def build(self, p, r, key):
        if p.thinking is not None:
            raise ModelError("Responses: configure reasoning_effort instead of thinking")
        content = [{"type": "input_text", "text": r.text}]
        for path in r.images:
            mime, encoded = image_data(path)
            content.append({"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"})
        body = {"model": p.model, "instructions": r.system,
                "input": [{"role": "user", "content": content}], "max_output_tokens": p.max_output_tokens}
        if p.reasoning_effort:
            body["reasoning"] = {"effort": p.reasoning_effort}
        if p.json_mode:
            body["text"] = {"format": {"type": "json_object"}}
        body.update(p.options)
        return request_endpoint(p, "openai_responses", "responses"), {"Authorization": f"Bearer {key}"}, body

    def parse(self, data):
        value = "".join(c.get("text", "") for item in data.get("output", [])
                        if item.get("type") == "message" for c in item.get("content", [])
                        if c.get("type") == "output_text")
        return Response(value, data.get("model"), data.get("usage"), data.get("status"), data.get("id"))


class AnthropicAdapter:
    def parse_stream(self, stream):
        return self.parse(anthropic_payload(stream))

    def build(self, p, r, key):
        if p.json_mode:
            raise ModelError("Anthropic json_mode is not mapped; use a supported output_config in options, or prompt JSON")
        if p.reasoning_effort or p.thinking is not None:
            raise ModelError("Anthropic: supply supported thinking/output_config in options")
        content = [{"type": "text", "text": r.text}]
        for path in r.images:
            mime, encoded = image_data(path)
            content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}})
        body = {"model": p.model, "system": r.system, "messages": [{"role": "user", "content": content}],
                "max_tokens": p.max_output_tokens}
        body.update(p.options)
        return request_endpoint(p, "anthropic", "messages"), {"x-api-key": key, "anthropic-version": "2023-06-01"}, body

    def parse(self, data):
        return Response("".join(c.get("text", "") for c in data.get("content", []) if c["type"] == "text"),
                        data.get("model"), data.get("usage"), data.get("stop_reason"), data.get("id"))


class GeminiAdapter:
    def parse_stream(self, stream):
        return self.parse(gemini_payload(stream))

    def build(self, p, r, key):
        if p.reasoning_effort or p.thinking is not None:
            raise ModelError("Gemini: supply supported thinkingConfig in generationConfig options")
        parts = [{"text": r.text}]
        for path in r.images:
            mime, encoded = image_data(path)
            parts.append({"inlineData": {"mimeType": mime, "data": encoded}})
        generation = {"maxOutputTokens": p.max_output_tokens}
        if p.json_mode:
            generation["responseMimeType"] = "application/json"
        body = {"systemInstruction": {"parts": [{"text": r.system}]},
                "contents": [{"role": "user", "parts": parts}], "generationConfig": generation}
        body.update(p.options)
        streaming = body.pop("stream", False)
        endpoint = "streamGenerateContent?alt=sse" if streaming else "generateContent"
        return request_endpoint(p, "gemini", f"models/{p.model}:{endpoint}"), {"x-goog-api-key": key}, body

    def parse(self, data):
        candidate = data.get("candidates", [{}])[0]
        return Response("".join(c.get("text", "") for c in candidate.get("content", {}).get("parts", [])
                                if not c.get("thought")), data.get("modelVersion"), data.get("usageMetadata"),
                        candidate.get("finishReason"), data.get("responseId"))


ADAPTERS = {"openai_chat": ChatAdapter, "openai_responses": ResponsesAdapter,
            "anthropic": AnthropicAdapter, "gemini": GeminiAdapter}


def register_adapter(name, factory):
    if name in ADAPTERS:
        raise ValueError(f"Adapter already registered: {name}")
    ADAPTERS[name] = factory


def http_transport(url, headers, body, timeout):
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(request, timeout=timeout) as result:
        if "text/event-stream" in result.headers.get("Content-Type", ""):
            return read_sse(result)
        return json.load(result)


def bounded_transport(transport, url, headers, body, timeout):
    """Bound total HTTP time, including slow body reads and DNS resolution.

    The daemon performs HTTP only. A timed-out reply can never execute an Android action.
    Socket timeout still closes stalled I/O; no executor context waits on a stale worker.
    """
    completed = queue.Queue(maxsize=1)
    def run():
        try:
            completed.put((True, transport(url, headers, body, timeout)))
        except urllib.error.HTTPError as exc:
            # Read error evidence inside the same bounded worker: even a slow
            # error body must not extend the request deadline.
            try:
                exc.response_body = exc.read(8192).decode("utf-8", errors="replace")
            except Exception:
                exc.response_body = ""
            finally:
                exc.close()
            completed.put((False, exc))
        except Exception as exc:
            completed.put((False, exc))
    threading.Thread(target=run, daemon=True).start()
    try:
        ok, value = completed.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError("Cumulative HTTP deadline exceeded") from None
    if not ok:
        raise value
    return value


class ModelClient:
    @classmethod
    def for_role(cls, config, role, budget, records=None):
        client = cls(config.profiles[config.roles[role]], budget, records=records, api_keys=config.api_keys)
        client.role = role
        return client

    def __init__(self, profile, budget, transport=None, records=None, api_keys=None):
        self.profile, self.budget = profile, budget
        self.api_keys = api_keys or {}
        if profile.adapter not in ADAPTERS:
            raise ModelError(f"Unregistered protocol: {profile.adapter}")
        self.adapter = ADAPTERS[profile.adapter]()
        self.transport = transport or http_transport
        self.records = records if records is not None else []

    def call(self, request):
        p = self.profile
        if request.images and not p.vision:
            raise ModelError("Profile cannot accept images; refusing silent image loss")
        key = os.environ.get(p.api_key_env) or self.api_keys.get(p.api_key_env)
        if not key:
            raise ModelError(f"Missing API credential: {p.api_key_env}; set api_keys.json or environment variable")
        url, headers, body = self.adapter.build(p, request, key)
        reserved = {"authorization", "x-api-key", "x-goog-api-key"}
        if p.auth_type != "auto":
            headers = {k: v for k, v in headers.items() if k.lower() not in reserved}
            name = "Authorization" if p.auth_type == "bearer" else p.auth_type
            headers[name] = f"Bearer {key}" if p.auth_type == "bearer" else key
        headers.update({k: v for k, v in p.headers.items() if k.lower() not in reserved})
        was_finishing = self.budget.finishing
        runtime_deadline = self.budget.deadline
        # Admit requests only before the runtime limit, but allow the last
        # admitted request to return within its timeout and the shutdown grace.
        for attempt in range(p.retries + 1):
            if not was_finishing and time.monotonic() >= runtime_deadline:
                self.budget.begin_finish("runtime_exhausted")
                raise RuntimeExhausted("runtime limit reached")
            # Every attempt gets the full request timeout, bounded by run shutdown.
            now = time.monotonic()
            deadline = min(now + p.timeout, runtime_deadline +
                           (0 if was_finishing else self.budget.limits.finish_seconds))
            remaining = deadline - now
            if remaining <= 0:
                if time.monotonic() >= self.budget.deadline:
                    raise BudgetExhausted("time budget exhausted")
                raise ModelError("Cumulative request timeout")
            self.budget.request()
            started = time.monotonic()
            record = {"requested_model": p.model, "adapter": p.adapter, "attempt": attempt,
                      "status": "error", "actual_model": None, "usage": None,
                      "role": getattr(self, "role", None)}
            record["purpose"] = request.purpose
            record["format_attempt"] = request.format_attempt
            record["input"] = {"system": request.system, "text": request.text,
                               "images": list(request.images), "metadata": request.metadata}
            record["input_text_chars"] = len(request.text)
            record["system_chars"] = len(request.system)
            record["image_count"] = len(request.images)
            record["decision_id"] = request.metadata.get("decision_id")
            record["evidence_supplement"] = request.metadata.get("evidence_supplement", False)
            try:
                payload = bounded_transport(self.transport, url, headers, body, remaining)
                if isinstance(payload, Stream):
                    if not hasattr(self.adapter, "parse_stream"):
                        raise ModelError("This adapter does not support streaming")
                    result = self.adapter.parse_stream(payload)
                    record["first_event_seconds"] = payload.first_event_seconds
                else:
                    result = self.adapter.parse(payload)
                record["output"] = result.text
                record.update(actual_model=result.model, usage=result.usage,
                              request_id=result.request_id, finish_reason=result.finish_reason)
                if result.finish_reason in ("length", "max_tokens", "incomplete", "MAX_TOKENS"):
                    raise ModelFormatError("Truncated model output")
                if result.finish_reason in ("failed", "refusal", "content_filter", "SAFETY"):
                    raise ModelError("Truncated or failed model output")
                if not result.text:
                    raise ModelFormatError("Empty model output")
                if not isinstance(result.text, str):
                    raise ModelFormatError("Model output must be text")
                record["status"] = "ok"
                return result
            except urllib.error.HTTPError as exc:
                record["error"] = f"HTTP {exc.code}"
                record["http_status"] = exc.code
                # Error pages can echo credentials. Redact known request
                # credentials before retaining any provider diagnostics.
                secrets = [key] + [str(value) for name, value in headers.items()
                                  if name.lower() in reserved]
                def redact(value):
                    for secret in sorted(set(secrets), key=len, reverse=True):
                        if secret:
                            value = value.replace(secret, "[REDACTED]")
                    return value
                detail = redact(getattr(exc, "response_body", ""))[:4096].strip()
                if detail:
                    record["error_detail"] = detail
                    try:
                        parsed = json.loads(detail)
                        message = parsed.get("error", parsed) if isinstance(parsed, dict) else detail
                        if isinstance(message, dict):
                            message = message.get("message") or message.get("code") or detail
                    except ValueError:
                        message = detail
                    record["error"] += ": " + str(message)[:500]
                for name in ("x-request-id", "request-id", "x-amzn-requestid", "cf-ray"):
                    if exc.headers and exc.headers.get(name):
                        record["http_request_id"] = redact(str(exc.headers[name]))
                        break
                exc.close()
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == p.retries:
                    raise ModelError(record["error"]) from None
            except (OSError, TimeoutError) as exc:
                record["error"] = type(exc).__name__
                if not was_finishing and time.monotonic() >= runtime_deadline:
                    self.budget.begin_finish("runtime_exhausted")
                    record.update(status="incomplete", error_kind="shutdown_timeout",
                                  error="No response within the bounded shutdown wait")
                    raise RuntimeExhausted("runtime limit reached; last request did not return in time") from None
                if time.monotonic() >= self.budget.deadline:
                    record.update(status="incomplete", error="time budget exhausted", error_kind="budget_exhausted")
                    raise BudgetExhausted(record["error"]) from None
                if attempt == p.retries:
                    raise ModelError(record["error"]) from None
            except ModelError as exc:
                record["error"] = str(exc)
                raise
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                record["error"] = f"Invalid response: {type(exc).__name__}"
                raise ModelFormatError(record["error"]) from None
            finally:
                if not was_finishing and time.monotonic() >= runtime_deadline:
                    self.budget.begin_finish("runtime_exhausted")
                    record["returned_after_runtime_limit"] = True
                record["seconds"] = time.monotonic() - started
                self.records.append(record)
            time.sleep(max(0, min(0.5 * (attempt + 1), deadline - time.monotonic())))
        raise ModelError("Request failed")


def call_json(client, request, validate=None, on_attempt=None):
    """Retry output errors only; transport/auth errors retain their own policy.

    on_attempt receives every raw response, including rejected replies. Generation
    syntax errors first get one format-only repair request; regeneration uses the
    same evidence. Neither path executes a device action.
    """
    budget = getattr(client, "budget", None)
    was_finishing = bool(budget and budget.finishing)
    syntax_repair_attempted = False
    for attempt in range(FORMAT_RETRIES + 1):
        response, value, error = None, None, None
        current = replace(request, format_attempt=attempt)
        if attempt:
            current = replace(current, system=request.system +
                "\nYour previous response had an invalid output format. Return exactly ONE final JSON object "
                "matching the required schema. No analysis, Markdown, drafts, or alternative answers. "
                "Use the original evidence; do not invent missing facts. Validation error: " + previous_error)
        records = getattr(client, "records", [])
        start = len(records)
        try:
            response = client.call(current)
            value = json_object(response)
            if validate:
                try:
                    value = validate(value)
                except ModelError as exc:
                    raise ModelFormatError(str(exc)) from exc
            return value
        except ModelFormatError as exc:
            error = exc
            previous_error = str(exc)
            if len(records) > start:
                records[-1].update(status="error", error=str(exc), error_kind="output_format")
            if (attempt == 0 and not syntax_repair_attempted and response and
                    request.purpose == "decision" and request.metadata.get("allow_new_targets") and
                    str(exc).startswith("Expected a complete JSON object")):
                syntax_repair_attempted = True
                repair = Request(
                    "Repair only the JSON syntax of the supplied model output. Return exactly one JSON "
                    "object. Do not add, remove, rename or rewrite any goal, condition, check or identity.",
                    json.dumps({"invalid_output": response.text, "validation_error": str(exc)}, ensure_ascii=False),
                    purpose="format_repair", metadata=dict(request.metadata))
                try:
                    repaired_response = client.call(repair)
                    repaired = json_object(repaired_response)
                    if validate:
                        try:
                            repaired = validate(repaired)
                        except ModelError as validation_error:
                            raise ModelFormatError(str(validation_error)) from validation_error
                    if on_attempt:
                        on_attempt(repair, repaired_response, repaired, None)
                    return repaired
                except ModelFormatError as repair_error:
                    if on_attempt:
                        on_attempt(repair, locals().get("repaired_response"), None, repair_error)
                    previous_error = str(repair_error)
            if not was_finishing and budget and budget.stop_reason == "runtime_exhausted":
                raise RuntimeExhausted("runtime limit reached; last output retained with format error") from None
            if attempt == FORMAT_RETRIES:
                raise
        except Exception as exc:
            error = exc
            raise
        finally:
            if on_attempt:
                on_attempt(current, response, value, error)


def _json_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError("Non-finite JSON number")


def _json_end(text, start):
    """Skip a whole candidate even if invalid; never salvage a nested object."""
    depth, quoted, escaped = 0, False, False
    for pos in range(start, len(text)):
        char = text[pos]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return pos + 1
    return len(text)


def json_object(response):
    """Extract a complete object without repairing or guessing JSON values.

    Accept prose, Markdown fences, and a clearly labelled final revision.
    Conflicting unlabelled answers, malformed finals, and nested fragments must
    be regenerated, not silently turned into executable actions/verdicts.
    """
    if not isinstance(response.text, str):
        raise ModelFormatError("Expected a complete JSON object")
    content = response.text.strip().lstrip("\ufeff").strip()
    # Some compatible services put their reasoning in content instead of a
    # separate field. Only discard explicitly closed leading reasoning blocks.
    while content.startswith(("<think>", "<analysis>")):
        match = re.match(r"<(think|analysis)>.*?</\1>\s*", content, re.DOTALL)
        if not match:
            raise ModelFormatError("Unclosed reasoning block")
        content = content[match.end():]
    decoder = json.JSONDecoder(object_pairs_hook=_json_pairs, parse_constant=_invalid_constant)
    try:
        value = decoder.decode(content)
    except ValueError:
        pass
    else:
        if not isinstance(value, dict):
            raise ModelFormatError("Expected an object")
        return value

    candidates = []

    def add(start, end, payload):
        try:
            value = decoder.decode(payload.strip())
        except ValueError:
            value = None
        candidates.append((start, end, value))

    def scan(start, end):
        pos = start
        while pos < end:
            if content[pos] in "[{":
                stop = _json_end(content[:end], pos)
                add(pos, stop, content[pos:stop])
                pos = stop
            else:
                pos += 1

    fence = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)\r?\n", re.MULTILINE)
    pos = 0
    while opening := fence.search(content, pos):
        scan(pos, opening.start())
        closing = re.compile(r"^[ \t]*" + re.escape(opening[1]) + r"[ \t]*\r?$", re.MULTILINE).search(content, opening.end())
        if not closing:
            candidates.append((opening.start(), len(content), None))
            pos = len(content)
            break
        if opening[2].strip().lower() in ("", "json", "application/json"):
            add(opening.start(), closing.end(), content[opening.end():closing.start()])
        else:
            candidates.append((opening.start(), closing.end(), None))
        pos = closing.end()
    scan(pos, len(content))
    if not candidates or not isinstance(candidates[-1][2], dict):
        raise ModelFormatError("Expected a complete JSON object")
    last = candidates[-1]
    if len(candidates) == 1:
        return last[2]
    # An explicit final-answer label may override earlier drafts. A broken
    # trailing candidate is rejected above, so an old draft cannot be reused.
    prefix = content[candidates[-2][1]:last[0]]
    final_label = r"(?:final\s+(?:json(?:\s+(?:answer|construction|output))?|answer|response|result)|最终(?:答案|结果|输出|JSON))"
    if re.search(r"(?:^|\n)[ \t*#]*" + final_label + r"[ \t*:.：。]*$", prefix.strip(), re.IGNORECASE):
        return last[2]
    if all(isinstance(value, dict) and value == last[2] for _, _, value in candidates):
        return last[2]
    raise ModelFormatError("Ambiguous JSON output: multiple candidates without an explicit final answer")
