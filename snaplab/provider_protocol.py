"""Small Chat Completions capability table shared by Bot and the Codex translator."""
from __future__ import annotations

import _socket
import copy
import functools
import http.client
import json
import os
import socket
import threading
import time
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RequestCancelled(Exception):
    """open_request(cancel=...) gave up because the caller was stopped."""


class _Line:
    """The sockets of one request, so a stop can cut them from another thread.

    Measured on Windows (2026-12-02): a read blocked in recv() is not woken by shutdown(), and closing the response
    waits for the reader's buffer lock, so Stop only worked once the model sent its next piece (20 s with a model that
    was quiet for 20 s; forever with one that stays quiet). Closing the socket handle ends that read at once; on other
    systems shutdown() does."""

    def __init__(self):
        self.lock = threading.Lock()
        self.socks: list = []
        self.cut = False

    def add(self, sock):
        with self.lock:
            self.socks.append(sock)
            cut = self.cut
        if cut:
            _cut(sock)
        return sock

    def cut_all(self) -> None:
        with self.lock:
            self.cut = True
            socks = list(self.socks)
        for sock in socks:
            _cut(sock)


def _cut(sock) -> None:
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass
    if os.name == "nt":
        try:
            _socket.socket.close(sock)       # the handle itself, also while a reader holds the socket's file
        except OSError:
            pass


def _connector(line: _Line):
    """socket.create_connection, but each socket joins the line before it connects (a stop ends the connect too)."""
    def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *_, **__):
        host, port = address
        error = None
        for family, kind, proto, _name, addr in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
            if line.cut:
                break
            sock = line.add(socket.socket(family, kind, proto))
            try:
                if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(addr)
                return sock
            except OSError as e:
                error = e
                sock.close()
        raise error if error is not None else OSError("the connection was stopped or the address was not found")
    return connect


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, line: _Line, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connector(line)


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, line: _Line, **kwargs):
        super().__init__(*args, **kwargs)
        self._line = line
        self._create_connection = _connector(line)

    def connect(self):
        # As HTTPSConnection.connect, with the TLS socket on the line before its handshake.
        http.client.HTTPConnection.connect(self)
        server_hostname = self._tunnel_host or self.host
        self.sock = self._line.add(self._context.wrap_socket(self.sock, server_hostname=server_hostname,
                                                             do_handshake_on_connect=False))
        self.sock.do_handshake()


class _HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, line: _Line):
        super().__init__()
        self.line = line

    def http_open(self, req):
        return self.do_open(functools.partial(_HTTPConnection, line=self.line), req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, line: _Line):
        super().__init__()
        self.line = line

    def https_open(self, req):
        return self.do_open(functools.partial(_HTTPSConnection, line=self.line), req, context=self._context)


def open_request(req, *, timeout=None, cancel=None):
    """Open a request without following redirects (neither credentials nor conversation bodies may follow one).

    timeout None waits without a time limit. With cancel (a function), the wait ends as soon as cancel() is true,
    also while the caller still reads the answer, also while the model is silent: the request's socket is cut
    (_Line), so the waiting thread and the connection end at once. Before the answer starts RequestCancelled is
    raised; a read that was cut raises the usual OSError, ValueError or http.client.HTTPException."""
    if cancel is None:
        return urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout)
    if cancel():
        raise RequestCancelled()
    line = _Line()
    opener = urllib.request.build_opener(NoRedirect(), _HTTPHandler(line), _HTTPSHandler(line))
    box, done, lock = {}, threading.Event(), threading.Lock()

    def run():
        try:
            box["resp"] = opener.open(req, timeout=timeout)
        except BaseException as e:  # noqa: BLE001 - handed to the caller
            box["error"] = e
        with lock:
            done.set()
            late = box.get("abandoned") and box.get("resp")
        if late:
            _close(late)
    threading.Thread(target=run, daemon=True, name="open-request").start()
    while not done.wait(0.2):
        if cancel():
            with lock:
                box["abandoned"] = not done.is_set()
            if box["abandoned"]:
                line.cut_all()               # the thread waiting for the headers ends now, with its connection
                raise RequestCancelled()
            break
    if "error" in box:
        raise box["error"]
    resp = box["resp"]
    resp.snaplab_line = line

    def watch():                         # cut the answer when the caller is stopped while it reads
        while not getattr(resp, "closed", True):
            if cancel():
                abort(resp)
                return
            time.sleep(0.2)
    threading.Thread(target=watch, daemon=True, name="open-request-watch").start()
    return resp


def abort(resp) -> None:
    """End an answer from open_request at once, also while another thread is blocked reading it. The reader then
    gets an error at once and closes the answer itself (closing it from here races with that read)."""
    line = getattr(resp, "snaplab_line", None)
    if line is not None:
        line.cut_all()
    else:
        _close(resp)


def _close(resp):
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


def capabilities(spec):
    qwen = spec.get("effort_style") == "chat_template_kwargs"
    return {"tools": True, "vision": True, "stream_usage": True,
            "reasoning_history": qwen, "token_parameter": "max_tokens",
            "max_output_tokens": 32768, "protocol": "chat",
            **(spec.get("capabilities") or {})}


def estimate_input(body):
    from .context import estimate_tokens
    measured = copy.deepcopy(body.get("messages", []))
    image_count = 0
    for message in measured:
        if isinstance(message.get("content"), list):
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    part["image_url"] = "[image]"
                    image_count += 1
    return estimate_tokens(json.dumps({"messages": measured, "tools": body.get("tools")}, ensure_ascii=False)) + image_count * 2048


def prepare(body, spec):
    """Reject unsupported input before sending; never retry or change providers."""
    from .llm import ApiError
    caps = capabilities(spec)
    if caps["protocol"] != "chat":
        raise ApiError(400, "This model requires an unsupported API protocol.", "protocol")
    out = copy.deepcopy(body)
    if out.get("tools") and not caps["tools"]:
        raise ApiError(400, "This model cannot use tools.", "tools")
    images = any(isinstance(m.get("content"), list) and any(
        p.get("type") == "image_url" for p in m["content"] if isinstance(p, dict))
        for m in out.get("messages", []))
    if images and not caps["vision"]:
        raise ApiError(400, "This model cannot read images.", "vision")
    if not caps["reasoning_history"]:
        for m in out.get("messages", []):
            m.pop("reasoning_content", None)
    if spec.get("effort_style", "none") != "chat_template_kwargs":
        out.pop("chat_template_kwargs", None)
    if not caps["stream_usage"] or not out.get("stream"):
        out.pop("stream_options", None)
    limit = int(spec.get("context_limit") or 131072)
    # Reserve output and a margin. Do not silently discard instructions or tool results.
    requested = out.pop("max_tokens", out.pop("max_completion_tokens", None))
    maximum = max(1, min(int(requested) if requested is not None else int(caps["max_output_tokens"]),
                         int(caps["max_output_tokens"]), limit // 4))
    from .context import estimate_tokens
    estimated = estimate_input(out)
    if estimated + maximum + min(1024, limit // 10) > limit:
        raise ApiError(400, "The request exceeds this model's context limit.", "context")
    parameter = caps["token_parameter"]
    if parameter not in ("max_tokens", "max_completion_tokens", "none"):
        raise ApiError(400, "Invalid output limit setting.")
    # Codex historically leaves the output limit to the provider. Preserve that
    # behavior when no limit was requested instead of imposing a 4096-token cap.
    if parameter != "none" and requested is not None:
        out[parameter] = maximum
    return out


def tool_fragments(delta):
    """Accept missing indexes and object arguments as well as normal streamed strings."""
    for pos, call in enumerate(delta.get("tool_calls") or []):
        fn = call.get("function") or {}
        args = fn.get("arguments") or ""
        if isinstance(args, dict):
            args = json.dumps(args, ensure_ascii=False)
        yield {**call, "index": int(call.get("index", pos) or 0),
               "function": {**fn, "arguments": args}}
