"""Readable request views and short logs, separate from exact wire-input audit."""
import json
import uuid
from pathlib import Path
from .utils import append_log, atomic_json


def request_view(path, request):
    if not path:
        return None
    path = Path(path)
    rid = request.metadata["request_id"]
    target = path.parent / "requests" / f"{path.stem}-{request.purpose}-{rid}-f{request.format_attempt}.json"
    atomic_json(target, {"display": "Formatted view; exact serialized input remains in the audit log",
        "purpose": request.purpose, "format_attempt": request.format_attempt, "system": request.system,
        "context": json.loads(request.text), "images": request.images, "metadata": request.metadata})
    return str(target)


def new_request_id():
    return uuid.uuid4().hex[:12]


def audit_attempt(path, request, response, value, error):
    if not path:
        return
    path = Path(path)
    view = request_view(path, request)
    usage = response.usage if response else None
    failure = str(error) if error else None
    append_log(path.with_name(path.stem + ".inputs.log"), "模型实际输入与结果", {
        "purpose": request.purpose, "format_attempt": request.format_attempt,
        "system": request.system, "text": request.text, "images": request.images,
        "system_chars": len(request.system), "text_chars": len(request.text), "image_count": len(request.images),
        "metadata": request.metadata, "request_view": view, "usage": usage,
        "result": value, "raw_output": response.text if response else None, "error": failure})
    context = json.loads(request.text)
    target = context.get("current_target") or context.get("target") or {}
    append_log(path, "模型调用摘要", {"request_id": request.metadata["request_id"],
        "decision_id": context.get("decision_id"), "purpose": request.purpose,
        "format_attempt": request.format_attempt, "task": target.get("goal"),
        "verification_points": target.get("verification_points", []),
        "step_ids": [s["id"] for s in context.get("trajectory", [])],
        "request_view": view, "images": request.images, "usage": usage,
        "result": value, "error": failure})
