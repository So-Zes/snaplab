"""Plain git operations that SnapLab runs itself (outside any sandbox; no model output is executed here).

- Every project folder is a git repository (branch "main") with BRIEF.md, AGENTS.md and a .gitignore.
- Every session works in its own worktree <project>/.worktrees/<session> on branch snaplab/<session>,
  so the project's main folder stays clean while agents work.
- After each turn SnapLab commits the worktree's changes (the sandbox keeps .git read-only for the agent)
  and measures the change against the session's starting commit (git diff --stat / --numstat).
- A finished session's files leave its worktree after some days and come back from its branch when they are needed
  (workspace_tidy.py).
- "Merge" brings a session's branch into main with a merge commit; on conflicts the merge is aborted.

Commits are made as "SnapLab <snaplab@localhost>" (set in each repository), never with the user's identity.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

AUTHOR_NAME = "SnapLab"
AUTHOR_EMAIL = "snaplab@localhost"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
GITIGNORE = ".worktrees/\n.snaplab/\nSTATE.md\n__pycache__/\n*.pyc\n"


def available() -> bool:
    return bool(shutil.which("git"))


def run(cwd: Path, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess:
    """No time limit by default (2026-11-17). It was 60 s: creating a worktree of a 27,600-file project took longer
    while the PC was busy, and the new session failed."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Never climb to an enclosing repository: project folders live under data/, inside SnapLab's own checkout, and
    # a folder without its own .git would otherwise commit SnapLab itself ("git add -A" stages the whole tree).
    env["GIT_CEILING_DIRECTORIES"] = str(Path(cwd).resolve().parent)
    # core.quotepath=false: file names such as from_chat/買い物.csv come back as they are, not as octal escapes.
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env, creationflags=NO_WINDOW)


def long_path(path) -> str:
    """The path in the form that may pass 260 characters on Windows."""
    p = os.path.abspath(path)
    return "\\\\?\\" + p if os.name == "nt" and not p.startswith("\\\\") else p


def is_repo(path: Path) -> bool:
    return (Path(path) / ".git").exists()


def _enc(name: str) -> str:
    """Markdown files get a UTF-8 BOM so Windows PowerShell 5.1 (what Codex runs) does not read them as Shift-JIS
    (QA round 2, M-4); other files stay plain UTF-8."""
    return "utf-8-sig" if name.lower().endswith(".md") else "utf-8"


def init_repo(path: Path, files: dict[str, str]) -> str | None:
    """git init with the given starting files and one commit. Returns the commit id (or None without git)."""
    path = Path(path)
    if not available():
        for name, text in files.items():
            (path / name).write_text(text, encoding=_enc(name))
        return None
    run(path, "init", "-q", "-b", "main")
    run(path, "config", "user.name", AUTHOR_NAME)
    run(path, "config", "user.email", AUTHOR_EMAIL)
    run(path, "config", "core.autocrlf", "false")
    run(path, "config", "commit.gpgsign", "false")
    files = {".gitignore": GITIGNORE, **files}
    for name, text in files.items():
        (path / name).write_text(text, encoding=_enc(name))
    run(path, "add", "-A")
    run(path, "commit", "-q", "-m", "Start the project (SnapLab)")
    return head(path)


def head(path: Path) -> str | None:
    p = run(path, "rev-parse", "HEAD")
    return p.stdout.strip() if p.returncode == 0 else None


def git_dir(path: Path) -> Path:
    return Path(path) / ".git"


def add_worktree(project: Path, sid: str, from_ref: str | None = None) -> tuple[Path, str, str]:
    """Create <project>/.worktrees/<sid> on a new branch from main, or from `from_ref` (another session's branch,
    so a fresh agent starts from that session's files). Returns (folder, branch, base commit)."""
    project = Path(project)
    branch = f"snaplab/{sid}"
    folder = project / ".worktrees" / sid
    if from_ref:
        p = run(project, "rev-parse", "--verify", "-q", from_ref + "^{commit}")
        base = p.stdout.strip() if p.returncode == 0 else None
        if not base:
            raise RuntimeError(f"no commit for {from_ref}")
    else:
        base = head(project)
    if not base:
        raise RuntimeError("the project repository has no commit yet")
    p = run(project, "worktree", "add", "-q", "-b", branch, str(folder), base)
    if p.returncode != 0:
        raise RuntimeError(f"git worktree failed: {p.stderr.strip()[:300]}")
    return folder, branch, base


def clean_blobs(folder: Path) -> dict[str, tuple[str, int]]:
    """Tracked regular files whose working copy git considers unchanged (by its own stat check):
    path -> (blob id, size). Empty when the folder is not a repository or git fails."""
    listed = run(folder, "ls-files", "-s", "-z")
    if listed.returncode:
        return {}
    blobs = {}
    for record in listed.stdout.split("\0"):
        meta, _, path = record.partition("\t")
        parts = meta.split()
        if path and len(parts) == 3 and parts[2] == "0" and parts[0] in ("100644", "100755"):
            blobs[path] = parts[1]
    changed = run(folder, "diff-files", "--name-only", "-z")
    if changed.returncode:
        return {}
    for path in changed.stdout.split("\0"):
        blobs.pop(path, None)
    if not blobs:
        return {}
    ids = sorted(set(blobs.values()))
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    env["GIT_CEILING_DIRECTORIES"] = str(Path(folder).resolve().parent)
    sized = subprocess.run(["git", "cat-file", "--batch-check=%(objectname) %(objectsize)"], cwd=str(folder),
                           input="\n".join(ids) + "\n", capture_output=True, text=True, encoding="utf-8",
                           env=env, creationflags=NO_WINDOW)
    if sized.returncode:
        return {}
    sizes = {}
    for line in sized.stdout.splitlines():
        name, _, size = line.partition(" ")
        if size.isdigit():
            sizes[name] = int(size)
    return {path: (blob, sizes[blob]) for path, blob in blobs.items() if blob in sizes}


def common_dir(folder: Path) -> Path | None:
    """The repository's shared git directory (the same for every worktree of a project)."""
    p = run(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else None


def commit_all(folder: Path, message: str) -> str | None:
    run(folder, "add", "-A")
    p = run(folder, "diff", "--cached", "--quiet")
    if p.returncode == 0:
        return None          # nothing changed
    c = run(folder, "commit", "-q", "-m", message)
    if c.returncode != 0:
        return None
    return head(folder)


def diff_summary(folder: Path, base: str) -> dict:
    """Changes from the session's starting commit to now: files with A/M/D/R, insertions, deletions, --stat text."""
    names = run(folder, "diff", "--name-status", "-M", base, "HEAD")
    changes = []
    for line in names.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0][:1]
        kind = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed"}.get(code, "modified")
        changes.append({"path": parts[-1], "change": kind})
    ins = dels = 0
    for line in run(folder, "diff", "--numstat", base, "HEAD").stdout.splitlines():
        a, b, *_ = (line.split("\t") + ["", ""])[:3]
        ins += int(a) if a.isdigit() else 0
        dels += int(b) if b.isdigit() else 0
    stat = run(folder, "diff", "--stat", base, "HEAD").stdout.strip()
    return {"files": len(changes), "insertions": ins, "deletions": dels, "changes": changes, "stat": stat[-2000:]}


def patch(folder: Path, since: str, max_bytes: int = 2_000_000) -> str:
    """The full diff from a commit to HEAD (text files; binary files are named only)."""
    p = run(folder, "diff", "--no-color", "-M", since, "HEAD")
    out = p.stdout if p.returncode == 0 else ""
    if len(out.encode("utf-8", "replace")) > max_bytes:
        out = out[:max_bytes] + "\n… (cut at the size limit)\n"
    return out


def merge(project: Path, branch: str, message: str) -> tuple[bool, str]:
    project = Path(project)
    if run(project, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        return False, "the main folder has uncommitted changes"
    p = run(project, "merge", "--no-ff", "-m", message, branch)
    if p.returncode != 0:
        run(project, "merge", "--abort")
        return False, (p.stdout + p.stderr).strip()[-300:] or "merge failed"
    return True, head(project) or ""


def exclude(project: Path, pattern: str) -> None:
    """Add a pattern to .git/info/exclude (shared by all worktrees)."""
    f = git_dir(project) / "info" / "exclude"
    f.parent.mkdir(parents=True, exist_ok=True)
    cur = f.read_text(encoding="utf-8") if f.exists() else ""
    if pattern not in cur.splitlines():
        f.write_text(cur + ("" if cur.endswith("\n") or not cur else "\n") + pattern + "\n", encoding="utf-8")


# ------------------------------------------------------------ finished copies (workspace_tidy.py)

def run_ro(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """A git command that only reads: it does not even refresh the index."""
    return run(cwd, "--no-optional-locks", *args)


def _feed(cwd: Path, lines: list[str], *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    env["GIT_CEILING_DIRECTORIES"] = str(Path(cwd).resolve().parent)
    # bytes, not text: text mode would turn a line feed into CR LF on Windows
    p = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=str(cwd), capture_output=True, env=env,
                       input="".join(lines).encode("utf-8", "surrogateescape"), creationflags=NO_WINDOW)
    return subprocess.CompletedProcess(p.args, p.returncode, p.stdout.decode("utf-8", "replace"),
                                       p.stderr.decode("utf-8", "replace"))


def has_objects(folder: Path, blobs) -> bool:
    """Whether the repository holds every one of these objects."""
    p = _feed(folder, [b + "\n" for b in sorted(blobs)], "cat-file", "--batch-check=%(objecttype)")
    kinds = p.stdout.split("\n")[:-1]
    return p.returncode == 0 and len(kinds) == len(blobs) and all(k == "blob" for k in kinds)


def raw_ids(folder: Path, paths: list[str]) -> dict[str, str]:
    """path -> the id git would give the file's bytes exactly as they are on disk (no line-ending or other filter).
    Names with a line break, and files git cannot read, are left out."""
    names = [x for x in paths if "\n" not in x and "\r" not in x]
    if not names:
        return {}
    p = _feed(folder, [x + "\n" for x in names], "hash-object", "--no-filters", "--stdin-paths")
    ids = p.stdout.split()
    if p.returncode == 0 and len(ids) == len(names):
        return dict(zip(names, ids))
    if len(names) == 1:
        return {}
    half = len(names) // 2                              # one file is open elsewhere or gone: the others still count
    return {**raw_ids(folder, names[:half]), **raw_ids(folder, names[half:])}


def mark_absent(folder: Path, paths: list[str], on: bool) -> bool:
    """Tell git that these files are not in the folder on purpose (skip-worktree), or that they are again. While the
    mark is on, `git add -A` does not record the missing files as deleted."""
    p = _feed(folder, [x + "\0" for x in paths], "update-index", "-z",
              "--skip-worktree" if on else "--no-skip-worktree", "--stdin")
    return p.returncode == 0


PART = ".snaplab-restore.part"      # a file on its way back; it takes its name only when it is complete


def missing_files(folder: Path) -> dict[str, tuple[str, str]] | None:
    """path -> (mode, blob id) of the files and links in git's index that are not in the folder. None when git fails."""
    p = run_ro(folder, "ls-files", "-s", "-z")
    if p.returncode:
        return None
    out = {}
    for r in p.stdout.split("\0"):
        meta, _, path = r.partition("\t")
        if path and meta.startswith(("100", "120")) and not os.path.lexists(long_path(Path(folder) / path)):
            mode, blob, _ = meta.split()
            out[path] = (mode, blob)
    return out


def blob_bytes(folder: Path, blobs) -> int:
    """How many bytes these files take (each as often as it is named)."""
    p = _feed(folder, [b + "\n" for b in blobs], "cat-file", "--batch-check=%(objectsize)")
    return sum(int(x) for x in p.stdout.split() if x.isdigit())


def write_blobs(folder: Path, files: dict[str, tuple[str, str]]) -> str:
    """Write these files with exactly the bytes git has: no line-ending change and no filter, because workspace_tidy
    removes only files whose bytes were the same as git's. Each is written under another name on the same drive and
    renamed when complete, so a stop half way never leaves a part of a file under its own name. Returns '' or a reason."""
    folder = Path(folder)
    links = [x for x, (mode, _) in files.items() if mode == "120000"]
    if links:                                            # only when the whole folder is made again
        p = _feed(folder, [x + "\0" for x in links], "checkout-index", "-q", "--ignore-skip-worktree-bits", "-z", "--stdin")
        if p.returncode:
            return p.stderr.strip()[-300:] or "git could not make the links"
        files = {x: v for x, v in files.items() if v[0] != "120000"}
    part = long_path(folder / PART)
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=str(folder), env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW) as p:
        try:
            for path, (mode, blob) in files.items():
                p.stdin.write(blob.encode() + b"\n")
                p.stdin.flush()
                head_line = p.stdout.readline().split()
                if len(head_line) != 3 or head_line[1] != b"blob":
                    return f"git does not have {path}"
                left = int(head_line[2])
                target = long_path(folder / path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(part, "wb") as f:
                    while left:
                        block = p.stdout.read(min(left, 1 << 20))
                        if not block:
                            return "git stopped"
                        f.write(block)
                        left -= len(block)
                p.stdout.read(1)
                if mode == "100755" and os.name != "nt":
                    os.chmod(part, os.stat(part).st_mode | 0o111)
                if not os.path.lexists(target):
                    os.replace(part, target)
            return ""
        except OSError as e:
            return f"{type(e).__name__}: {e.strerror or e}"
        finally:
            p.kill()
            try:
                os.unlink(part)
            except OSError:
                pass


def _old_lock(folder: Path) -> Path:
    """Remove an index.lock that git left when it was cut off (10 minutes old). Returns where it is."""
    p = run_ro(folder, "rev-parse", "--path-format=absolute", "--git-path", "index.lock")
    lock = Path(p.stdout.strip() or ".")
    try:
        if p.returncode == 0 and lock.name == "index.lock" and time.time() - lock.stat().st_mtime > 600:
            lock.unlink()
    except OSError:
        pass
    return lock


def restore_files(project: Path, folder: Path, branch: str) -> str:
    """Write a worktree's missing tracked files again. Files that exist are not touched. Returns '' or a reason."""
    folder = Path(folder)
    if not (folder / ".git").exists():
        if folder.exists() and any(folder.iterdir()):
            return "the folder is not a git worktree any more"
        run(project, "worktree", "prune")                # the whole folder was deleted by hand
        p = run(project, "worktree", "add", "--no-checkout", "-q", str(folder), branch)
        if p.returncode:
            return p.stderr.strip()[-300:] or "git worktree failed"
    index = run_ro(folder, "rev-parse", "--path-format=absolute", "--git-path", "index")
    if index.returncode:
        return "git could not read it"
    if not os.path.exists(index.stdout.strip()):         # made again just now, or cut off while it was
        lock = _old_lock(folder)
        if run(folder, "read-tree", "HEAD").returncode:
            return f"git could not make its list of files (if {lock} is there and no git is running, delete it)"
    try:
        os.unlink(long_path(folder / PART))              # SnapLab ended while it was writing this one
    except OSError:
        pass
    missing = missing_files(folder)
    tags = run_ro(folder, "ls-files", "-v", "-z")
    if missing is None or tags.returncode:
        return "git could not read it"
    if missing:
        # While the marks are still on: a failure half way (a full disk) leaves a copy that can be completed later.
        why = write_blobs(folder, missing)
        if why:
            return why
    absent = [r[2:] for r in tags.stdout.split("\0") if r and r[0] in "Ss"]
    if absent and not mark_absent(folder, absent, False):
        lock = _old_lock(folder)           # nothing here runs git in this copy meanwhile (the caller's lock)
        if not mark_absent(folder, absent, False):
            return f"git could not update its list of files (if {lock} is there and no git is running, delete it)"
    run(folder, "update-index", "-q", "--refresh")
    return ""


def home_files(folder: Path, branch: str, leave_out=()) -> dict[str, str] | None:
    """path -> blob id of everything this copy stands for: the branch's files, and the files that are still in the
    folder (hashed here as they are). None when git fails."""
    tree = run_ro(folder, "ls-tree", "-r", "-z", branch)
    extra = run_ro(folder, "ls-files", "-o", "-i", "--exclude-standard", "-z")
    if tree.returncode or extra.returncode:
        return None
    out = {}
    for r in tree.stdout.split("\0"):
        meta, _, path = r.partition("\t")
        if path and meta.startswith("100"):
            out[path] = meta.split()[2]
    names = [x for x in extra.stdout.split("\0") if x and "\n" not in x and not x.startswith(".snaplab/")
             and not set(x.split("/")[:-1]) & set(leave_out)]
    # A tracked file that stayed because its bytes are not the branch's (a filter, line endings) counts as it is here.
    here = [x for x in out if os.path.isfile(long_path(Path(folder) / x))]
    ids = raw_ids(folder, names + here)
    for x in here:
        del out[x]
    out.update(ids)
    return out


def loose_bytes(project: Path) -> int:
    """How many bytes the repository's objects outside packs take."""
    m = re.search(r"^size: (\d+)$", run_ro(project, "count-objects", "-v").stdout, re.M)
    return int(m[1]) * 1024 if m else 0


def pack_loose(project: Path) -> bool:
    """Put loose objects that a branch uses into a pack. Nothing that is only loose is removed."""
    return run(project, "-c", "pack.threads=2", "-c", "pack.windowMemory=256m", "repack", "-d", "-l", "-q").returncode == 0


def tree_size(project: Path, ref: str) -> int:
    """How many bytes a checkout of this commit takes. 0 (not known) in a partial clone, where asking would download
    every file one by one."""
    if run_ro(project, "config", "--get-regexp", r"^remote\..*\.promisor$").returncode == 0:
        return 0
    p = run_ro(project, "ls-tree", "-r", "-l", "-z", ref)
    total = 0
    for r in p.stdout.split("\0"):
        parts = r.partition("\t")[0].split()
        total += int(parts[3]) if len(parts) == 4 and parts[3].isdigit() else 0
    return total
