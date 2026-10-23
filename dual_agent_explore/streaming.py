"""SSE accumulation. Only complete final answers reach the action validator."""
import json
import time
from dataclasses import dataclass


@dataclass
class Stream:
    events: list
    done: bool = False
    first_event_seconds: float | None = None


def read_sse(lines):
    started, first = time.monotonic(), None
    events, data, done = [], [], False
    def append():
        nonlocal done, first
        if not data:
            return
        value = "\n".join(data)
        data.clear()
        if value == "[DONE]":
            done = True
        else:
            event = json.loads(value)
            if not isinstance(event, dict):
                raise ValueError("Invalid SSE event")
            if event.get("error") or event.get("type") == "error":
                raise ValueError("Model stream returned an error")
            events.append(event)
            if first is None:
                first = time.monotonic() - started
    for line in lines:
        line = line.decode("utf-8") if isinstance(line, bytes) else line
        line = line.rstrip("\r\n")
        if not line:
            append()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    append()
    return Stream(events, done, first)


def chat_payload(stream):
    if not stream.done:
        raise ValueError("Chat stream ended without DONE")
    result, text, finish = {}, [], None
    for event in stream.events:
        for key in ("id", "model", "usage"):
            if event.get(key) is not None:
                result[key] = event[key]
        for choice in event.get("choices", []):
            if choice.get("index", 0) != 0:
                continue
            content = choice.get("delta", {}).get("content")
            if content:
                text.append(content)  # reasoning_content is never interpreted as an action
            finish = choice.get("finish_reason") or finish
    if not finish:
        raise ValueError("Chat stream lacks final finish_reason")
    result["choices"] = [{"message": {"content": "".join(text)}, "finish_reason": finish}]
    return result


def responses_payload(stream):
    for event in reversed(stream.events):
        if event.get("type") in ("response.completed", "response.incomplete", "response.failed"):
            return event["response"]
    raise ValueError("Responses stream lacks a terminal response")


def anthropic_payload(stream):
    result, blocks, stopped = {}, {}, False
    for event in stream.events:
        kind = event.get("type")
        if kind == "message_start":
            result = dict(event["message"])
        elif kind == "content_block_start":
            block = event["content_block"]
            if block.get("type") == "text":
                blocks[event["index"]] = block.get("text", "")
        elif kind == "content_block_delta" and event["delta"].get("type") == "text_delta":
            index = event["index"]
            blocks[index] = blocks.get(index, "") + event["delta"]["text"]
        elif kind == "message_delta":
            result.update(event.get("delta", {}))
            result["usage"] = {**result.get("usage", {}), **event.get("usage", {})}
        elif kind == "message_stop":
            stopped = True
    if not stopped or not result.get("stop_reason"):
        raise ValueError("Anthropic stream lacks terminal message")
    result["content"] = [{"type": "text", "text": blocks[i]} for i in sorted(blocks)]
    return result


def gemini_payload(stream):
    result, text, finish = {}, [], None
    for event in stream.events:
        for key in ("modelVersion", "usageMetadata", "responseId"):
            if event.get(key) is not None:
                result[key] = event[key]
        for candidate in event.get("candidates", []):
            if candidate.get("index", 0) != 0:
                continue
            text.extend(p.get("text", "") for p in candidate.get("content", {}).get("parts", [])
                        if not p.get("thought"))
            finish = candidate.get("finishReason") or finish
    if not finish:
        raise ValueError("Gemini stream lacks finishReason")
    result["candidates"] = [{"content": {"parts": [{"text": "".join(text)}]}, "finishReason": finish}]
    return result
