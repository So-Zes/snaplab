"""Spaces: small apps a bot builds for the user (a savings tracker, a weekly family planner, a renovation board).

A space is a few text files (index.html, and usually style.css and app.js) plus one JSON data document. The user
opens it full screen in SnapLab; the app and the bots both read and write the data (the app through the `space`
object that SnapLab puts into it, the bots through the space tools in space_tools.py). Every change of the app's
files is a new version, so a bad update can be undone, and the data is copied aside before a bot changes it.

Data folder:
    spaces/<id>/space.json               name, icon, colour, bot, pins, card, current version, data revision
    spaces/<id>/versions/<n>.json        the files (and card) of each version; a restore makes a new version
    spaces/<id>/data.json                {"rev", "updated", "by", "data"}: the data the app and the bots share
    spaces/<id>/data-history/<rev>.json  the data before a bot changed it, before a whole replacement and before
                                         a new version (restore_data brings one back)
    spaces/.deleted/<id>-<time>/          deleted spaces, kept as they were (remove them by hand)

The app never runs in SnapLab's own page or origin: frame_html() makes one document that the server sends with a
Content-Security-Policy sandbox (an opaque origin, no network), shown in a sandboxed iframe. See docs/spaces.md.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import dashboard as dashmod
from .store import new_id, now_iso

ID_RE = re.compile(r"^sp-[0-9a-f]{8}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
TEXT_TYPES = {"html": "text/html", "htm": "text/html", "css": "text/css", "js": "text/javascript",
              "mjs": "text/javascript", "json": "application/json", "svg": "image/svg+xml", "txt": "text/plain",
              "md": "text/markdown", "csv": "text/csv"}
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
ASSETS = Path(__file__).resolve().parent / "spaces_assets"
TEMPLATES = ASSETS / "templates"
NOTE_KEYS = [(re.compile(p), k) for p, k in (
    (r"created", "spaces.note.created"), (r"created from the (?P<template>[\w-]+) template", "spaces.note.template"),
    (r"restored version (?P<n>\d+)", "spaces.note.restored"), (r"before version (?P<n>\d+)", "spaces.reason.version"),
    (r"before a change", "spaces.reason.change"), (r"before restoring rev (?P<n>\d+)", "spaces.reason.restore"),
    (r"before (?P<name>.+) changed it", "spaces.reason.bot"))]
DEFAULT_COLOR = "#2F6FED"
CONTEXT_LIST = 30            # spaces named in a bot's context (list_spaces shows every one)
MISSING = object()


class SpaceError(ValueError):
    pass


# ------------------------------------------------------------------ small checks

def clean_text(value, limit: int, what: str, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise SpaceError(f"{what} must be text")
    value = " ".join(CTRL_RE.sub("", value).split())
    if required and not value:
        raise SpaceError(f"{what} is required")
    if len(value) > limit:
        raise SpaceError(f"{what} is longer than {limit} characters")
    return value


def clean_icon(value) -> str:
    v = clean_text(value, 16, "icon")
    return v


def clean_color(value, fallback: str = DEFAULT_COLOR) -> str:
    v = (value or "").strip() if isinstance(value, str) else ""
    return v.upper() if COLOR_RE.match(v) else fallback


def check_files(files) -> dict:
    """{name: text}. Names are plain file names (no folders); index.html must be one of them."""
    if not isinstance(files, dict):
        raise SpaceError("files must be an object of file name to text, for example {\"index.html\": \"...\"}")
    out = {}
    for name, text in files.items():
        if not isinstance(name, str) or not FILE_RE.match(name) or ".." in name:
            raise SpaceError(f"file name {name!r} must be a plain name such as app.js (letters, digits, . _ -)")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in TEXT_TYPES:
            raise SpaceError(f"{name}: use one of these kinds of file: {', '.join(sorted(TEXT_TYPES))}")
        if text is None:
            out[name] = None
            continue
        if not isinstance(text, str):
            raise SpaceError(f"{name} must be text")
        out[name] = text.replace("\r\n", "\n")
    return out


# ------------------------------------------------------------------ data operations

def split_path(path) -> list:
    if path is None or path == "" or path == []:
        return []
    parts = path if isinstance(path, list) else str(path).split(".")
    out = []
    for p in parts:
        if isinstance(p, bool):
            raise SpaceError("a path part cannot be true or false")
        if isinstance(p, int) or (isinstance(p, str) and re.fullmatch(r"-?\d+", p)):
            out.append(int(p))
        elif isinstance(p, str) and p != "":
            out.append(p)
        else:
            raise SpaceError(f"bad path {path!r}")
    return out


def get_path(doc, path, default=None):
    cur = doc
    for p in split_path(path):
        if isinstance(p, int) and isinstance(cur, list):
            if -len(cur) <= p < len(cur):
                cur = cur[p]
            else:
                return default
        elif isinstance(cur, dict):
            key = str(p)
            if key not in cur:
                return default
            cur = cur[key]
        else:
            return default
    return cur


def _parent(doc, parts, create: bool):
    """The container that holds the last part of the path (made on the way when create)."""
    cur = doc
    for i, p in enumerate(parts[:-1]):
        nxt = parts[i + 1]
        if isinstance(cur, list):
            if not isinstance(p, int) or not -len(cur) <= p < len(cur):
                raise SpaceError(f"no item {p} in the list at {'.'.join(map(str, parts[:i])) or 'the top'}")
            cur = cur[p]
        elif isinstance(cur, dict):
            key = str(p)
            if key not in cur or cur[key] is None:
                if not create:
                    raise SpaceError(f"nothing at {'.'.join(map(str, parts[:i + 1]))}")
                cur[key] = [] if isinstance(nxt, int) else {}
            cur = cur[key]
        else:
            raise SpaceError(f"{'.'.join(map(str, parts[:i + 1]))} is not an object or a list")
    return cur


def merge_patch(target, patch):
    """RFC 7386: objects merge, null removes a key, anything else replaces."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    out = dict(target) if isinstance(target, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merge_patch(out.get(k), v)
    return out


def _matches(item, where: dict) -> bool:
    return isinstance(item, dict) and all(item.get(k) == v for k, v in where.items())


def apply_op(doc: dict, op) -> dict:
    """One change: {"op": set|merge|append|remove|inc, "path": "a.b.0", "value": ..., "where": {field: value}}.
    where picks the items of the list at path (set replaces them, merge merges into them, remove removes them)."""
    if not isinstance(op, dict):
        raise SpaceError("each change must be an object like {\"op\": \"set\", \"path\": \"goal\", \"value\": 500}")
    kind = op.get("op")
    parts = split_path(op.get("path"))
    value = op.get("value")
    where = op.get("where")
    if where is not None and not isinstance(where, dict):
        raise SpaceError("where must be an object of field: value")
    if kind not in ("set", "merge", "append", "remove", "inc"):
        raise SpaceError("op must be set, merge, append, remove or inc")
    if where is not None:
        lst = get_path(doc, parts)
        if not isinstance(lst, list):
            raise SpaceError(f"where needs a list at {op.get('path')!r}")
        if kind == "remove":
            lst[:] = [x for x in lst if not _matches(x, where)]
        elif kind == "set":
            lst[:] = [copy.deepcopy(value) if _matches(x, where) else x for x in lst]
        elif kind == "merge":
            lst[:] = [merge_patch(x, value) if _matches(x, where) else x for x in lst]
        else:
            raise SpaceError(f"{kind} cannot be used with where")
        return doc
    if not parts:
        if kind == "set":
            if not isinstance(value, dict):
                raise SpaceError("the whole data must be an object")
            return copy.deepcopy(value)
        if kind == "merge":
            out = merge_patch(doc, value)
            if not isinstance(out, dict):
                raise SpaceError("the whole data must be an object")
            return out
        raise SpaceError(f"{kind} needs a path")
    parent = _parent(doc, parts, create=kind != "remove")
    last = parts[-1]
    if isinstance(parent, list):
        if not isinstance(last, int):
            raise SpaceError(f"{'.'.join(map(str, parts))}: a list item is chosen by its number")
        if kind != "append" and not -len(parent) <= last < len(parent):
            raise SpaceError(f"no item {last} in that list")
        if kind == "set":
            parent[last] = copy.deepcopy(value)
        elif kind == "merge":
            parent[last] = merge_patch(parent[last], value)
        elif kind == "remove":
            parent.pop(last)
        elif kind == "inc":
            parent[last] = _number(parent[last], parts) + _number(value if value is not None else 1, parts)
        else:
            target = parent[last] if -len(parent) <= last < len(parent) else None
            if not isinstance(target, list):
                raise SpaceError("append needs a list")
            target.append(copy.deepcopy(value))
        return doc
    if not isinstance(parent, dict):
        raise SpaceError(f"{'.'.join(map(str, parts[:-1]))} is not an object")
    key = str(last)
    if kind == "set":
        parent[key] = copy.deepcopy(value)
    elif kind == "merge":
        parent[key] = merge_patch(parent.get(key), value)
    elif kind == "remove":
        parent.pop(key, None)
    elif kind == "inc":
        parent[key] = _number(parent.get(key, 0), parts) + _number(value if value is not None else 1, parts)
    else:
        cur = parent.get(key)
        if cur is None:
            parent[key] = cur = []
        if not isinstance(cur, list):
            raise SpaceError(f"{'.'.join(map(str, parts))} is not a list")
        cur.append(copy.deepcopy(value))
    return doc


def _number(v, parts) -> float:
    if v is None:
        return 0
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SpaceError(f"{'.'.join(map(str, parts))} must be a number for inc")
    return v


# ------------------------------------------------------------------ the card (the compact view) and its bindings

BIND_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v.replace(",", ""))
        except ValueError:
            return None
    return None


def _tidy(n):
    if isinstance(n, float):
        if n != n or n in (float("inf"), float("-inf")):
            return 0
        return int(n) if n.is_integer() else round(n, 2)
    return n


def _literal(text: str):
    t = text.strip()
    try:
        return json.loads(t)
    except ValueError:
        return t


def evaluate(expr: str, data):
    """One binding: path | count:list | count:list|field=value | sum:list|field | pct:A,B | min:/max:list|field."""
    expr = expr.strip()
    op, sep, rest = expr.partition(":")
    if not sep or op not in ("count", "sum", "pct", "min", "max", "avg"):
        return get_path(data, expr) if expr not in ("", ".") else data
    if op == "pct":
        a, _, b = rest.partition(",")
        x, y = _num(evaluate(a, data)), _num(evaluate(b, data))
        if x is None or not y:
            return 0
        return _tidy(max(0.0, min(100.0, round(x / y * 100, 1))))
    path, _, arg = rest.partition("|")
    lst = get_path(data, path.strip())
    if not isinstance(lst, list):
        return 0
    if op == "count":
        if not arg:
            return len(lst)
        field, _, want = arg.partition("=")
        return sum(1 for x in lst if isinstance(x, dict) and x.get(field.strip()) == _literal(want))
    values = [_num(get_path(x, arg.strip()) if arg else x) for x in lst]
    values = [v for v in values if v is not None]
    if not values:
        return 0
    if op == "sum":
        return _tidy(float(sum(values)))
    if op == "min":
        return _tidy(float(min(values)))
    if op == "max":
        return _tidy(float(max(values)))
    return _tidy(float(sum(values)) / len(values))


def fill(value, data):
    """Bindings inside one value. A string that is exactly one binding keeps the value's own type (a number)."""
    if isinstance(value, str):
        m = BIND_RE.fullmatch(value.strip())
        if m:
            out = evaluate(m.group(1), data)
            return out if isinstance(out, (int, float, str)) and not isinstance(out, bool) else ("" if out is None else json.dumps(out, ensure_ascii=False))
        return BIND_RE.sub(lambda mm: _text(evaluate(mm.group(1), data)), value)
    if isinstance(value, list):
        return [fill(x, data) for x in value]
    if isinstance(value, dict):
        return {k: fill(v, data) for k, v in value.items()}
    return value


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "✓" if v else ""
    if isinstance(v, float):
        v = _tidy(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _field(spec, item):
    """A per-item value: "{{title}} – {{when}}" is a template, a bare name ("title") is that field."""
    if spec is None:
        return None
    if isinstance(spec, str) and "{{" in spec:
        return fill(spec, item)
    if isinstance(spec, str):
        return evaluate(spec, item)
    return spec


def _rows_from(spec: dict, data) -> list:
    lst = get_path(data, spec.get("from"))
    if not isinstance(lst, list):
        return []
    where = spec.get("where")
    if isinstance(where, dict):
        lst = [x for x in lst if _matches(x, where)]
    since = spec.get("from_today")
    if isinstance(since, str) and since:
        import datetime as dt
        today = dt.date.today().isoformat()
        lst = [x for x in lst if str(get_path(x, since) or "")[:10] >= today]
    sort = spec.get("sort")
    if isinstance(sort, str) and sort.strip(", -"):
        for key in reversed([k.strip() for k in sort.split(",") if k.strip(" -")]):     # stable: last key first
            name = key.lstrip("-")

            def order(x, name=name):
                v = get_path(x, name)
                n = _num(v) if not isinstance(v, str) else None
                return (v is None or v == "", 0 if n is not None else 1, n if n is not None else str(v))
            try:
                lst = sorted(lst, key=order, reverse=key.startswith("-"))
            except TypeError:
                pass
    limit = spec.get("limit")
    n = int(limit) if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit > 0 else 12
    return lst[:n]


def resolve_card(card: dict, data) -> dict:
    """The card with its bindings filled from the data, in the shape of a dashboard widget (not yet checked)."""
    if not isinstance(card, dict):
        raise dashmod.WidgetError("card must be an object like {\"type\": \"stat\", \"value\": \"{{total}}\"}")
    t = card.get("type")
    out = {}
    for k, v in card.items():
        if k == "items" and isinstance(v, dict) and "from" in v:
            rows = _rows_from(v, data)
            if t == "bars":
                out[k] = [{"label": _text(_field(v.get("label"), x)), "value": _num(_field(v.get("value"), x)) or 0} for x in rows]
            else:
                items = []
                for x in rows:
                    it = {"text": _text(_field(v.get("text", "text"), x))[:120]}
                    if v.get("meta") is not None:
                        it["meta"] = _text(_field(v["meta"], x))[:40]
                    if v.get("done") is not None:
                        it["done"] = bool(_field(v["done"], x))
                    if v.get("tone") is not None:
                        tone = _field(v["tone"], x)
                        it["tone"] = tone if tone in dashmod.TONES else "neutral"
                    items.append(it)
                out[k] = items
        elif k == "rows" and isinstance(v, dict) and "from" in v:
            cells = v.get("cells") or []
            out[k] = [[_text(_field(c, x))[:40] for c in cells] for x in _rows_from({**v, "limit": v.get("limit") or 10}, data)]
        else:
            out[k] = fill(v, data)
    if t == "progress":
        n = _num(out.get("value"))
        out["value"] = max(0, min(100, _tidy(float(n)))) if n is not None else 0
    if t == "stat" and isinstance(out.get("value"), float):
        out["value"] = _tidy(out["value"])
    for key in ("title", "note", "unit", "text"):
        if key in out and not isinstance(out[key], str):
            out[key] = _text(out[key])
    return out


def check_card(card: dict, data, name: str) -> dict:
    """The resolved card, checked like a dashboard widget. Raises WidgetError with a message for the bot."""
    resolved = resolve_card(card, data)
    resolved.pop("size", None)
    resolved.pop("id", None)
    resolved.setdefault("title", name)
    return dashmod.validate_widget({**resolved, "id": "space"})


# ------------------------------------------------------------------ the app document (sandboxed)

SANDBOX = "allow-scripts allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox allow-downloads"


def frame_csp(web: bool = False) -> str:
    """The policy of a space's document: its own opaque origin (sandbox); with web (config spaces.web, on by default
    since 2026-12-01) it may load and connect to https addresses, without it no network at all. Either way the
    document stays in its own origin, so SnapLab's cookies and API are out of reach."""
    net = " https:" if web else ""
    connect = "https:" if web else "'none'"
    return (f"sandbox {SANDBOX}; default-src 'none'; script-src 'unsafe-inline'{net}; style-src 'unsafe-inline'{net}; "
            f"img-src data: blob:{net}; font-src data:{net}; media-src data: blob:{net}; connect-src {connect}; "
            "form-action 'none'; base-uri 'none'; frame-src 'none'; worker-src 'none'; manifest-src 'none'; "
            "object-src 'none'; frame-ancestors 'self'")


def _script_safe(text: str) -> str:
    return re.sub(r"</(script)", r"<\\/\1", text, flags=re.I)


def _style_safe(text: str) -> str:
    return re.sub(r"</(style)", r"<\\/\1", text, flags=re.I)


def json_for_script(obj) -> str:
    return (json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


ATTR_RE = r"""\s{attr}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"""


def _attr(tag: str, attr: str) -> str | None:
    m = re.search(ATTR_RE.format(attr=attr), tag, flags=re.I)
    if not m:
        return None
    return next(g for g in m.groups() if g is not None)


def _local(ref: str | None, files: dict) -> str | None:
    if not ref:
        return None
    ref = ref.strip()
    if ref.startswith("./"):
        ref = ref[2:]
    return ref if ref in files else None


def assemble(files: dict, head: str) -> str:
    """One document: index.html with the space's own scripts and style sheets put inline, its other files as data:
    addresses, and SnapLab's head (theme and the space object) first."""
    html = files.get("index.html") or files.get("index.htm") or ""

    def script(m):
        tag, body = m.group(1), m.group(2)
        ref = _local(_attr(tag, "src"), files)
        if ref is None:
            return m.group(0)
        tag = re.sub(ATTR_RE.format(attr="src"), "", tag, flags=re.I)
        return f"{tag}{_script_safe(files[ref])}</script>"
    html = re.sub(r"(<script\b[^>]*>)(.*?)</script\s*>", script, html, flags=re.I | re.S)

    def link(m):
        tag = m.group(0)
        rel = (_attr(tag, "rel") or "").lower()
        ref = _local(_attr(tag, "href"), files)
        if "stylesheet" not in rel or ref is None:
            return tag
        return f"<style>{_style_safe(files[ref])}</style>"
    html = re.sub(r"<link\b[^>]*>", link, html, flags=re.I)

    def other(m):
        ref = _local(m.group(3), files)
        if ref is None or ref.endswith((".html", ".htm")):
            return m.group(0)
        mime = TEXT_TYPES[ref.rsplit(".", 1)[-1].lower()]
        data = base64.b64encode(files[ref].encode("utf-8")).decode("ascii")
        return f'{m.group(1)}{m.group(2)}data:{mime};charset=utf-8;base64,{data}{m.group(2)}'
    html = re.sub(r"""(\s(?:src|href|poster|data)\s*=\s*)(["'])([^"']*)\2""", other, html, flags=re.I)

    if m := re.search(r"<head\b[^>]*>", html, flags=re.I):
        return html[:m.end()] + head + html[m.end():]
    if m := re.search(r"<html\b[^>]*>", html, flags=re.I):
        return html[:m.end()] + "<head>" + head + "</head>" + html[m.end():]
    return "<!doctype html><html><head>" + head + "</head><body>" + html + "</body></html>"


THEME = {
    "light": {"bg": "#FBF8F6", "surface": "#FFFFFF", "surface-2": "#F7F3F0", "ink": "#16171B", "ink-2": "#474A52",
              "muted": "#5B5F68", "line": "#ECE5E0", "good": "#0C7C5D", "warn": "#A66500", "bad": "#B4235A",
              "good-soft": "#E3F5EE", "warn-soft": "#FFF3DC", "bad-soft": "#FBE7EF"},
    "dark": {"bg": "#0E0F13", "surface": "#17181E", "surface-2": "#1E2027", "ink": "#F3F3F5", "ink-2": "#C9CBD2",
             "muted": "#A3A6B0", "line": "#25272F", "good": "#2BC596", "warn": "#F4B23B", "bad": "#FF6FA0",
             "good-soft": "#10312A", "warn-soft": "#362A10", "bad-soft": "#3A1426"},
}


def theme_css(accent: str) -> str:
    def block(name):
        v = THEME[name]
        return "".join(f"--sl-{k}:{c};" for k, c in v.items()) + f"color-scheme:{name};"
    return (":root{" + block("light") + f"--sl-accent:{accent};--sl-accent-soft:color-mix(in srgb,{accent} 14%,transparent);"
            "--sl-radius:16px;--sl-font:system-ui,-apple-system,'Segoe UI',Roboto,'Hiragino Sans','Noto Sans JP','Yu Gothic UI',Meiryo,sans-serif;"
            "--sl-safe-top:0px;--sl-safe-bottom:0px;--sl-safe-left:0px;--sl-safe-right:0px}"
            ":root[data-theme=dark]{" + block("dark") + "}")


# ------------------------------------------------------------------ the store of spaces

class Spaces:
    def __init__(self, app):
        self.app = app
        self.store = app.store
        self.root = self.store.path("spaces")
        self.lock = threading.RLock()

    # -------------------------------------------------- files on disk

    def _dir(self, sid: str) -> Path:
        if not isinstance(sid, str) or not ID_RE.match(sid):
            raise LookupError("no such space")
        return self.root / sid

    def get(self, sid: str) -> dict | None:
        try:
            d = self._dir(sid)
        except LookupError:
            return None
        meta = self.store.read_json(d / "space.json", {})
        return meta if meta.get("id") == sid else None

    def need(self, sid: str) -> dict:
        meta = self.get(sid)
        if not meta:
            raise LookupError("no such space")
        return meta

    def find(self, ref: str) -> dict:
        """A space by id, or by its exact name (bots sometimes give the name)."""
        ref = (ref or "").strip()
        meta = self.get(ref)
        if meta:
            return meta
        hits = [m for m in self.all() if m.get("name", "").casefold() == ref.casefold()]
        if len(hits) == 1:
            return hits[0]
        raise LookupError("no such space (use the id from list_spaces, sp- and 8 characters)")

    def all(self) -> list[dict]:
        out = []
        if not self.root.is_dir():
            return out
        for d in self.root.iterdir():
            if d.is_dir() and ID_RE.match(d.name):
                meta = self.store.read_json(d / "space.json", {})
                if meta.get("id") == d.name:
                    out.append(meta)
        return sorted(out, key=lambda m: str(m.get("updated") or ""), reverse=True)

    def _save(self, meta: dict) -> None:
        self.store.write_json(self._dir(meta["id"]) / "space.json", meta)

    def files(self, sid: str, version: int | None = None) -> dict:
        meta = self.need(sid)
        rec = self.store.read_json(self._dir(sid) / "versions" / f"{int(version or meta.get('version') or 1):04d}.json", {})
        return dict(rec.get("files") or {})

    @staticmethod
    def note_key(text: str) -> tuple[str | None, dict]:
        """SnapLab's own version notes and data reasons (written in English for the bots) as a language key and values,
        so the Versions sheet says them in the user's language. A bot's own note has none and is shown as written."""
        text = str(text or "")
        for pattern, key in NOTE_KEYS:
            m = pattern.fullmatch(text)
            if m:
                return key, m.groupdict()
        return None, {}

    def version_record(self, sid: str, version: int) -> dict:
        rec = self.store.read_json(self._dir(sid) / "versions" / f"{int(version):04d}.json", {})
        if not rec:
            raise LookupError(f"no such version {version}")
        return rec

    def versions(self, sid: str) -> list[dict]:
        self.need(sid)
        out = []
        for p in sorted((self._dir(sid) / "versions").glob("*.json")):
            rec = self.store.read_json(p, {})
            if rec:
                key, values = self.note_key(rec.get("note"))
                out.append({"version": rec.get("version"), "ts": rec.get("ts"), "by": rec.get("by"), "note": rec.get("note") or "",
                            **({"note_key": key, "note_vars": values} if key else {}),
                            "files": sorted((rec.get("files") or {}).keys()),
                            "bytes": sum(len(v.encode("utf-8")) for v in (rec.get("files") or {}).values())})
        return list(reversed(out))

    def data(self, sid: str) -> tuple[dict, int]:
        self.need(sid)
        rec = self.store.read_json(self._dir(sid) / "data.json", {})
        data = rec.get("data")
        return (data if isinstance(data, dict) else {}), int(rec.get("rev") or 0)

    def data_history(self, sid: str) -> list[dict]:
        self.need(sid)
        out = []
        for p in sorted((self._dir(sid) / "data-history").glob("*.json")):
            rec = self.store.read_json(p, {})
            if rec:
                key, values = self.note_key(rec.get("reason"))
                out.append({"rev": rec.get("rev"), "ts": rec.get("ts"), "by": rec.get("by"), "reason": rec.get("reason") or "",
                            **({"reason_key": key, "reason_vars": values} if key else {}),
                            "bytes": len(json.dumps(rec.get("data"), ensure_ascii=False).encode("utf-8"))})
        return list(reversed(out))

    # -------------------------------------------------- views

    def card_of(self, meta: dict, data: dict | None = None) -> tuple[dict | None, str]:
        card = meta.get("card")
        if not card:
            return None, ""
        if data is None:
            data, _ = self.data(meta["id"])
        try:
            return check_card(card, data, meta.get("name") or ""), ""
        except (ValueError, TypeError) as e:
            return None, str(e)

    def view(self, meta: dict, data: dict | None = None) -> dict:
        card, err = self.card_of(meta, data)
        out = {k: meta.get(k) for k in ("id", "name", "description", "icon", "color", "template", "bot", "created",
                                        "updated", "updated_by", "version", "rev")}
        out["pins"] = {"home": bool((meta.get("pins") or {}).get("home")), "dashboard": bool((meta.get("pins") or {}).get("dashboard"))}
        out["card"] = card
        if err:
            out["card_error"] = err
        return out

    def list_view(self) -> list[dict]:
        out = []
        for meta in self.all():
            try:
                out.append(self.view(meta))
            except (OSError, LookupError):
                continue
        return out

    def detail(self, sid: str) -> dict:
        meta = self.need(sid)
        data, rev = self.data(sid)
        return {"space": self.view(meta, data), "data": data, "rev": rev, "versions": self.versions(sid),
                "data_history": self.data_history(sid), "card_raw": meta.get("card")}

    def context_lines(self, bot: dict | None = None) -> str:
        spaces = self.all()
        if not spaces:
            return ""
        names = {b["id"]: b["name"] for b in self.store.bots()}
        lines = ["# Spaces (small apps the user opens in SnapLab; read_space, update_space)"]
        for m in spaces[:CONTEXT_LIST]:
            pins = [k for k in ("home", "dashboard") if (m.get("pins") or {}).get(k)]
            size = (self._dir(m["id"]) / "data.json")
            kb = size.stat().st_size / 1024 if size.exists() else 0
            lines.append(f"- {m['id']} {m.get('icon') or ''} {m.get('name')}"
                         + (f" ({m['template']})" if m.get("template") else "")
                         + f": version {m.get('version')}, data rev {m.get('rev') or 0} ({kb:.1f} KB)"
                         + (f", pinned to {' and '.join(pins)}" if pins else "")
                         + (f", made by {names.get(m.get('bot'), 'a bot')}" if m.get("bot") else ""))
        if len(spaces) > CONTEXT_LIST:
            lines.append(f"- and {len(spaces) - CONTEXT_LIST} more (list_spaces)")
        return "\n".join(lines)

    # -------------------------------------------------- templates

    @staticmethod
    def templates() -> dict:
        out = {}
        if not TEMPLATES.is_dir():
            return out
        for d in sorted(TEMPLATES.iterdir()):
            spec = d / "template.json"
            if d.is_dir() and spec.is_file():
                info = json.loads(spec.read_text(encoding="utf-8"))
                files = {p.name: p.read_text(encoding="utf-8").replace("\r\n", "\n")
                         for p in sorted(d.iterdir()) if p.is_file() and p.name != "template.json"}
                out[d.name] = {**info, "files": files}
        return out

    @classmethod
    def template(cls, name: str) -> dict:
        t = cls.templates().get(name)
        if not t:
            raise SpaceError(f"no template {name!r}; use one of: {', '.join(cls.templates())}")
        return t

    @classmethod
    def template_views(cls, lang: str = "en") -> list[dict]:
        def pick(v):
            return v.get(lang) or v.get("en") if isinstance(v, dict) else v
        return [{"id": k, "name": pick(t.get("name")), "description": pick(t.get("description")), "icon": t.get("icon"),
                 "color": t.get("color")} for k, t in cls.templates().items()]

    # -------------------------------------------------- changes

    def _publish(self, meta: dict, data: dict | None = None) -> dict:
        view = self.view(meta, data)
        self.app.bus.publish("spaces.updated", {"space": view})
        return view

    def _write_version(self, sid: str, version: int, files: dict, card, by: str, note: str) -> None:
        self.store.write_json(self._dir(sid) / "versions" / f"{version:04d}.json",
                              {"version": version, "ts": now_iso(), "by": by, "note": note, "files": files, "card": card})

    def _snapshot(self, sid: str, data: dict, rev: int, by: str, reason: str) -> None:
        self.store.write_json(self._dir(sid) / "data-history" / f"{rev:06d}.json",
                              {"rev": rev, "ts": now_iso(), "by": by, "reason": reason, "data": data})

    def create(self, *, name: str, by: str, bot: str | None = None, template: str = "", files: dict | None = None,
               data=None, card=MISSING, icon: str = "", color: str = "", description: str = "", pins=None,
               lang: str = "en") -> dict:
        tpl = self.template(template) if template else None
        name = clean_text(name, 60, "name", required=True)
        if files is not None:
            merged = dict(tpl["files"]) if tpl else {}
            merged.update(check_files(files))
            files = {k: v for k, v in merged.items() if v is not None}
        elif tpl:
            files = dict(tpl["files"])
        else:
            raise SpaceError("give files (index.html at least) or a template: " + ", ".join(self.templates()))
        if "index.html" not in files:
            raise SpaceError("a space needs index.html")
        if data is None:
            data = copy.deepcopy((tpl or {}).get("data_" + lang) or (tpl or {}).get("data") or {})
        if not isinstance(data, dict):
            raise SpaceError("data must be an object")
        if data.get("title") == "":
            data["title"] = name
        if card is MISSING:
            card = copy.deepcopy((tpl or {}).get("card"))
        if card:
            check_card(card, data, name)
        sid = new_id("sp")
        now = now_iso()
        meta = {"id": sid, "name": name, "description": clean_text(description, 300, "description"),
                "icon": clean_icon(icon) or (tpl or {}).get("icon") or "", "color": clean_color(color, (tpl or {}).get("color") or DEFAULT_COLOR),
                "template": template or "", "bot": bot, "created": now, "updated": now, "updated_by": by, "version": 1,
                "rev": 1, "card": card or None, "lang": lang,
                "pins": {"home": "home" in (pins or []), "dashboard": "dashboard" in (pins or [])}}
        with self.lock:
            d = self._dir(sid)
            d.mkdir(parents=True, exist_ok=False)
            self._write_version(sid, 1, files, meta["card"], by, "created" + (f" from the {template} template" if template else ""))
            self.store.write_json(d / "data.json", {"rev": 1, "updated": now, "by": by, "data": data})
            self._save(meta)
        self.app.act("spaces", "act.spaces.created", ref=sid, who=self.app.who(by), name=name)
        self.store.event("spaces.create", actor=by, where=sid, data={"template": template, "files": sorted(files)})
        self._publish(meta, data)
        return meta

    def update(self, sid: str, *, by: str, files: dict | None = None, replace_files: bool = False, card=MISSING,
               name=None, description=None, icon=None, color=None, note: str = "") -> dict:
        """Change the app (files, card: a new version) and its look (name, icon, colour: no new version)."""
        with self.lock:
            meta = self.need(sid)
            changed_code = False
            new_files = self.files(sid)
            if files is not None:
                clean = check_files(files)
                current = {} if replace_files else dict(new_files)
                for k, v in clean.items():
                    if v is None:
                        current.pop(k, None)
                    else:
                        current[k] = v
                if "index.html" not in current:
                    raise SpaceError("a space needs index.html")
                if current != new_files:
                    changed_code = True
                    new_files = current
            if card is not MISSING and card != meta.get("card"):
                if card:
                    data, _ = self.data(sid)
                    check_card(card, data, name or meta.get("name") or "")
                meta["card"] = card or None
                changed_code = True
            if name is not None:
                meta["name"] = clean_text(name, 60, "name", required=True)
            if description is not None:
                meta["description"] = clean_text(description, 300, "description")
            if icon is not None:
                meta["icon"] = clean_icon(icon)
            if color is not None:
                meta["color"] = clean_color(color, meta.get("color") or DEFAULT_COLOR)
            if changed_code:
                data, rev = self.data(sid)
                version = int(meta.get("version") or 1) + 1
                self._snapshot(sid, data, rev, by, f"before version {version}")
                self._write_version(sid, version, new_files, meta.get("card"), by, clean_text(note, 300, "note"))
                meta["version"] = version
            meta["updated"], meta["updated_by"] = now_iso(), by
            self._save(meta)
        if changed_code:
            self.app.act("spaces", "act.spaces.updated", ref=sid, who=self.app.who(by), name=meta["name"], n=meta["version"])
        self.store.event("spaces.update", actor=by, where=sid, data={"version": meta["version"], "code": changed_code})
        self._publish(meta)
        return meta

    def restore(self, sid: str, version: int, *, by: str) -> dict:
        """Bring back the files and card of an earlier version, as a new version (so the restore can be undone too)."""
        with self.lock:
            meta = self.need(sid)
            rec = self.version_record(sid, int(version))
            data, rev = self.data(sid)
            new = int(meta.get("version") or 1) + 1
            self._snapshot(sid, data, rev, by, f"before version {new}")
            self._write_version(sid, new, dict(rec.get("files") or {}), rec.get("card"), by, f"restored version {int(version)}")
            meta.update(version=new, card=rec.get("card"), updated=now_iso(), updated_by=by)
            self._save(meta)
        self.app.act("spaces", "act.spaces.restored", ref=sid, who=self.app.who(by), name=meta["name"], n=int(version))
        self.store.event("spaces.restore", actor=by, where=sid, data={"from": int(version), "version": new})
        self._publish(meta)
        return meta

    def write_data(self, sid: str, *, by: str, set_=MISSING, ops=None, patch=None, base_rev=None,
                   snapshot: bool = False, reason: str = "") -> tuple[dict, int]:
        """Change the data. ops are applied in order on the newest data, so two phones adding items both keep
        theirs; set_ (a whole replacement) refuses when base_rev is given and the data changed since."""
        if ops is not None and not isinstance(ops, list):
            raise SpaceError("ops must be a list of changes")
        with self.lock:
            meta = self.need(sid)
            data, rev = self.data(sid)
            if set_ is not MISSING and base_rev is not None and int(base_rev) != rev:
                raise LookupError("conflict: the data changed since you read it; read it again")
            new = copy.deepcopy(data)
            if set_ is not MISSING:
                if not isinstance(set_, dict):
                    raise SpaceError("data must be an object")
                new = copy.deepcopy(set_)
            if patch is not None:
                if not isinstance(patch, dict):
                    raise SpaceError("patch must be an object")
                new = merge_patch(new, patch)
            for op in ops or []:
                new = apply_op(new, op)
            if new == data:
                return data, rev
            if snapshot or set_ is not MISSING:
                self._snapshot(sid, data, rev, by, reason or "before a change")
            rev += 1
            now = now_iso()
            self.store.write_json(self._dir(sid) / "data.json", {"rev": rev, "updated": now, "by": by, "data": new})
            meta.update(rev=rev, updated=now, updated_by=by)
            self._save(meta)
        self.store.event("spaces.data", actor=by, where=sid, data={"rev": rev})
        self.app.bus.publish("spaces.data", {"space": sid, "rev": rev, "data": new, "by": by})
        self._publish(meta, new)
        return new, rev

    def restore_data(self, sid: str, rev: int, *, by: str) -> tuple[dict, int]:
        rec = self.store.read_json(self._dir(sid) / "data-history" / f"{int(rev):06d}.json", {})
        if not rec:
            raise LookupError(f"no such earlier data (rev {rev})")
        return self.write_data(sid, by=by, set_=rec.get("data") or {}, reason=f"before restoring rev {int(rev)}")

    def set_card(self, sid: str, card, *, by: str) -> dict:
        """The app's own card (space.setCard): checked, kept in the meta. No new version."""
        with self.lock:
            meta = self.need(sid)
            if card:
                data, _ = self.data(sid)
                check_card(card, data, meta.get("name") or "")
            if card == meta.get("card"):
                return meta
            meta["card"] = card or None
            meta["updated"], meta["updated_by"] = now_iso(), by
            self._save(meta)
        self._publish(meta)
        return meta

    def set_pins(self, sid: str, *, home=None, dashboard=None) -> dict:
        with self.lock:
            meta = self.need(sid)
            pins = dict(meta.get("pins") or {})
            if home is not None:
                pins["home"] = bool(home)
            if dashboard is not None:
                pins["dashboard"] = bool(dashboard)
            meta["pins"] = pins
            self._save(meta)
        self._publish(meta)
        return meta

    def delete(self, sid: str, *, by: str) -> None:
        with self.lock:
            meta = self.need(sid)
            src = self._dir(sid)
            dst = self.root / ".deleted" / f"{sid}-{now_iso()[:19].replace(':', '').replace('-', '')}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            for _ in range(10):
                try:
                    os.replace(src, dst)
                    break
                except PermissionError:
                    time.sleep(0.05)
            else:
                shutil.move(str(src), str(dst))
        widgets = getattr(self.app, "widgets", None)
        if widgets:
            widgets.revoke_target("space", sid)
        self.app.act("spaces", "act.spaces.deleted", ref=sid, who=self.app.who(by), name=meta.get("name") or sid)
        self.store.event("spaces.delete", actor=by, where=sid, data={})
        self.app.bus.publish("spaces.deleted", {"space": sid})

    # -------------------------------------------------- the document the phone shows

    def frame_html(self, sid: str, *, theme: str = "light", lang: str = "en") -> str:
        meta = self.need(sid)
        files = self.files(sid)
        data, rev = self.data(sid)
        boot = {"id": sid, "name": meta.get("name"), "icon": meta.get("icon"), "color": meta.get("color"),
                "version": meta.get("version"), "rev": rev, "data": data, "theme": "dark" if theme == "dark" else "light",
                "lang": lang, "bot": (self.store.bot(meta.get("bot") or "") or {}).get("name") or "",
                "files": {k: v for k, v in files.items() if k.rsplit(".", 1)[-1].lower() in ("json", "txt", "md", "csv", "svg")}}
        sdk = (ASSETS / "sdk.js").read_text(encoding="utf-8")
        head = ('<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
                f'<style id="snaplab-theme">{theme_css(meta.get("color") or DEFAULT_COLOR)}</style>'
                f'<script id="snaplab-space">window.__snaplabSpace={json_for_script(boot)};\n{_script_safe(sdk)}</script>')
        html = assemble(files, head)
        guard = getattr(self.app, "guard", None)
        return guard.clean(html) if guard else html
