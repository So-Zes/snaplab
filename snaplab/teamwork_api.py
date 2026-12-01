"""The web API of the Skills, People and Team work screens (server.py hands these paths here).

GET  /api/skills                       the library: every skill (name, description, files, pins) and each bot's pins
GET  /api/skills/<name>                one skill: its SKILL.md, front matter, body and bundled files
GET  /api/skills/<name>/file?path=...  one bundled file as text (binary files: their size only)
POST /api/skills                       {action: save, name, text} | {action: delete, name} |
                                       {action: pin, name, bot, pinned} |
                                       {action: import, files: [{path, data (base64)}]} (a SKILL.md, a folder or a .zip)
GET  /api/people                       every card (hidden and merged ones too, marked)
GET  /api/people/<id>                  one card with facts from bots' memory and the last conversations that name them
POST /api/people                       {action: create, name, ...} | {action: update, id, ...} | {action: merge, keep, other}
                                       | {action: hide, id, hidden} | {action: unmerge, id}
GET  /api/teamwork                     every bot's open work and recent handoffs (team_overview)
GET  /api/teamwork/now/<bot>           one bot's Now card (teamwork.status)
POST /api/teamwork/handoff             {item, to, note}: the user hands a work item to a bot
"""
from __future__ import annotations

import base64
import binascii
import re

from . import teamwork

SKILL_PATH = re.compile(r"/api/skills/([a-z0-9-]{1,64})(/file)?")
PERSON_PATH = re.compile(r"/api/people/(pe-[0-9a-f]{8})")
NOW_PATH = re.compile(r"/api/teamwork/now/(b-[0-9a-f]{8})")


def get(app, path: str, query: dict) -> tuple[int, dict]:
    if path == "/api/skills":
        return 200, {"ok": True, **app.skills.view()}
    if m := SKILL_PATH.fullmatch(path):
        if m.group(2):
            rel = (query.get("path") or [""])[0]
            try:
                text, size = app.skills.read_file(m.group(1), rel)
            except (LookupError, ValueError) as e:
                return 404, {"ok": False, "error": str(e)}
            return 200, {"ok": True, "path": rel, "text": text, "size": size, "binary": text is None}
        s = app.skills.get(m.group(1))
        if not s:
            return 404, {"ok": False, "error": "no such skill"}
        return 200, {"ok": True, "skill": s}
    if path == "/api/people":
        return 200, {"ok": True, **app.people.view()}
    if m := PERSON_PATH.fullmatch(path):
        card = app.people.card(m.group(1))
        if not card:
            return 404, {"ok": False, "error": "no such person"}
        return 200, {"ok": True, "person": card}
    if path == "/api/teamwork":
        return 200, {"ok": True, **teamwork.overview(app)}
    if m := NOW_PATH.fullmatch(path):
        b = app.store.bot(m.group(1))
        if not b:
            return 404, {"ok": False, "error": "no such bot"}
        return 200, {"ok": True, "now": teamwork.status(app, b)}
    return 404, {"ok": False, "error": "not found"}


def _decode(data) -> bytes:
    try:
        return base64.b64decode(str(data or ""), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("a file did not arrive whole; choose it again") from None


def post(app, path: str, b: dict) -> dict:
    action = str(b.get("action") or "")
    if path == "/api/skills":
        lib = app.skills
        if action == "save":
            return {"skill": lib.save(str(b.get("name") or ""), text=str(b.get("text") or ""), by="you")}
        if action == "delete":
            return lib.delete(str(b.get("name") or ""), by="you")
        if action == "pin":
            return {"pinned": lib.pin(str(b.get("bot") or ""), str(b.get("name") or ""), b.get("pinned") is not False)}
        if action == "import":
            files = b.get("files") if isinstance(b.get("files"), list) else []
            items = []
            for f in files:
                if not isinstance(f, dict):
                    continue
                name, raw = str(f.get("path") or ""), _decode(f.get("data"))
                if name.lower().endswith(".zip"):
                    return {"imported": lib.import_zip(raw, by="you")}
                items.append((name, raw))
            return {"imported": lib.import_files(items, by="you")}
        raise ValueError("action must be save, delete, pin or import")
    if path == "/api/people":
        ppl = app.people
        fields = {k: b.get(k) for k in ("name", "aliases", "relationship", "notes", "facts", "remove_facts", "dates",
                                        "remove_dates") if k in b}
        if action == "create":
            p = ppl.create(str(b.get("name") or ""), by="you", aliases=b.get("aliases") or [],
                           relationship=str(b.get("relationship") or ""), notes=str(b.get("notes") or ""))
            if b.get("facts") or b.get("dates"):
                p = ppl.update(p["id"], by="you", facts=b.get("facts") or [], dates=b.get("dates") or [])
            return {"person": p}
        if action == "update":
            return {"person": ppl.update(str(b.get("id") or ""), by="you", **fields)}
        if action == "hide":
            return {"person": ppl.update(str(b.get("id") or ""), by="you", hidden=b.get("hidden") is not False)}
        if action == "merge":
            return {"person": ppl.merge(str(b.get("keep") or ""), str(b.get("other") or ""), by="you")}
        if action == "unmerge":
            return {"person": ppl.unmerge(str(b.get("id") or ""), by="you")}
        raise ValueError("action must be create, update, hide, merge or unmerge")
    if path == "/api/teamwork/handoff":
        return teamwork.handoff(app, str(b.get("item") or ""), str(b.get("to") or ""), note=str(b.get("note") or ""))
    raise LookupError("no such endpoint")
