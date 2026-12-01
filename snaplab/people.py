"""People cards: what SnapLab knows about each person the user mentions, in one place.

A card (data/people.json) holds a name and aliases, the relationship to the user, facts (preferences such as food
and gifts, contact details the user shared, anything else, each with who added it and when), important dates and
notes. Built on what SnapLab already keeps:

- facts.py: a fact a bot saves from a conversation is also written as a source-backed fact (entity = the person's
  id, sources = the user's messages it came from); a fact the user types on the People screen gets a record of the
  user's words as its source and counts as verified. Facts that bots saved earlier with write_memory(entity=...)
  under the person's name or an alias show on the card too.
- the archive: every version of a card is kept (key person:<id>), so recall finds people; "last interactions" are
  the newest messages that name the person.

Bots look people up (find_person), create and change cards (save_person) and merge duplicates (merge_people); when
the latest message names a person, a compact line about them is put into the bot's context (context.build).
"Forget" hides a card from bots and its records from recall (Archive.search asks hidden_filter); nothing is deleted,
and the user can show it again. Merging keeps the other card as merged_into the first.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import unicodedata

# Markdown tables read badly in a one-line snippet: drop the |---| rows and turn the cell bars into dots (review 2026-12-02).
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$", re.M)


def _plain(text: str) -> str:
    text = _TABLE_RULE.sub("", text)
    text = re.sub(r"\s*\|\s*", " · ", text)
    return re.sub(r"(?:\s*·\s*){2,}", " · ", text).strip(" ·\n")

from .agent import ToolResult
from .store import new_id, now_iso

KINDS = ("preference", "contact", "other")
CONTACT_FIELDS = ("email", "phone", "address", "mobile", "tel", "line", "telegram", "contact", "メール", "電話", "住所",
                  "почта", "телефон", "адрес")
DEFAULTS = {"mention_max": 3}


def norm(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).casefold().strip()


def _clean(text, n: int) -> str:
    return " ".join(str(text or "").split())[:n]


def kind_of(field: str, kind: str = "") -> str:
    if kind in KINDS:
        return kind
    f = norm(field)
    return "contact" if any(c in f for c in CONTACT_FIELDS) else "preference"


def clean_date(value: str) -> str:
    """YYYY-MM-DD or MM-DD when it reads as a date; otherwise the text as given (\"every spring\")."""
    v = _clean(value, 40)
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", v)
    if m:
        try:
            return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return v
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", v)
    if m and 1 <= int(m[1]) <= 12 and 1 <= int(m[2]) <= 31:
        return f"{int(m[1]):02d}-{int(m[2]):02d}"
    return v


class People:
    def __init__(self, app):
        self.app = app
        self.cfg = {**DEFAULTS, **(app.cfg.get("people") or {})}
        self.lock = threading.RLock()

    # ---- storage

    def all(self, *, hidden: bool = True, merged: bool = False) -> list[dict]:
        out = self.app.store.read_json("people.json", [])
        return [p for p in out if (hidden or not p.get("hidden")) and (merged or not p.get("merged_into"))]

    def _save_all(self, people: list[dict]) -> None:
        self.app.store.write_json("people.json", people)

    def get(self, pid: str) -> dict | None:
        return next((p for p in self.app.store.read_json("people.json", []) if p.get("id") == pid), None)

    def names_of(self, p: dict) -> list[str]:
        return [n for n in [p.get("name")] + list(p.get("aliases") or []) if n]

    def resolve(self, ref: str, *, hidden: bool = True) -> dict | None:
        """A card by id, or by its exact name or alias (case and width ignored). A merged card leads to the one it
        was merged into."""
        ref = str(ref or "").strip()
        p = self.get(ref)
        while p and p.get("merged_into"):
            p = self.get(p["merged_into"])
        if p:
            return p if hidden or not p.get("hidden") else None
        r = norm(ref)
        for p in self.all(hidden=hidden):
            if any(norm(n) == r for n in self.names_of(p)):
                return p
        return None

    def find(self, query: str, *, hidden: bool = False, limit: int = 10) -> list[dict]:
        q = norm(query)
        if not q:
            return self.all(hidden=hidden)[:limit] if limit else self.all(hidden=hidden)
        words = [w for w in re.split(r"[\s,、。]+", q) if w]
        scored = []
        for p in self.all(hidden=hidden):
            names = [norm(n) for n in self.names_of(p)]
            hay = " ".join(names + [norm(p.get("relationship")), norm(p.get("notes"))]
                           + [norm(f.get("value")) + " " + norm(f.get("field")) for f in p.get("facts") or []])
            score = 0
            if q in names:
                score += 10
            elif any(q in n or (len(n) >= 2 and n in q) for n in names):
                score += 6
            score += sum(1 for w in words if w in hay)
            if score:
                scored.append((score, p))
        scored.sort(key=lambda x: -x[0])
        out = [p for _, p in scored]
        return out[:limit] if limit else out

    # ---- changes

    def create(self, name: str, *, by: str = "you", aliases=None, relationship: str = "", notes: str = "",
               publish: bool = True) -> dict:
        name = _clean(name, 80)
        if not name:
            raise ValueError("a person needs a name")
        if self.resolve(name):
            raise ValueError(f"there is already a card for {name!r}; change that one (or merge duplicates)")
        p = {"id": new_id("pe"), "name": name, "aliases": self._aliases(aliases, name), "relationship": _clean(relationship, 200),
             "facts": [], "dates": [], "notes": str(notes or "").strip()[:4000], "hidden": False, "merged_into": None,
             "created": now_iso(), "created_by": by, "updated": now_iso(), "updated_by": by}
        with self.lock:
            people = self.app.store.read_json("people.json", [])
            people.append(p)
            self._save_all(people)
        self._snapshot(p, by)
        self.app.act("people", "act.people.added", ref=p["id"], who=self.app.who(by), name=name)
        if publish:
            self.app.bus.publish("people.updated", {})
        return p

    @staticmethod
    def _aliases(aliases, name: str) -> list[str]:
        out = []
        for a in aliases or []:
            a = _clean(a, 80)
            if a and norm(a) != norm(name) and norm(a) not in [norm(x) for x in out]:
                out.append(a)
        return out

    def update(self, pid: str, *, by: str = "you", name=None, aliases=None, add_aliases=None, relationship=None,
               notes=None, add_notes=None, facts=None, remove_facts=None, dates=None, remove_dates=None,
               hidden=None, bot: dict | None = None, room: dict | None = None, publish: bool = True) -> dict:
        """Change a card. facts: [{field, value, kind?}] (a field that exists is replaced; an empty value removes
        it); dates: [{label, date}]; remove_*: ids. bot/room: where a bot's change came from (its sources)."""
        with self.lock:
            people = self.app.store.read_json("people.json", [])
            p = next((x for x in people if x.get("id") == pid), None)
            if not p:
                raise LookupError("no such person")
            if name is not None and _clean(name, 80):
                new = _clean(name, 80)
                other = self.resolve(new)
                if other and other["id"] != p["id"]:
                    raise ValueError(f"there is already a card for {new!r}; merge the two instead")
                if norm(new) != norm(p["name"]):
                    p["aliases"] = self._aliases([p["name"]] + list(p.get("aliases") or []), new)
                p["name"] = new
            if aliases is not None:
                p["aliases"] = self._aliases(aliases, p["name"])
            if add_aliases:
                p["aliases"] = self._aliases(list(p.get("aliases") or []) + list(add_aliases), p["name"])
            if relationship is not None:
                p["relationship"] = _clean(relationship, 200)
            if notes is not None:
                p["notes"] = str(notes or "").strip()[:4000]
            if add_notes:
                p["notes"] = ((p.get("notes") or "").rstrip() + "\n" + str(add_notes).strip()).strip()[:8000]
            gone = set(remove_facts or [])
            p["facts"] = [f for f in p.get("facts") or [] if f.get("id") not in gone]
            new_facts = []
            for f in facts or []:
                if not isinstance(f, dict):
                    raise ValueError("each fact is {field, value}")
                field, value = _clean(f.get("field"), 60), str(f.get("value") or "").strip()[:1000]
                if not field:
                    raise ValueError("a fact needs a field, for example diet or birthday gift ideas")
                old = next((x for x in p["facts"] if norm(x.get("field")) == norm(field)), None)
                if old:
                    p["facts"].remove(old)
                if value:
                    entry = {"id": new_id("pf"), "field": field, "value": value, "kind": kind_of(field, f.get("kind", "")),
                             "by": by, "at": now_iso()}
                    if old:
                        entry["previous"] = old.get("value")
                    p["facts"].append(entry)
                    new_facts.append(entry)
            gone = set(remove_dates or [])
            p["dates"] = [d for d in p.get("dates") or [] if d.get("id") not in gone]
            for d in dates or []:
                if not isinstance(d, dict) or not _clean(d.get("label"), 60) or not _clean(d.get("date"), 40):
                    raise ValueError("each date is {label, date}, for example {\"label\": \"birthday\", \"date\": \"05-02\"}")
                label = _clean(d["label"], 60)
                p["dates"] = [x for x in p["dates"] if norm(x.get("label")) != norm(label)]
                p["dates"].append({"id": new_id("pd"), "label": label, "date": clean_date(d["date"]), "by": by, "at": now_iso()})
            if hidden is not None:
                p["hidden"] = bool(hidden)
            p["updated"], p["updated_by"] = now_iso(), by
            self._save_all(people)
        for entry in new_facts:
            fact = self._fact(p, entry, by, bot, room)
            if fact:
                self._set_fact_id(p["id"], entry["id"], fact)
        p = self.get(p["id"])
        self._snapshot(p, by)
        if hidden is not None:
            self.app.act("people", "act.people.hidden" if hidden else "act.people.shown", ref=p["id"],
                         who=self.app.who(by), name=p["name"])
        self.app.store.event("people.update", actor=by, where=p["id"], data={"facts": len(new_facts)})
        if publish:
            self.app.bus.publish("people.updated", {})
        return p

    def _set_fact_id(self, pid: str, entry_id: str, record_id: str) -> None:
        with self.lock:
            people = self.app.store.read_json("people.json", [])
            for p in people:
                if p.get("id") == pid:
                    for f in p.get("facts") or []:
                        if f.get("id") == entry_id:
                            f["source"] = record_id
            self._save_all(people)

    def _fact(self, p: dict, entry: dict, by: str, bot: dict | None, room: dict | None) -> str | None:
        """The same fact as a source-backed fact (facts.py). A bot's fact cites the user's latest messages in its
        room; a fact the user typed cites a record of the user's words. None when no source can be named."""
        facts = getattr(self.app, "facts", None)
        arc = getattr(self.app, "archive", None)
        if facts is None or arc is None:
            return None
        text = f"{p['name']} - {entry['field']}: {entry['value']}"
        try:
            if bot is None:
                src = arc.add("doc", f"The user wrote on the People screen: {text}", shared=True,
                              title=f"Person {p['name']}", ref=f"#/people/{p['id']}",
                              meta={"source_type": "user", "person": p["id"], "entity": p["id"], "entity_name": p["name"]})
                if not src:
                    return None
                rec = facts.add(bot=None, entity=p["id"], field=entry["field"], text=text, sources=[src["id"]],
                                aliases=self.names_of(p)[:16], status="verified", source_type="user", shared=True)
            else:
                sources = []
                if room and hasattr(arc.index, "latest"):
                    for m in self.app.store.messages(room["id"], 8):
                        if m.get("role") == "user":
                            rec = arc.index.latest(f"msg:{m['id']}")
                            if rec:
                                sources.append(rec["id"])
                if not sources:
                    return None
                rec = facts.add(bot=bot, entity=p["id"], field=entry["field"], text=text, sources=sources[-4:],
                                aliases=self.names_of(p)[:16], status="unverified", source_type="bot")
            return rec["id"] if rec else None
        except (ValueError, LookupError) as e:
            self.app.log(f"person fact not recorded as a fact: {e}")
            return None

    def merge(self, keep_id: str, other_id: str, *, by: str = "you") -> dict:
        """Merge a duplicate into keep: names become aliases, facts and dates join (keep's own win on the same
        field), notes are joined. The other card stays, marked merged_into, and leads to keep."""
        if keep_id == other_id:
            raise ValueError("choose two different people")
        with self.lock:
            people = self.app.store.read_json("people.json", [])
            keep = next((x for x in people if x.get("id") == keep_id), None)
            other = next((x for x in people if x.get("id") == other_id), None)
            if not keep or not other:
                raise LookupError("no such person")
            keep["aliases"] = self._aliases(list(keep.get("aliases") or []) + self.names_of(other), keep["name"])
            have = {norm(f.get("field")) for f in keep.get("facts") or []}
            keep["facts"] = list(keep.get("facts") or []) + [f for f in other.get("facts") or [] if norm(f.get("field")) not in have]
            labels = {norm(d.get("label")) for d in keep.get("dates") or []}
            keep["dates"] = list(keep.get("dates") or []) + [d for d in other.get("dates") or [] if norm(d.get("label")) not in labels]
            if other.get("relationship") and not keep.get("relationship"):
                keep["relationship"] = other["relationship"]
            if other.get("notes"):
                keep["notes"] = ((keep.get("notes") or "") + "\n" + other["notes"]).strip()
            keep["updated"], keep["updated_by"] = now_iso(), by
            other.update(merged_into=keep["id"], updated=now_iso(), updated_by=by)
            self._save_all(people)
        self._snapshot(keep, by)
        self.app.act("people", "act.people.merged", ref=keep["id"], who=self.app.who(by), name=keep["name"],
                     other=other["name"])
        self.app.store.event("people.merge", actor=by, where=keep["id"], data={"merged": other["id"]})
        self.app.bus.publish("people.updated", {})
        return keep

    def unmerge(self, pid: str, *, by: str = "you") -> dict:
        with self.lock:
            people = self.app.store.read_json("people.json", [])
            p = next((x for x in people if x.get("id") == pid), None)
            if not p or not p.get("merged_into"):
                raise LookupError("no such merged person")
            p.update(merged_into=None, updated=now_iso(), updated_by=by)
            self._save_all(people)
        self.app.bus.publish("people.updated", {})
        return p

    # ---- the archive

    def markdown(self, p: dict) -> str:
        lines = [f"# {p['name']}"]
        if p.get("aliases"):
            lines.append("Also called: " + ", ".join(p["aliases"]))
        if p.get("relationship"):
            lines.append("Relationship to the user: " + p["relationship"])
        for f in p.get("facts") or []:
            lines.append(f"- {f['field']}: {f['value']}")
        for d in p.get("dates") or []:
            lines.append(f"- {d['label']}: {d['date']}")
        if p.get("notes"):
            lines.append("Notes: " + p["notes"])
        return "\n".join(lines)

    def _snapshot(self, p: dict, by: str) -> None:
        """Each version of a card goes to the archive. A hidden card's newest version says only that it is hidden,
        so the details leave recall's current view while every earlier version stays in the archive."""
        arc = getattr(self.app, "archive", None)
        if arc is None or not p:
            return
        text = (f"# {p['name']}\n(This person card is hidden: the user asked SnapLab to forget it.)" if p.get("hidden")
                else self.markdown(p))
        try:
            arc.add("memory", text, key=f"person:{p['id']}", shared=True, title=f"Person: {p['name']}",
                    ref=f"#/people/{p['id']}",
                    meta={"source_type": "user" if by in ("you", "user", "") else "bot", "person": p["id"],
                          "entity": p["id"], "entity_name": p["name"], "aliases": list(p.get("aliases") or [])[:16],
                          "method": "person_card", "status": "unverified"})
        except Exception as e:  # noqa: BLE001 - the card is saved; the archive copy is a nicety
            self.app.log(f"person archive: {e!r}")

    def hidden_ids(self) -> set[str]:
        return {p["id"] for p in self.app.store.read_json("people.json", []) if p.get("hidden")}

    def hidden_filter(self, hits: list[dict]) -> list[dict]:
        """Archive.search: records about a hidden person leave recall (they stay in the archive)."""
        gone = self.hidden_ids()
        if not gone:
            return hits
        return [h for h in hits if not ({(h.get("meta") or {}).get("person"), (h.get("meta") or {}).get("entity")} & gone)]

    # ---- views

    def known_facts(self, p: dict, scope=None) -> list[dict]:
        """Facts that bots saved with write_memory(entity=...) under this person's id, name or an alias."""
        arc = getattr(self.app, "archive", None)
        if arc is None:
            return []
        from .archive import Scope
        names = {norm(n) for n in self.names_of(p)} | {p["id"]}
        own = {f.get("source") for f in p.get("facts") or []}
        out, seen = [], set()
        for n in self.names_of(p)[:4]:
            try:
                hits = arc.search(n, scope or Scope(everything=True), kinds=["memory"], limit=24, mode="current")
            except Exception:  # noqa: BLE001
                hits = []
            for h in hits:
                m = h.get("meta") or {}
                if (not m.get("fact") or h["id"] in own or h["id"] in seen
                        or not ({norm(m.get("entity")), norm(m.get("entity_name"))} | {norm(a) for a in m.get("aliases") or []}) & names):
                    continue
                seen.add(h["id"])
                out.append({"id": h["id"], "field": m.get("field"), "text": h.get("text"), "status": m.get("status"),
                            "bot": h.get("bot"), "ts": h.get("ts")})
        return out

    def interactions(self, p: dict, scope=None, limit: int = 5) -> list[dict]:
        """The newest messages that name the person (records in the archive, with links)."""
        arc = getattr(self.app, "archive", None)
        if arc is None:
            return []
        from .archive import Scope, snippet
        names = [n for n in self.names_of(p) if len(norm(n)) >= 2]
        found = {}
        for n in names[:4]:
            try:
                hits = arc.search(n, scope or Scope(everything=True), kinds=["message"], limit=24, mode="all")
            except Exception:  # noqa: BLE001
                hits = []
            for h in hits:
                if any(norm(x) in norm(h.get("text")) for x in names):
                    found[h["id"]] = h
        rows = sorted(found.values(), key=lambda h: str(h.get("ts") or ""), reverse=True)[:limit]
        return [{"id": h["id"], "ts": h.get("ts"), "where": arc.where(h), "place": self._place(h), "ref": h.get("ref"),
                 "who": (h.get("meta") or {}).get("role"), "snippet": snippet(_plain(h.get("text") or ""), [norm(names[0])], 200)}
                for h in rows]

    def _place(self, rec: dict) -> dict:
        """Where a record is, as a kind and a name, so the People screen says it in the user's language ("where" is the
        English line for bots)."""
        st = self.app.store
        if rec.get("room"):
            r = st.room(rec["room"]) or {}
            return {"kind": "group" if r.get("kind") == "group" else "chat", "name": r.get("name") or rec["room"]}
        if rec.get("session"):
            return {"kind": "session", "name": ((st.session(rec["session"]) or {}).get("title") or rec["session"])[:40]}
        if rec.get("project"):
            return {"kind": "project", "name": (st.project(rec["project"]) or {}).get("name", rec["project"])}
        if rec.get("bot"):
            return {"kind": "memory", "name": (st.bot(rec["bot"]) or {}).get("name", "")}
        return {"kind": "other", "name": ""}

    def card(self, ref: str, *, scope=None, hidden: bool = True) -> dict | None:
        p = self.resolve(ref, hidden=hidden)
        if not p:
            return None
        return {**p, "known_facts": self.known_facts(p, scope), "interactions": self.interactions(p, scope)}

    def compact(self, p: dict, *, contact: bool = False) -> str:
        """One line about a person for a bot's context."""
        bits = []
        if p.get("aliases"):
            bits.append("aka " + ", ".join(p["aliases"][:4]))
        if p.get("relationship"):
            bits.append(p["relationship"])
        facts = [f for f in p.get("facts") or [] if contact or f.get("kind") != "contact"]
        bits += [f"{f['field']}: {f['value']}" for f in facts[:8]]
        bits += [f"{d['label']}: {d['date']}" for d in (p.get("dates") or [])[:4]]
        if p.get("notes"):
            bits.append("notes: " + " ".join(p["notes"].split())[:200])
        return f"- {p['name']} ({p['id']})" + (": " + "; ".join(bits) if bits else "")

    def mentioned(self, text: str) -> list[dict]:
        """Cards (not hidden) whose name or alias the text contains."""
        t = norm(text)
        if not t:
            return []
        out = []
        for p in self.all(hidden=False):
            for n in self.names_of(p):
                k = norm(n)
                if len(k) < 2:
                    continue
                if k.isascii():
                    if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", t):
                        out.append(p)
                        break
                elif k in t:
                    out.append(p)
                    break
        return out[: int(self.cfg.get("mention_max") or 0) or None]

    def view(self) -> dict:
        return {"people": self.app.store.read_json("people.json", [])}


def context_block(app, bot: dict, query: str, budget: int) -> str:
    """Compact lines about the people the latest message names (find_person shows a whole card)."""
    ppl = getattr(app, "people", None)
    if ppl is None or budget < 60 or not (query or "").strip():
        return ""
    found = ppl.mentioned(query)
    if not found:
        return ""
    from .context import estimate_tokens
    head = "# People in the latest message (SnapLab's people cards; find_person shows the whole card)"
    lines, used = [], estimate_tokens(head)
    for p in found:
        line = ppl.compact(p)
        cost = estimate_tokens(line) + 1
        if used + cost > budget:
            break
        lines.append(line)
        used += cost
    return head + "\n" + "\n".join(lines) if lines else ""


# ------------------------------------------------------------------ bot tools

def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}
_FACTS = {"type": "array", "items": {"type": "object", "properties": {
    "field": _S, "value": {"type": "string", "description": "empty removes the field"},
    "kind": {"type": "string", "enum": list(KINDS)}}, "required": ["field", "value"]},
    "description": "[{field: \"diet\", value: \"vegetarian\"}, {field: \"email\", value: \"...\", kind: \"contact\"}]"}
PEOPLE_TOOLS = [
    _fn("find_person", "Look up what SnapLab knows about a person (people cards): with person (a name, alias or id) the "
        "whole card with facts, dates, contact details, notes and the last conversations that named them; with query a "
        "list of matching people; with neither, everyone.", {"person": _S, "query": _S}, []),
    _fn("save_person", "Create or change a person's card when the user tells you about someone (who they are to the "
        "user, preferences such as food, allergies or gift ideas, important dates, contact details the user shared). "
        "A field that exists is replaced. forget=true hides the card from bots and recall (nothing is deleted); "
        "forget=false shows it again.",
        {"person": {"type": "string", "description": "name, alias or id; a new name makes a new card"},
         "name": {"type": "string", "description": "rename"}, "aliases": {"type": "array", "items": _S},
         "relationship": _S, "facts": _FACTS,
         "dates": {"type": "array", "items": {"type": "object", "properties": {"label": _S, "date": _S},
                                              "required": ["label", "date"]}},
         "notes": {"type": "string", "description": "added to the card's notes"},
         "forget": {"type": "boolean"}}, ["person"]),
    _fn("merge_people", "Merge two cards of the same person: keep stays, the other's names become aliases and its facts "
        "join. Nothing is deleted.", {"keep": _S, "other": _S}, ["keep", "other"]),
]


class PeopleTools:
    """The people tools of tools.Toolbox (mixed in)."""

    def _people(self):
        ppl = getattr(self.app, "people", None)
        if ppl is None:
            raise ValueError("people cards are not available")
        return ppl

    def t_find_person(self, person: str = "", query: str = "") -> ToolResult:
        ppl = self._people()
        if person:
            card = ppl.card(person, scope=self.scope(), hidden=False)
            if not card:
                near = [p["name"] for p in ppl.find(person, limit=5)]
                return ToolResult(f"No card for {person!r}." + (f" Close matches: {', '.join(near)}." if near else
                                  " save_person makes one."), chip={"detail": "0"})
            card = {k: v for k, v in card.items() if k not in ("hidden",)}
            return ToolResult(json.dumps(card, ensure_ascii=False), chip={"detail": card["name"], "ref": f"#/people/{card['id']}"})
        rows = ppl.find(query, limit=30)
        if not rows:
            return ToolResult("No people cards match." if query else "No people cards yet.", chip={"detail": "0"})
        return ToolResult("\n".join(ppl.compact(p) for p in rows), chip={"detail": f"{len(rows)} people"})

    def t_save_person(self, person: str, name: str = "", aliases=None, relationship=None, facts=None, dates=None,
                      notes: str = "", forget=None) -> ToolResult:
        ppl = self._people()
        if aliases is not None and not isinstance(aliases, list):
            raise ValueError("aliases is a list of names")
        p = ppl.resolve(person)
        new = p is None
        if new:
            if forget:
                raise LookupError(f"no card for {person!r}")
            p = ppl.create(name or person, by=self.bot["name"], aliases=aliases or [], publish=False)
        p = ppl.update(p["id"], by=self.bot["name"], name=name if not new and name else None,
                       add_aliases=aliases if not new else None, relationship=relationship, facts=facts or [],
                       dates=dates or [], add_notes=notes or None, hidden=forget, bot=self.bot, room=self.room)
        return ToolResult(json.dumps({"saved": True, "new": new, "person": p["id"], "card": ppl.compact(p, contact=True),
                                      "hidden": bool(p.get("hidden"))}, ensure_ascii=False),
                          chip={"detail": p["name"], "ref": f"#/people/{p['id']}"})

    def t_merge_people(self, keep: str, other: str) -> ToolResult:
        ppl = self._people()
        a, b = ppl.resolve(keep), ppl.resolve(other)
        if not a or not b:
            raise LookupError("no such person; find_person lists the cards")
        p = ppl.merge(a["id"], b["id"], by=self.bot["name"])
        return ToolResult(json.dumps({"merged": True, "kept": p["id"], "card": ppl.compact(p)}, ensure_ascii=False),
                          chip={"detail": f"{b['name']} → {p['name']}", "ref": f"#/people/{p['id']}"})
