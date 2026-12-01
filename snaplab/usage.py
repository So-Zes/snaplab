"""API usage for the phone's usage screen: every recorded day, and one period broken down.

The numbers come from Store.record_usage (usage.json and usage/<day>.json). Older days lack some fields
(tokens per use, hours, callers); they are read as missing, never as an error. No model is called here.
"""
from __future__ import annotations

import datetime as dt

FIELDS = ("calls", "input_tokens", "output_tokens", "errors")


def _num(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _counts(b) -> dict:
    """calls / input / output / errors from a bucket; an older bucket may be a bare call count."""
    if isinstance(b, dict):
        return {k: _num(b.get(k)) for k in FIELDS}
    return {"calls": _num(b), "input_tokens": 0, "output_tokens": 0, "errors": 0}


def _add(into: dict, b) -> dict:
    c = _counts(b)
    for k in FIELDS:
        into[k] = into.get(k, 0) + c[k]
    return into


def _day(text) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError:
        return None


def history(store) -> dict:
    """One small row per recorded day (for the day, week and month charts) and the total since the first day."""
    u = store.usage()
    rows = [{"day": d, **_counts(v)} for d, v in sorted(u["days"].items()) if _day(d)]
    detailed = store.usage_detail_days()
    return {"days": rows, "total": _counts(u["total"]), "first_day": rows[0]["day"] if rows else None,
            "detail_since": detailed[0] if detailed else None, "today": dt.date.today().isoformat(),
            "last_call": u.get("last_call")}


def detail(app, start: str, end: str) -> dict:
    """Totals, models, uses, callers (rooms and sessions with their bot), bots (whose turn made the calls; also in a
    group room) and hours for the days start..end."""
    a, b = _day(start), _day(end)
    if not a or not b:
        raise ValueError("from and to must be dates (YYYY-MM-DD)")
    if b < a:
        a, b = b, a
    store = app.store
    u = store.usage()
    total: dict = {}
    models: dict = {}
    sources: dict = {}
    calls_only: set = set()
    callers: dict = {}
    bots: dict = {}
    known: dict = {}            # caller id -> _who(): what it is, looked up once
    hours = [dict.fromkeys(FIELDS, 0) for _ in range(24)]
    days, with_detail = (b - a).days + 1, 0
    # Only the days that have a record are read (2026-12-02: from=0001-01-01&to=9999-12-31 walked every day of the
    # range and held a server thread for minutes); a day without one adds nothing.
    def inside(key) -> bool:
        day = _day(key)
        return bool(day and a <= day <= b)
    recorded = sorted({k for k in [*u["days"], *store.usage_detail_days()] if inside(k)})
    for key in recorded:
        rec = u["days"].get(key) or {}
        if not isinstance(rec, dict):
            rec = {"calls": rec}
        _add(total, rec)
        for name, m in (rec.get("by_model") or {}).items():
            _add(models.setdefault(name, {}), m)
        if isinstance(rec.get("sources"), dict):
            for name, s in rec["sources"].items():
                _add(sources.setdefault(name, {}), s)
        else:                                   # days before tokens per use were kept: calls only
            for name, n in (rec.get("by_source") or {}).items():
                _add(sources.setdefault(name, {}), n)
                calls_only.add(name)
        extra = store.usage_detail(key)
        if extra:
            with_detail += 1
            for hh, c in (extra.get("hours") or {}).items():
                if str(hh).isdigit() and 0 <= int(hh) < 24:
                    _add(hours[int(hh)], c)
            split_by_bot = extra.get("caller_bots") if isinstance(extra.get("caller_bots"), dict) else {}
            for cid, c in (extra.get("callers") or {}).items():
                _add(callers.setdefault(cid, {}), c)
                # by bot: the calls recorded with their bot (each bot of a group room on its own), and the rest by
                # what the caller says (a one-to-one room's bot, a session's bot; days before 2026-12-02 only this)
                rest = _counts(c)
                for bid, n in (split_by_bot.get(cid) or {}).items():
                    _add(bots.setdefault(str(bid), {}), n)
                    for f, v in _counts(n).items():
                        rest[f] -= v
                if rest["calls"] > 0:
                    who = known.setdefault(cid, _who(app, cid))
                    _add(bots.setdefault(who.get("bot") or "", {}), {f: max(v, 0) for f, v in rest.items()})
    for k in FIELDS:
        total.setdefault(k, 0)
    names = {x.get("id"): x.get("name") for x in [*store.former_bots(), *store.archived_bots(), *store.bots()]
             if isinstance(x, dict)}
    return {"from": a.isoformat(), "to": b.isoformat(), "days": days, "days_with_detail": with_detail, "sum": total,
            "models": _ranked(models), "sources": [{**s, "calls_only": s["id"] in calls_only} for s in _ranked(sources)],
            "callers": [{**c, **(known.get(c["id"]) or _who(app, c["id"]))} for c in _ranked(callers)], "hours": hours,
            # "" is the calls whose bot is not known (background work, older group-room days)
            "bots": [{**r, "name": names.get(r["id"]) or ""} for r in _ranked(bots)]}


def _ranked(groups: dict) -> list[dict]:
    rows = [{"id": k, **_counts(v)} for k, v in groups.items()]
    return sorted(rows, key=lambda r: (-(r["input_tokens"] + r["output_tokens"]), -r["calls"], r["id"]))


def _who(app, cid: str) -> dict:
    """What a caller id is, in words the phone can show: a room (and the bot of a one-to-one chat) or a session."""
    store = app.store
    if not cid:
        return {"kind": "other", "name": "", "bot": None}
    if cid.startswith("r-"):
        room = next((r for r in store.rooms(include_deleted=True) if r.get("id") == cid), None)
        if not room:
            return {"kind": "room", "name": cid, "bot": None}
        bots = room.get("bots") or []
        return {"kind": "room", "name": room.get("name") or cid, "bot": bots[0] if room.get("kind") == "dm" and bots else None,
                "group": room.get("kind") == "group"}
    if cid.startswith("s-"):
        s = store.session(cid)
        if not s:
            return {"kind": "session", "name": cid, "bot": None}
        project = store.project(s.get("project") or "") or {}
        starter = s.get("started_by") if s.get("started_by") not in (None, "", "user") else None
        return {"kind": "session", "name": s.get("title") or cid, "project": project.get("name"),
                "bot": s.get("bot") or starter or project.get("bot"), "status": s.get("status")}
    return {"kind": "other", "name": cid, "bot": None}
