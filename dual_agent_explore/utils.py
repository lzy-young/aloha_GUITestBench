"""Small shared helpers; no agent, model or Android initialization."""
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def append_log(path, title, record):
    """Append one readable UTF-8 event; closing flushes it for live inspection."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"\n{'=' * 72}\n{title} | {datetime.now().astimezone().isoformat()}\n")
        stream.write(json.dumps(record, ensure_ascii=False, indent=2))
        stream.write("\n")


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_prompt(name, default):
    root = os.environ.get("DUAL_AGENT_PROMPT_DIR")
    if not root:
        return default
    path = Path(root) / f"{name}.txt"
    if not path.is_file():
        raise FileNotFoundError(f"Missing configured prompt: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Empty prompt: {path}")
    return text


def request_endpoint(profile, protocol, method):
    if profile.endpoint_url:
        return profile.endpoint_url.strip()
    parts = urlsplit(profile.base_url.strip())
    path = parts.path.rstrip("/")
    if profile.normalize_base_url:
        suffix = {"openai_chat": "/chat/completions", "openai_responses": "/responses",
                  "anthropic": "/messages"}.get(protocol)
        if suffix and path.lower().endswith(suffix):
            path = path[:-len(suffix)].rstrip("/")
        if not re.search(r"/v\d+(?:beta\d*)?$", path, re.IGNORECASE):
            path += "/v1beta" if protocol == "gemini" else "/v1"
    route, separator, query = method.partition("?")
    return urlunsplit((parts.scheme, parts.netloc, path + "/" + route.lstrip("/"),
                      "&".join(q for q in (parts.query, query if separator else "") if q), parts.fragment))
