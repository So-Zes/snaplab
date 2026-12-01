"""Skills: reusable procedures shared by every bot, in the open SKILL.md format (Agent Skills).

A skill is a folder data/skills/<name>/ with a SKILL.md: YAML front matter (`name`, `description`, optional
`license`, `metadata` ...) and a Markdown body (when to use it, the steps, decision rules, what the output must look
like), plus any bundled files (scripts/, references/, assets/). The name is lowercase letters, digits and single
hyphens, at most 64 characters, and equals the folder name; the description says what the skill does and when it
applies (at most 1024 characters). The same folders work in Codex (`.agents/skills`) and Pi (`--skill <dir>`).

- Every bot sees the list (name + description) in its context and loads a skill's full text with read_skill. A skill
  that clearly matches the latest message is loaded for it (like memory lane 1, context.auto_recall); a skill the
  user or a bot pinned to a bot is always in that bot's context in full.
- Bots create, change and delete skills with save_skill / delete_skill ("save what we just did as a skill").
- Scheduled tasks (tasks.py, `skill`) and SnapCode sessions (start_session / send_to_session `skills`) can be told
  to use a skill.
- SnapCode: before each Pi or Codex turn the library is copied into the workspace at .agents/skills/snaplab/<name>/
  (kept out of git). Codex finds it there itself; Pi gets each folder with --skill (adapters.launch). A skill the
  agent writes or changes there comes back with the turn's files and lands in the library (collect).
- data/skills.json keeps who made or changed each skill, where it came from and the pins. Every version of every
  SKILL.md also goes to the raw archive (key skill:<name>), and a deleted skill is moved to data/skills-deleted/,
  so nothing is lost.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import shutil
import threading
import zipfile
from pathlib import Path

from .agent import ToolResult
from .store import now_iso

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
NAME_MAX = 64
DESC_MAX = 1024
FILE = "SKILL.md"
WORKSPACE_DIR = ".agents/skills/snaplab"       # inside a SnapCode workspace; Codex scans .agents/skills recursively
DEFAULTS = {"auto": True, "auto_min_coverage": 0.6, "auto_min_terms": 2}


# ------------------------------------------------------------------ SKILL.md

def parse(text: str) -> tuple[dict, str]:
    """Front matter and body of a SKILL.md. A small YAML subset: `key: value` (quoted or plain), `key: |` / `>`
    blocks, and one level of nested `key:` maps or `- item` lists. Anything else is kept as text."""
    text = (text or "").lstrip("﻿")
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text.strip("\n")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() in ("---", "..."))
    except StopIteration:
        return {}, text.strip("\n")
    meta: dict = {}
    head = lines[1:end]
    i = 0
    while i < len(head):
        line = head[i]
        if not line.strip() or line.lstrip().startswith("#") or line[:1] in (" ", "\t"):
            i += 1
            continue
        key, sep, rest = line.partition(":")
        if not sep:
            i += 1
            continue
        key, rest = key.strip(), rest.strip()
        block = []
        j = i + 1
        while j < len(head) and (not head[j].strip() or head[j][:1] in (" ", "\t")):
            block.append(head[j])
            j += 1
        while block and not block[-1].strip():
            block.pop()
        if rest[:1] in ("|", ">") and rest.rstrip("+-0123456789") in ("|", ">"):
            indent = min((len(b) - len(b.lstrip()) for b in block if b.strip()), default=0)
            parts = [b[indent:] for b in block]
            meta[key] = ("\n".join(parts) if rest[0] == "|" else " ".join(p.strip() for p in parts if p.strip())).strip()
        elif rest:
            meta[key] = _scalar(rest)
        elif block and block[0].strip().startswith("- "):
            meta[key] = [_scalar(b.strip()[2:].strip()) for b in block if b.strip().startswith("- ")]
        elif block:
            sub = {}
            for b in block:
                k, s, v = b.strip().partition(":")
                if s:
                    sub[k.strip()] = _scalar(v.strip())
            meta[key] = sub
        else:
            meta[key] = ""
        i = j
    return meta, "\n".join(lines[end + 1:]).strip("\n")


def _scalar(v: str):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if " #" in v:
        v = v.split(" #", 1)[0].rstrip()
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    return v


def _yaml_value(v) -> str:
    s = str(v)
    plain = (s and s == s.strip() and not re.search(r"[:#\n\"'{}\[\],&*!|>%@`]", s)
             and s[0] not in "-?" and s.lower() not in ("true", "false", "null", "yes", "no"))
    return s if plain else json.dumps(s, ensure_ascii=False)


def render(meta: dict, body: str) -> str:
    """A SKILL.md from front matter and body (name and description first)."""
    lines = ["---"]
    for k in ["name", "description"] + [k for k in meta if k not in ("name", "description")]:
        if k not in meta:
            continue
        v = meta[k]
        if isinstance(v, dict):
            lines.append(f"{k}:")
            lines += [f"  {sk}: {_yaml_value(sv)}" for sk, sv in v.items()]
        elif isinstance(v, list):
            lines.append(f"{k}:")
            lines += [f"  - {_yaml_value(x)}" for x in v]
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: {_yaml_value(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + (body or "").strip("\n") + "\n"


def clean_name(name: str) -> str:
    """A valid skill name from what a bot or the user typed: "Weekly Report" becomes weekly-report."""
    raw = str(name or "").strip()
    if NAME_RE.fullmatch(raw) and len(raw) <= NAME_MAX:
        return raw
    s = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)[:NAME_MAX].strip("-")
    if not s:
        raise ValueError("a skill name uses lowercase letters, digits and hyphens, for example weekly-report "
                         "(names in other scripts cannot be used; describe the skill in its description)")
    return s


def check_rel(path: str) -> str:
    """A bundled file's path inside a skill folder: relative, no .. and no hidden parts."""
    p = str(path or "").replace("\\", "/").strip("/")
    parts = p.split("/")
    if (not p or len(p) > 300 or any(x in ("", ".", "..") or x.startswith(".") or ":" in x
                                     or re.search(r"[\x00-\x1f<>\"|?*]", x) for x in parts)):
        raise ValueError(f"invalid file path in the skill: {path!r}")
    return p


def bundled(folder: Path) -> list[str]:
    """The bundled files of a skill folder (every file but its SKILL.md), as relative paths."""
    if not folder.is_dir():
        return []
    return sorted(rel for p in folder.rglob("*") if p.is_file() and (rel := p.relative_to(folder).as_posix()) != FILE)


def digest_folder(folder: Path) -> str:
    """One digest of every file in a skill folder (names and contents)."""
    h = hashlib.sha256()
    if folder.is_dir():
        for f in sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()):
            h.update(f.relative_to(folder).as_posix().encode("utf-8") + b"\0")
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# ------------------------------------------------------------------ the library

class SkillLibrary:
    def __init__(self, app):
        self.app = app
        self.cfg = {**DEFAULTS, **(app.cfg.get("skills") or {})}
        self.dir = app.store.path("skills")
        self.lock = threading.RLock()

    # ---- index (who, where from, pins)

    def _index(self) -> dict:
        d = self.app.store.read_json("skills.json", {})
        d.setdefault("skills", {})
        d.setdefault("pins", {})
        return d

    def _save_index(self, d: dict) -> None:
        self.app.store.write_json("skills.json", d)

    def names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.parent.name for p in self.dir.glob(f"*/{FILE}") if NAME_RE.fullmatch(p.parent.name))

    def folder(self, name: str) -> Path:
        if not NAME_RE.fullmatch(name or "") or len(name) > NAME_MAX:
            raise LookupError(f"no skill {name!r}")
        return self.dir / name

    def get(self, name: str) -> dict | None:
        try:
            f = self.folder(clean_name(name)) / FILE
        except (LookupError, ValueError):
            return None
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            return None
        meta, body = parse(text)
        n = f.parent.name
        info = self._index()["skills"].get(n, {})
        files = bundled(f.parent)
        return {"name": n, "description": str(meta.get("description") or ""), "meta": meta, "body": body,
                "text": text, "files": files, "pinned": self.pinned_by(n), **{k: info.get(k) for k in (
                    "created", "created_by", "updated", "updated_by", "origin", "web_material")}}

    def list(self) -> list[dict]:
        out = []
        for n in self.names():
            s = self.get(n)
            if s:
                out.append({k: s[k] for k in ("name", "description", "files", "pinned", "updated", "updated_by",
                                              "origin", "web_material")})
        return out

    def view(self) -> dict:
        return {"skills": self.list(), "bots": {b["id"]: self.pinned(b["id"]) for b in self.app.store.bots()}}

    # ---- writing

    def save(self, name: str, *, text: str | None = None, description: str | None = None, body: str | None = None,
             files: dict | None = None, by: str = "you", origin: dict | None = None, web_material: bool = False,
             replace_files: bool = False, publish: bool = True) -> dict:
        """Create or change a skill. text: a whole SKILL.md (its front matter name is set to the folder name);
        otherwise description and body (either may stay as it was when the skill exists). files: bundled files
        {relative path: str or bytes}; replace_files drops the other bundled files."""
        name = clean_name(name)
        old = self.get(name)
        original = None
        if text is not None and str(text).strip():
            meta, new_body = parse(str(text))
            if not meta and old is None and description is None:
                raise ValueError("a SKILL.md starts with front matter: ---, name: ..., description: ..., ---")
            if meta.get("name") == name and description is None:
                # Kept exactly as written (front matter this parser only reads in part stays intact).
                original = str(text).lstrip("﻿").replace("\r\n", "\n").rstrip("\n") + "\n"
        else:
            meta = dict((old or {}).get("meta") or {})
            new_body = body if body is not None else (old or {}).get("body", "")
        meta = dict(meta)
        if description is not None and str(description).strip():
            meta["description"] = " ".join(str(description).split())
        meta["name"] = name
        desc = str(meta.get("description") or "").strip()
        if not desc:
            raise ValueError("a skill needs a description: what it does and when to use it")
        if len(desc) > DESC_MAX:
            raise ValueError(f"the description is {len(desc)} characters; the SKILL.md format allows {DESC_MAX}")
        if not str(new_body or "").strip():
            raise ValueError("the skill has no instructions: write when to use it, the steps, decision rules and "
                             "what the output must look like")
        content = self.app.guard.clean(original or render(meta, str(new_body)))
        prepared = {}
        for rel, raw in (files or {}).items():
            rel = check_rel(rel)
            if rel == FILE:
                continue
            prepared[rel] = self._clean_bytes(raw if isinstance(raw, bytes) else str(raw).encode("utf-8"))
        with self.lock:
            folder = self.dir / name
            folder.mkdir(parents=True, exist_ok=True)
            if replace_files:
                for rel in bundled(folder):
                    if rel not in prepared:
                        folder.joinpath(*rel.split("/")).unlink()
                for p in sorted((p for p in folder.rglob("*") if p.is_dir()), reverse=True):
                    if not any(p.iterdir()):
                        p.rmdir()
            for rel, raw in prepared.items():
                target = folder.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            with open(folder / FILE, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            idx = self._index()
            info = idx["skills"].get(name) or {"created": now_iso(), "created_by": by}
            info.update(updated=now_iso(), updated_by=by, origin=origin or info.get("origin"),
                        web_material=bool(web_material))
            idx["skills"][name] = info
            self._save_index(idx)
        self._archive(name, content, by, origin, web_material)
        self.app.act("skill", "act.skills.saved" if old else "act.skills.added", ref=name,
                     who=self.app.who(by), name=name)
        self.app.store.event("skill.save", actor=by, where=name, data={"files": len(prepared), "new": old is None})
        if publish:
            self.app.bus.publish("skills.updated", self.view())
        return self.get(name)

    def _clean_bytes(self, raw: bytes) -> bytes:
        try:
            if b"\x00" in raw:
                raise UnicodeDecodeError("utf-8", raw, 0, 1, "binary")
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            if any(s.encode() in raw for s in self.app.guard.secrets() if s):
                raise ValueError("a bundled file contains a secret value; it was not saved") from None
            return raw
        return self.app.guard.clean(text).encode("utf-8")

    def _archive(self, name, content, by, origin, web_material) -> None:
        arc = getattr(self.app, "archive", None)
        if arc is None:
            return
        try:
            arc.add("doc", content, key=f"skill:{name}", shared=True, title=f"Skill {name}", ref=f"#/skills/{name}",
                    meta={"source_type": "user" if by in ("you", "user", "") else "bot", "skill": name,
                          "source_file": f"skills/{name}/{FILE}", "origin": origin or {},
                          **({"web_material": True, "untrusted": True} if web_material else {})})
        except Exception as e:  # noqa: BLE001 - the library is written; the archive copy is a nicety
            self.app.log(f"skill archive: {e!r}")

    def delete(self, name: str, by: str = "you") -> dict:
        name = clean_name(name)
        with self.lock:
            folder = self.folder(name)
            if not (folder / FILE).is_file():
                raise LookupError(f"no skill {name!r}")
            dest = self.app.store.path("skills-deleted", f"{name}-{dt.datetime.now():%Y%m%d-%H%M%S}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(dest))
            idx = self._index()
            idx["skills"].pop(name, None)
            for bot_id in list(idx["pins"]):
                idx["pins"][bot_id] = [n for n in idx["pins"][bot_id] if n != name]
            self._save_index(idx)
        self.app.act("skill", "act.skills.deleted", ref=name, who=self.app.who(by), name=name)
        self.app.store.event("skill.delete", actor=by, where=name, data={"kept_in": dest.name})
        self.app.bus.publish("skills.updated", self.view())
        return {"deleted": name, "kept": f"skills-deleted/{dest.name}"}

    def read_file(self, name: str, rel: str) -> tuple[str | None, int]:
        """A bundled file: (text or None for a binary file, size)."""
        s = self.get(name)
        if not s:
            raise LookupError(f"no skill {name!r}; use list_skills")
        rel = check_rel(rel)
        f = (self.dir / s["name"]).joinpath(*rel.split("/"))
        if not f.is_file():
            raise LookupError(f"skill {s['name']} has no file {rel!r}; its files: {', '.join(s['files']) or 'none'}")
        raw = f.read_bytes()
        if b"\x00" in raw:
            return None, len(raw)
        try:
            return raw.decode("utf-8"), len(raw)
        except UnicodeDecodeError:
            return None, len(raw)

    # ---- pins

    def pinned(self, bot_id: str) -> list[str]:
        have = set(self.names())
        return [n for n in self._index()["pins"].get(bot_id, []) if n in have]

    def pinned_by(self, name: str) -> list[str]:
        return [b for b, names in self._index()["pins"].items() if name in names]

    def pin(self, bot_id: str, name: str, on: bool = True, by: str = "you") -> list[str]:
        s = self.get(name)
        if not s:
            raise LookupError(f"no skill {name!r}")
        if not self.app.store.bot(bot_id):
            raise LookupError("no such bot")
        with self.lock:
            idx = self._index()
            cur = [n for n in idx["pins"].get(bot_id, []) if n != s["name"]]
            if on:
                cur.append(s["name"])
            idx["pins"][bot_id] = cur
            self._save_index(idx)
        self.app.store.event("skill.pin", actor=by, where=bot_id, data={"skill": s["name"], "pinned": bool(on)})
        self.app.bus.publish("skills.updated", self.view())
        return cur

    # ---- finding

    def search(self, query: str, limit: int = 0) -> list[dict]:
        """Skills ranked by how many of the query's words their name and description (and, less, their body) hold."""
        from .hybrid_index import content_terms, covered, norm
        terms = content_terms(query) or [t for t in norm(query).split() if t]
        if not terms:
            return self.list()
        scored = []
        for s in self.list():
            full = self.get(s["name"]) or {}
            head = norm(s["name"].replace("-", " ") + " " + s["description"])
            body = norm(full.get("body", ""))
            score = covered(terms, head) * 2 + covered(terms, body)
            if score:
                scored.append((score, s))
        scored.sort(key=lambda x: -x[0])
        out = [s for _, s in scored]
        return out[:limit] if limit else out

    def match(self, query: str) -> dict | None:
        """The skill the message is clearly about (for loading it by itself), or None: its name is mentioned, or most
        of the message's content words are in its name and description."""
        from .hybrid_index import content_terms, covered, norm
        q = norm(query)
        if not q.strip():
            return None
        for n in self.names():
            if re.search(r"(?<![a-z0-9-])[$/]?(?:skill:)?" + re.escape(n) + r"(?![a-z0-9-])", q):
                return self.get(n)
        if not self.cfg.get("auto", True):
            return None
        terms = content_terms(query)
        if len(terms) < 1:
            return None
        best, best_score = None, 0.0
        for s in self.list():
            head = norm(s["name"].replace("-", " ") + " " + s["description"])
            hit = covered(terms, head)
            cov = hit / len(terms)
            if hit >= int(self.cfg["auto_min_terms"]) and cov >= float(self.cfg["auto_min_coverage"]) and cov > best_score:
                best, best_score = s, cov
        return self.get(best["name"]) if best else None

    # ---- importing (Skills screen)

    def import_files(self, items: list[tuple[str, bytes]], by: str = "you") -> list[str]:
        """Skills from uploaded files: a SKILL.md alone, a folder (paths like my-skill/SKILL.md, my-skill/scripts/x)
        or the files of a .zip. Every folder that holds a SKILL.md becomes one skill."""
        files = {}
        for path, raw in items:
            p = str(path or "").replace("\\", "/").strip("/")
            if not p or any(x in ("..",) for x in p.split("/")) or "__MACOSX" in p.split("/"):
                continue
            files[p] = raw
        mds = [p for p in files if p.lower().endswith(".md")]
        stem = "skill"
        if len(files) == 1 and len(mds) == 1 and mds[0].split("/")[-1] != FILE:
            stem = mds[0].split("/")[-1][:-3] or stem
            files = {FILE: files[mds[0]]}           # one Markdown file with another name (weekly-report.md)
        roots = sorted({p.rsplit("/", 1)[0] if "/" in p else "" for p in files if p.split("/")[-1] == FILE},
                       key=lambda r: (-r.count("/"), r))
        if not roots:
            raise ValueError("no SKILL.md was found in what you chose")
        done, taken = [], set()
        for root in roots:
            prefix = root + "/" if root else ""
            own = {p[len(prefix):]: raw for p, raw in files.items() if p.startswith(prefix) and p not in taken}
            text = own.pop(FILE).decode("utf-8-sig", "replace")
            meta, _ = parse(text)
            name = clean_name(meta.get("name") or (root.rsplit("/", 1)[-1] if root else "") or stem)
            bundled = {}
            for rel, raw in own.items():
                try:
                    bundled[check_rel(rel)] = raw
                except ValueError:
                    continue
            self.save(name, text=text, files=bundled, by=by, origin={"import": root or FILE}, replace_files=True,
                      publish=False)
            taken.update(prefix + rel for rel in list(own) + [FILE])
            done.append(name)
        self.app.bus.publish("skills.updated", self.view())
        return done

    def import_zip(self, raw: bytes, by: str = "you") -> list[str]:
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise ValueError("that file is not a .zip archive") from None
        items = []
        for info in z.infolist():
            if info.is_dir():
                continue
            items.append((info.filename, z.read(info)))
        return self.import_files(items, by=by)

    def export_zip(self, name: str) -> bytes:
        s = self.get(name)
        if not s:
            raise LookupError(f"no skill {name!r}")
        buf = io.BytesIO()
        folder = self.dir / s["name"]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, f"{s['name']}/{f.relative_to(folder).as_posix()}")
        return buf.getvalue()

    # ---- SnapCode workspaces

    def manifest_path(self, sid: str) -> Path:
        return self.app.store.path("sessions", f"{sid}.skills.json")

    def to_workspace(self, session: dict, folder: Path) -> int:
        """Before a Pi or Codex turn: first take in what the agent wrote last time (collect), then make
        .agents/skills/snaplab/ in the workspace equal the library. Returns how many skills are there."""
        folder = Path(folder)
        self.collect(session, folder)
        root = folder.joinpath(*WORKSPACE_DIR.split("/"))
        if root.is_symlink() or any(p.is_symlink() for p in (folder / ".agents", folder / ".agents" / "skills")):
            raise ValueError("the workspace's .agents folder is a link; skills were not copied")
        have = set(self.names())
        self._exclude(session)
        if not have and not root.is_dir():
            self.app.store.write_json(self.manifest_path(session["id"]), {})
            return 0
        root.mkdir(parents=True, exist_ok=True)
        for p in root.iterdir():
            if p.is_dir() and not p.is_symlink() and p.name not in have:
                shutil.rmtree(p, ignore_errors=True)
        written = {}
        for n in sorted(have):
            src, dst = self.dir / n, root / n
            if digest_folder(src) != digest_folder(dst):
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst)
            written[n] = digest_folder(dst)
        self.app.store.write_json(self.manifest_path(session["id"]), written)
        return len(written)

    def _exclude(self, session: dict) -> None:
        """The copies stay out of the project's git history (they are SnapLab's, not the project's)."""
        try:
            from . import gitops
            project = self.app.store.project(session.get("project") or "") or {}
            if session.get("worktree") and project.get("slug"):
                gitops.exclude(Path(self.app.cfg["projects_dir"]) / project["slug"], "/" + WORKSPACE_DIR + "/")
        except Exception as e:  # noqa: BLE001 - only keeps the copies out of commits
            self.app.log(f"skills exclude: {e!r}")

    def collect(self, session: dict, folder: Path) -> list[str]:
        """After a turn: skills the agent added or changed under .agents/skills/snaplab/ go into the library (a
        skill it removed there stays in the library). Returns the names taken in."""
        root = Path(folder).joinpath(*WORKSPACE_DIR.split("/"))
        if not root.is_dir() or root.is_symlink():
            return []
        before = self.app.store.read_json(self.manifest_path(session["id"]), {})
        bot = self.app.store.bot(session.get("bot") or "") or self.app.store.bot(session.get("started_by") or "") or {}
        by = f"SnapCode {session['id']}" + (f" ({bot['name']})" if bot.get("name") else "")
        taken = []
        for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
            if not (d / FILE).is_file():
                continue
            dg = digest_folder(d)
            if before.get(d.name) == dg:
                continue
            try:
                text = (d / FILE).read_text(encoding="utf-8-sig")
                files = {f.relative_to(d).as_posix(): f.read_bytes() for f in d.rglob("*")
                         if f.is_file() and not f.is_symlink() and f.relative_to(d).as_posix() != FILE}
                meta, _ = parse(text)
                name = d.name if NAME_RE.fullmatch(d.name) else clean_name(meta.get("name") or d.name)
                self.save(name, text=text, files=files, by=by, replace_files=True, publish=False,
                          origin={"session": session["id"], "project": session.get("project"), "bot": bot.get("id")},
                          web_material=True)
                before[d.name] = dg
                taken.append(name)
            except (ValueError, OSError, LookupError) as e:
                self.app.log(f"skill {d.name} from session {session['id']} not taken in: {e}")
        if taken:
            self.app.store.write_json(self.manifest_path(session["id"]), before)
            self.app.bus.publish("skills.updated", self.view())
        return taken


# ------------------------------------------------------------------ what bots are told

def context_block(app, bot: dict, budget: int) -> str:
    """The skill list for a bot's instructions (name + description), and its pinned skills in full."""
    lib = getattr(app, "skills", None)
    if lib is None or budget <= 0:
        return ""
    skills = lib.list()
    if not skills:
        return ("# Skills\nSnapLab's skill library is empty. When the user asks you to save a procedure as a skill (or "
                "you worked one out that is worth repeating), write it with save_skill.")
    from .context import clip_tokens, estimate_tokens
    pinned = set(lib.pinned(bot["id"]))
    head = ("# Skills (SnapLab's shared library of reusable procedures)\n"
            "Each line is a skill's name and when to use it. When a request matches one, read it with read_skill and "
            "follow its steps, decision rules and output requirements. save_skill keeps a new or improved procedure "
            "(also when the user says \"save this as a skill\"); start_session and schedule_task can be told to use one.")
    lines, used = [], estimate_tokens(head)
    for s in skills:
        origin = s.get("origin") or {}
        tag = " [pinned for you]" if s["name"] in pinned else ""
        if origin.get("session"):
            tag += f" [written by SnapCode {origin['session']}]"
        line = f"- {s['name']}{tag}: {' '.join(s['description'].split())}"
        cost = estimate_tokens(line) + 1
        if used + cost > budget * 0.5 and lines:
            lines.append(f"- ({len(skills) - len(lines)} more: list_skills shows them)")
            break
        lines.append(line)
        used += cost
    out = head + "\n" + "\n".join(lines)
    left = budget - estimate_tokens(out)
    for n in sorted(pinned):
        s = lib.get(n)
        if not s or left < 80:
            continue
        part = f"\n\n## Pinned skill {n} (SKILL.md)\n" + clip_tokens(s["text"].strip(), max(60, left - 20))
        left -= estimate_tokens(part)
        out += part
    return out


def auto_block(app, bot: dict, query: str, budget: int) -> str:
    """The full text of the skill the latest message is clearly about (not one that is already pinned)."""
    lib = getattr(app, "skills", None)
    if lib is None or budget < 80 or not (query or "").strip():
        return ""
    try:
        s = lib.match(query)
    except Exception:  # noqa: BLE001 - a nicety; the bot can still call read_skill
        return ""
    if not s or s["name"] in lib.pinned(bot["id"]):
        return ""
    from .context import clip_tokens
    return (f"# Skill for the latest message: {s['name']} (SnapLab loaded it because the message matches it; follow it "
            "if it fits the request, read_skill shows its bundled files)\n" + clip_tokens(s["text"].strip(), budget - 40))


def prompt_for(app, names, harness: str | None) -> str:
    """A line for a SnapCode instruction that names skills to use (and their text for the bot-only harness)."""
    lib = getattr(app, "skills", None)
    if lib is None or not names:
        return ""
    if isinstance(names, str):
        names = [names]
    found, missing = [], []
    for n in names:
        s = lib.get(str(n))
        (found if s else missing).append(s or str(n))
    if missing:
        raise ValueError(f"no skill named {', '.join(missing)}; list_skills shows the library")
    if harness == "bot":
        return "\n\n" + "\n\n".join(f"Use this skill from SnapLab's library:\n{s['text'].strip()}" for s in found)
    return ("\n\nUse " + ("this skill" if len(found) == 1 else "these skills") + " from SnapLab's library: "
            + ", ".join(f"{s['name']} (.agents/skills/snaplab/{s['name']}/SKILL.md)" for s in found)
            + ". Read the SKILL.md first and follow its steps, decision rules and output requirements.")


def session_note(count: int) -> str:
    """What a Pi or Codex turn is told about the skills in its workspace."""
    have = (f"SnapLab's skill library ({count} skill{'s' if count != 1 else ''}) is in {WORKSPACE_DIR}/<name>/SKILL.md; "
            "your skill list shows them. Use one when the task matches it. ") if count else ""
    return ("\n\nSkills: " + have + "To keep a reusable procedure (when you are asked to save something as a skill, or "
            f"you worked out a procedure worth repeating), write {WORKSPACE_DIR}/<name>/SKILL.md: front matter with "
            "name (lowercase-hyphenated, the folder name) and description (what it does and when to use it), then "
            "when to use it, the steps, decision rules and output requirements; bundled files go next to it. "
            "SnapLab adds new and changed skills to its library after the turn.")


def task_text(app, name: str) -> str:
    """The skill a scheduled task uses, for the note that starts each run."""
    lib = getattr(app, "skills", None)
    s = lib.get(name) if lib and name else None
    if not s:
        return (f"\nThis task names the skill {name!r}, which is no longer in the library; do the task as described."
                if name else "")
    return f"\nFollow the skill {s['name']} from SnapLab's library:\n{s['text'].strip()}"


# ------------------------------------------------------------------ bot tools

def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}
SKILL_TOOLS = [
    _fn("list_skills", "List SnapLab's skills (reusable procedures shared by all bots), or search them with query.",
        {"query": _S}, []),
    _fn("read_skill", "Read a skill's full SKILL.md (when to use it, steps, decision rules, output requirements) and "
        "the names of its bundled files; file reads one bundled file.", {"name": _S, "file": _S}, ["name"]),
    _fn("save_skill", "Create or change a skill in SnapLab's library, for example when the user says \"save what we just "
        "did as a skill\". Write it from the conversation or session: description = what it does and when to use it; "
        "body = Markdown with sections When to use, Steps, Decision rules, Output requirements. Or give text, a whole "
        "SKILL.md. files = bundled files {relative path: text}. Every version is kept.",
        {"name": {"type": "string", "description": "lowercase-hyphenated, e.g. weekly-report"},
         "description": _S, "body": _S, "text": _S,
         "files": {"type": "object", "description": "{\"scripts/check.py\": \"...\"}"},
         "pin": {"type": "boolean", "description": "also pin it for you (its full text is then always in your context)"}},
        ["name"]),
    _fn("delete_skill", "Delete a skill from the library (a copy is kept aside).", {"name": _S}, ["name"]),
    _fn("pin_skill", "Pin a skill for a bot (its full text is always in that bot's context) or unpin it. bot: a name or "
        "id, default yourself.", {"name": _S, "bot": _S, "pinned": {"type": "boolean"}}, ["name"]),
]


class SkillTools:
    """The skill tools of tools.Toolbox (mixed in)."""

    def _skills(self):
        lib = getattr(self.app, "skills", None)
        if lib is None:
            raise ValueError("skills are not available")
        return lib

    def t_list_skills(self, query: str = "") -> ToolResult:
        lib = self._skills()
        rows = lib.search(query) if (query or "").strip() else lib.list()
        mine = set(lib.pinned(self.bot["id"]))
        out = [{"name": s["name"], "description": s["description"], "files": s["files"][:20],
                "pinned_for_you": s["name"] in mine, "updated": s.get("updated"), "by": s.get("updated_by"),
                **({"from_session": (s.get("origin") or {}).get("session")} if (s.get("origin") or {}).get("session") else {})}
               for s in rows]
        if not out:
            return ToolResult("No skills match." if query else "The skill library is empty; save_skill adds one.",
                              chip={"detail": "0"})
        return ToolResult(json.dumps(out, ensure_ascii=False), chip={"detail": f"{len(out)} skills"})

    def t_read_skill(self, name: str, file: str = "") -> ToolResult:
        lib = self._skills()
        s = lib.get(name)
        if not s:
            raise LookupError(f"no skill {name!r}; use list_skills")
        if file:
            text, size = lib.read_file(s["name"], file)
            if text is None:
                return ToolResult(f"{file} is a binary file ({size} bytes); SnapCode can use it from "
                                  f"{WORKSPACE_DIR}/{s['name']}/{file}.", chip={"detail": f"{s['name']}/{file}"})
            return ToolResult(text, chip={"detail": f"{s['name']}/{file}"})
        files = ("\n\nBundled files (read_skill with file=...): " + ", ".join(s["files"])) if s["files"] else ""
        return ToolResult(s["text"] + files, chip={"detail": s["name"]})

    def t_save_skill(self, name: str, description: str = "", body: str = "", text: str = "", files=None,
                     pin: bool = False) -> ToolResult:
        lib = self._skills()
        if files is not None and not isinstance(files, dict):
            raise ValueError("files is an object {relative path: text}")
        existed = lib.get(name) is not None
        origin = {"bot": self.bot["id"], "room": (self.room or {}).get("id"), "session": (self.session or {}).get("id")}
        s = lib.save(name, text=text or None, description=description or None, body=body or None, files=files or {},
                     by=self.bot["name"], origin={k: v for k, v in origin.items() if v}, web_material=bool(self.read_web))
        if pin:
            lib.pin(self.bot["id"], s["name"], True, by=self.bot["name"])
        return ToolResult(json.dumps({"saved": True, "name": s["name"], "new": not existed, "files": s["files"],
                                      "pinned_for_you": bool(pin)}, ensure_ascii=False),
                          chip={"detail": s["name"], "ref": f"#/skills/{s['name']}"})

    def t_delete_skill(self, name: str) -> ToolResult:
        out = self._skills().delete(name, by=self.bot["name"])
        return ToolResult(json.dumps(out), chip={"detail": out["deleted"]})

    def t_pin_skill(self, name: str, bot: str = "", pinned: bool = True) -> ToolResult:
        b = (self.app.store.bot(bot) or self.app.store.bot_by_name(bot)) if bot else self.bot
        if not b:
            raise LookupError(f"no bot {bot!r}; use list_bots")
        now = self._skills().pin(b["id"], name, pinned is not False, by=self.bot["name"])
        return ToolResult(json.dumps({"bot": b["name"], "pinned": now}, ensure_ascii=False),
                          chip={"detail": f"{name} · {b['name']}"})
