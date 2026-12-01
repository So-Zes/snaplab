"""A fake Telegram Bot API server for the Telegram channel's tests (no real Telegram, no internet).

It speaks the methods SnapLab uses (getMe, getUpdates with long polling and offsets, sendMessage, editMessageText,
sendChatAction, sendPhoto, sendDocument, getFile and file downloads, answerCallbackQuery, deleteWebhook) and records
every call. Tests push updates as Telegram would and can make requests fail: a dropped connection, a 5xx, a 429 with
retry_after, or HTML that "cannot be parsed".
"""
from __future__ import annotations

import email
import email.policy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

TOKEN = "123456789:AAFakeTokenForSnapLabTests_abcdefghijkl"
BOT = {"id": 900001, "is_bot": True, "first_name": "Snap Test", "username": "snaplab_test_bot"}


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class FakeTelegram:
    def __init__(self, token: str = TOKEN):
        self.token = token
        self.cv = threading.Condition()
        self.updates: list[dict] = []
        self.next_update = 1
        self.next_message = 5000
        self.calls: list[tuple[str, dict]] = []
        self.sent: list[dict] = []           # sendMessage, sendPhoto, sendDocument (with "method")
        self.edits: list[dict] = []
        self.actions: list[dict] = []
        self.answers: list[dict] = []
        self.files: dict[str, tuple[str, bytes]] = {}
        self.fail: dict[str, list] = {}      # method -> ["drop" | (status, description) | ("retry", seconds)]
        self.reject_html = False
        self.webhook = False
        self.closing = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, status, obj):
                raw = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = urlsplit(self.path).path
                prefix = f"/file/bot{fake.token}/"
                if not path.startswith(prefix):
                    return self.reply(404, {"ok": False, "error_code": 404, "description": "Not Found"})
                want = unquote(path[len(prefix):])
                hit = next((data for fp, data in fake.files.values() if fp == want), None)
                if hit is None:
                    return self.reply(404, {"ok": False, "error_code": 404, "description": "Not Found"})
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(hit)))
                self.end_headers()
                self.wfile.write(hit)

            def do_POST(self):
                path = urlsplit(self.path).path
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                parts = path.strip("/").split("/")
                if len(parts) != 2 or parts[0] != "bot" + fake.token:
                    return self.reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
                method = parts[1]
                params, files = fake.parse(self.headers.get("Content-Type") or "", body)
                with fake.cv:
                    fake.calls.append((method, params))
                    plan = fake.fail.get(method) or []
                    trouble = plan.pop(0) if plan else None
                if trouble == "drop":
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                if isinstance(trouble, tuple) and trouble[0] == "retry":
                    return self.reply(429, {"ok": False, "error_code": 429, "description": "Too Many Requests",
                                            "parameters": {"retry_after": trouble[1]}})
                if isinstance(trouble, tuple):
                    return self.reply(trouble[0], {"ok": False, "error_code": trouble[0], "description": trouble[1]})
                status, result = fake.answer(method, params, files)
                if status != 200:
                    return self.reply(status, {"ok": False, "error_code": status, "description": result})
                self.reply(200, {"ok": True, "result": result})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        with self.cv:
            self.closing = True
            self.cv.notify_all()
        self.server.shutdown()
        self.server.server_close()

    # ------------------------------------------------------------ requests

    @staticmethod
    def parse(ctype: str, body: bytes) -> tuple[dict, dict]:
        if ctype.startswith("application/json"):
            return (json.loads(body.decode("utf-8")) if body else {}), {}
        if ctype.startswith("multipart/form-data"):
            msg = email.message_from_bytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body, policy=email.policy.HTTP)
            params, files = {}, {}
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                data = part.get_payload(decode=True)
                if part.get_filename() is not None:
                    files[name] = {"name": part.get_filename(), "data": data, "mime": part.get_content_type()}
                else:
                    text = data.decode("utf-8")
                    try:
                        params[name] = json.loads(text) if text[:1] in "{[" else (int(text) if text.lstrip("-").isdigit() else text)
                    except ValueError:
                        params[name] = text
            return params, files
        return {}, {}

    def message_result(self, chat_id, text="", **more) -> dict:
        self.next_message += 1
        return {"message_id": self.next_message, "date": int(time.time()), "chat": {"id": chat_id}, "text": text, **more}

    def answer(self, method: str, p: dict, files: dict):
        if method == "getMe":
            return 200, dict(BOT)
        if method == "getUpdates":
            offset = int(p.get("offset") or 0)
            wait = float(p.get("timeout") or 0)
            end = time.time() + wait
            with self.cv:
                if self.webhook:
                    return 409, "Conflict: can't use getUpdates method while webhook is active; use deleteWebhook to delete the webhook first"
                if offset:
                    self.updates = [u for u in self.updates if u["update_id"] >= offset]
                while not self.updates and time.time() < end and not self.closing:
                    self.cv.wait(max(0.01, end - time.time()))
                return 200, list(self.updates[:100])
        if method == "deleteWebhook":
            self.webhook = False
            return 200, True
        if method == "sendMessage":
            text = p.get("text") or ""
            if units(text) > 4096:
                return 400, "Bad Request: message is too long"
            if self.reject_html and p.get("parse_mode") == "HTML":
                return 400, "Bad Request: can't parse entities: Unsupported start tag"
            res = self.message_result(p.get("chat_id"), text)
            with self.cv:
                self.sent.append({"method": method, **p, "message_id": res["message_id"]})
                self.cv.notify_all()
            return 200, res
        if method in ("sendPhoto", "sendDocument"):
            field = "photo" if method == "sendPhoto" else "document"
            f = files.get(field)
            if not f:
                return 400, "Bad Request: there is no file in the request"
            res = self.message_result(p.get("chat_id"))
            with self.cv:
                self.sent.append({"method": method, **p, "file": f, "message_id": res["message_id"]})
                self.cv.notify_all()
            return 200, res
        if method == "editMessageText":
            with self.cv:
                self.edits.append(dict(p))
                self.cv.notify_all()
            return 200, True
        if method == "sendChatAction":
            with self.cv:
                self.actions.append(dict(p))
            return 200, True
        if method == "answerCallbackQuery":
            with self.cv:
                self.answers.append(dict(p))
                self.cv.notify_all()
            return 200, True
        if method == "getFile":
            fid = p.get("file_id")
            if fid not in self.files:
                return 400, "Bad Request: invalid file_id"
            path, data = self.files[fid]
            return 200, {"file_id": fid, "file_unique_id": fid + "u", "file_size": len(data), "file_path": path}
        if method == "setMyCommands":
            return 200, True
        return 404, "Not Found: method not found"

    # ------------------------------------------------------------ what users do in Telegram

    def push(self, body: dict) -> int:
        with self.cv:
            uid = self.next_update
            self.next_update += 1
            self.updates.append({"update_id": uid, **body})
            self.cv.notify_all()
        return uid

    def push_again(self, update: dict) -> None:
        """Telegram sends an update again (it was never confirmed)."""
        with self.cv:
            self.updates.append(dict(update))
            self.cv.notify_all()

    def user(self, user_id: int = 111, first_name: str = "Sam") -> dict:
        return {"id": user_id, "is_bot": False, "first_name": first_name, "username": first_name.lower()}

    def message(self, text: str = "", *, user_id: int = 111, first_name: str = "Sam", chat_id: int | None = None,
                chat_type: str = "private", title: str = "", **more) -> int:
        chat = {"id": chat_id if chat_id is not None else user_id, "type": chat_type}
        if chat_type == "private":
            chat["first_name"] = first_name
        else:
            chat["title"] = title or "Team chat"
        self.next_message += 1
        msg = {"message_id": self.next_message, "date": int(time.time()), "chat": chat,
               "from": self.user(user_id, first_name), **more}
        if text:
            msg["text"] = text
        return self.push({"message": msg})

    def press(self, data: str, *, message: dict | None = None, user_id: int = 111, chat_id: int | None = None) -> int:
        message = message or {"message_id": 1, "chat": {"id": chat_id or user_id, "type": "private"}}
        return self.push({"callback_query": {"id": f"cb{self.next_update}", "from": self.user(user_id), "data": data,
                                             "message": message, "chat_instance": "x"}})

    def add_file(self, file_id: str, data: bytes, path: str) -> None:
        self.files[file_id] = (path, data)

    # ------------------------------------------------------------ checks

    def wait(self, fn, timeout: float = 10.0):
        end = time.time() + timeout
        with self.cv:
            while True:
                v = fn()
                if v or time.time() >= end:
                    return v
                self.cv.wait(min(0.05, max(0.001, end - time.time())))

    def to(self, chat_id) -> list[dict]:
        with self.cv:
            return [s for s in self.sent if str(s.get("chat_id")) == str(chat_id)]

    def texts(self, chat_id) -> list[str]:
        return [s.get("text") or "" for s in self.to(chat_id) if s["method"] == "sendMessage"]

    def method_calls(self, method: str) -> list[dict]:
        with self.cv:
            return [p for m, p in self.calls if m == method]
