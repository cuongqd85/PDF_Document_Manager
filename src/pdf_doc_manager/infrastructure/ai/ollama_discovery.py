"""Non-blocking deadline-bounded Ollama local Vision discovery & /api/show verifier (v1.4.0 D1-D7)."""

from __future__ import annotations

import errno
import json
import selectors
import socket
import time
from typing import Any

OLLAMA_DEFAULT_HOST = "127.0.0.1"
OLLAMA_DEFAULT_PORT = 11434

_WOULD_BLOCK_ERRS = frozenset(
    {
        0,
        errno.EINPROGRESS,
        errno.EWOULDBLOCK,
        getattr(errno, "WSAEWOULDBLOCK", 10035),
        10035,
    }
)

_VISION_FAMILIES = frozenset({"clip", "mllama", "vision", "qwen2vl", "qwen25vl", "minicpmv"})
_CANDIDATE_VISION_NAME_HINTS = (
    "vl",
    "vision",
    "llava",
    "minicpm-v",
    "moondream",
    "gemma3",
    "gemma4",
    "llama3.2-vision",
    "llama4",
    "pixtral",
    "mistral-small3",
)


def _decode_chunked_body(raw_body: bytes) -> bytes | None:
    out = bytearray()
    rest = raw_body
    while rest:
        size_line, sep, tail = rest.partition(b"\r\n")
        if not sep:
            return None
        try:
            size_hex = size_line.split(b";", 1)[0].strip() or b"0"
            chunk_size = int(size_hex, 16)
        except ValueError:
            return None
        if chunk_size == 0:
            return bytes(out)
        if len(tail) < chunk_size + 2:
            return None
        out += tail[:chunk_size]
        rest = tail[chunk_size + 2 :]
    return bytes(out)


def _parse_http_json(raw: bytes) -> dict[str, Any] | None:
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep or not head.startswith(b"HTTP/1."):
        return None
    status_line = head.split(b"\r\n", 1)[0]
    parts = status_line.split(None, 2)
    if len(parts) < 2 or parts[1] != b"200":
        return None
    if b"transfer-encoding: chunked" in head.lower():
        decoded = _decode_chunked_body(body)
        if decoded is None:
            return None
        body = decoded
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _socket_http_json(
    host: str,
    port: int,
    raw_request: bytes,
    *,
    deadline_s: float,
    max_bytes: int = 65536,
) -> dict[str, Any] | None:
    """Execute one non-blocking IPv4 HTTP/1.1 request obeying an absolute monotonic deadline."""
    end = time.monotonic() + max(0.05, float(deadline_s))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sel = selectors.DefaultSelector()
    try:
        sock.setblocking(False)
        err = sock.connect_ex((host, int(port)))
        if err not in _WOULD_BLOCK_ERRS:
            return None
        sel.register(sock, selectors.EVENT_WRITE)
        remaining = end - time.monotonic()
        if remaining <= 0.0 or not sel.select(remaining):
            return None
        if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) != 0:
            return None

        sent = 0
        while sent < len(raw_request):
            remaining = end - time.monotonic()
            if remaining <= 0.0:
                return None
            try:
                sent += sock.send(raw_request[sent:])
            except BlockingIOError:
                if not sel.select(remaining):
                    return None
            except OSError:
                return None

        sel.modify(sock, selectors.EVENT_READ)
        buf = bytearray()
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0.0 or not sel.select(remaining):
                return None
            try:
                chunk = sock.recv(8192)
            except BlockingIOError:
                continue
            except OSError:
                return None
            if not chunk:
                break
            buf += chunk
            if len(buf) > max_bytes:
                return None
        return _parse_http_json(bytes(buf))
    except OSError:
        return None
    finally:
        try:
            sel.close()
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass


def probe_ollama_tags(
    host: str = OLLAMA_DEFAULT_HOST,
    port: int = OLLAMA_DEFAULT_PORT,
    *,
    deadline_s: float = 0.25,
    max_bytes: int = 65536,
) -> list[dict[str, Any]] | None:
    """Return installed Ollama model dicts from `/api/tags`, or None within <= deadline_s (D1-D4)."""
    req = (
        f"GET /api/tags HTTP/1.1\r\n"
        f"Host: {host}:{int(port)}\r\n"
        f"Accept: application/json\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    data = _socket_http_json(
        host,
        port,
        req,
        deadline_s=deadline_s,
        max_bytes=max_bytes,
    )
    if not isinstance(data, dict):
        return None
    models = data.get("models")
    if not isinstance(models, list):
        return None
    return [
        m
        for m in models
        if isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("name", "").strip()
    ][:200]


def is_ollama_show_vision_capable(show_json: dict[str, Any] | None) -> bool:
    """Verify Ollama model supports Vision across both modern and legacy `/api/show` schemas (D6).

    - Modern Ollama (>=0.6/2025–2026): authoritative `capabilities` list must contain `"vision"`.
      If `capabilities` is present without `"vision"`, immediately returns False (prevents gemma3:1b false positive!).
    - Also inspects `model_info` keys containing `.vision.`, legacy non-empty `projector_info`, and `details.families`.
    """
    if not isinstance(show_json, dict):
        return False

    caps = show_json.get("capabilities")
    if isinstance(caps, list):
        norm_caps = {str(c).strip().lower() for c in caps}
        return "vision" in norm_caps

    model_info = show_json.get("model_info")
    if isinstance(model_info, dict):
        for key in model_info:
            if ".vision." in str(key).lower():
                return True

    proj = show_json.get("projector_info")
    if isinstance(proj, dict) and len(proj) > 0:
        return True

    details = show_json.get("details")
    if isinstance(details, dict):
        families = details.get("families") or []
        if isinstance(families, list):
            low_fams = {str(f).strip().lower() for f in families}
            if low_fams & _VISION_FAMILIES:
                return True

    return False


def verify_ollama_model_vision(
    model_name: str,
    *,
    host: str = OLLAMA_DEFAULT_HOST,
    port: int = OLLAMA_DEFAULT_PORT,
    deadline_s: float = 2.0,
) -> bool:
    """Query `POST /api/show` cleanly within deadline_s to confirm `model_name` supports Vision."""
    cleaned = (model_name or "").strip()
    if not cleaned:
        return False
    body = json.dumps({"model": cleaned}, ensure_ascii=True).encode("utf-8")
    req = (
        f"POST /api/show HTTP/1.1\r\n"
        f"Host: {host}:{int(port)}\r\n"
        f"Content-Type: application/json\r\n"
        f"Accept: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    show_json = _socket_http_json(
        host,
        port,
        req,
        deadline_s=deadline_s,
        max_bytes=262144,
    )
    return is_ollama_show_vision_capable(show_json)


def discover_local_ollama_vision_model(
    *,
    host: str = OLLAMA_DEFAULT_HOST,
    port: int = OLLAMA_DEFAULT_PORT,
    tags_deadline_s: float = 0.25,
    show_deadline_s: float = 2.0,
) -> str | None:
    """Non-blocking background probe returning the best verified local Vision model, or None."""
    models = probe_ollama_tags(host, port, deadline_s=tags_deadline_s)
    if not models:
        return None
    names = [str(m["name"]).strip() for m in models]
    prioritized = sorted(
        names,
        key=lambda n: (
            0 if any(h in n.lower() for h in _CANDIDATE_VISION_NAME_HINTS) else 1,
            0 if "7b" in n.lower() or "8b" in n.lower() or "12b" in n.lower() else 1,
            n.lower(),
        ),
    )
    for name in prioritized[:10]:
        if verify_ollama_model_vision(
            name,
            host=host,
            port=port,
            deadline_s=show_deadline_s,
        ):
            return name
    return None
