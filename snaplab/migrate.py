"""Moving an existing data folder to the current shape, without losing anything.

data/schema.json holds the version of the data folder. On start, SnapLab runs the steps from that version up to
SCHEMA. Before a step changes a file, the file is copied to data/backup/migrate-<version>-<time>/. A step only
adds or moves information; it never deletes a message, a memory or a record. A folder that was never set up
(no settings.json) just gets the current version.

Version 1: up to round 5.
Version 2: the raw archive is filled once. Round 10 preserves all old project assignments.
Version 3 remains readable unchanged: missing shared_with, bot_only and bots_paused fields use safe defaults.

One-time steps (ONCE) do not change the version: each runs once on a folder that has data/provider.json and is then
recorded in data/migrations.json (the setup page records them too whenever it writes provider.json, so a value saved
by this version is never changed by a step written for older files).
- snapscribe_245760 (1.3.6): a Snapscribe model saved with the old 131,072-token context limit gets Snapscribe v1.2's
  245,760 (data/provider.json). Any other value the user chose stays.
"""
from __future__ import annotations

import datetime as dt
import shutil

SCHEMA = 3


def version(store) -> int:
    v = store.read_json("schema.json", None)
    if v is None:
        return 1 if store.path("settings.json").exists() else SCHEMA
    return int(v.get("version") or 1)


def _backup(store, ver, names: list[str]) -> str:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = store.path("backup", f"migrate-{ver}-{stamp}")
    dest.mkdir(parents=True, exist_ok=True)
    for n in names:
        src = store.path(n)
        if src.is_file():
            shutil.copy2(src, dest / n.replace("/", "_"))
    return str(dest)


def to_2(app) -> list[str]:
    st = app.store
    notes = []
    archive = getattr(app, "archive", None)
    if archive is not None:
        n = archive.backfill()
        notes.append(f"the raw archive was filled with {n} records from the existing data")
    return notes


def to_3(app) -> list[str]:
    """Add projections, retaining every canonical file and old archive byte."""
    _backup(app.store, 3, ["schema.json"])
    app.ledger.sync()
    for b in app.store.bots():
        if app.store.memory(b["id"]).strip():
            app.archive_memory(b["id"], source_type="legacy")
    if app.store.user_note().strip():
        app.archive_memory(None, source_type="legacy")
    return ["added versioned state and memory projections; legacy approvals remain unbound"]


SNAPSCRIBE_OLD_CONTEXT = 131072    # the Snapscribe preset up to 1.3.5
SNAPSCRIBE_CONTEXT = 245760        # Snapscribe v1.2 (2026-12-10; presets.py)


def _snapscribe_provider(name: str, p) -> bool:
    return isinstance(p, dict) and (p.get("kind") == "snapscribe" or (name == "snapscribe" and not p.get("kind")))


def snapscribe_window(overlay: dict) -> list[str]:
    """Raise Snapscribe models saved with exactly 131,072 to 245,760, in place. Returns the changed model names."""
    providers = overlay.get("providers") if isinstance(overlay.get("providers"), dict) else {}
    models = overlay.get("models") if isinstance(overlay.get("models"), dict) else {}
    changed = []
    for name, m in models.items():
        if not isinstance(m, dict) or not _snapscribe_provider(m.get("provider"), providers.get(m.get("provider"))):
            continue
        try:
            old = int(m.get("context_limit") or 0)
        except (TypeError, ValueError):
            continue
        if old == SNAPSCRIBE_OLD_CONTEXT:
            m["context_limit"] = SNAPSCRIBE_CONTEXT
            changed.append(name)
    api = overlay.get("api")
    if changed and isinstance(api, dict) and api.get("context_limit") == SNAPSCRIBE_OLD_CONTEXT and any(
            models[n].get("model") == api.get("model") for n in changed):
        api["context_limit"] = SNAPSCRIBE_CONTEXT     # the setup page's copy of the same model
    return changed


def snapscribe_245760(app) -> list[str]:
    """Snapscribe v1.2 (2026-12-10): the Yami endpoint serves snapscribe-v1.2 (qwen3.8-27b is its alias) with a
    245,760-token window. Saved Snapscribe models still said 131,072, the preset up to 1.3.5."""
    st = app.store
    if not st.path("provider.json").is_file():
        return []
    overlay = st.read_json("provider.json", {})
    changed = snapscribe_window(overlay)
    if not changed:
        return []
    _backup(st, "once-snapscribe", ["provider.json"])
    st.write_json("provider.json", overlay)
    for name in changed:                       # the running settings too (the model registry reads app.cfg)
        m = (app.cfg.get("models") or {}).get(name)
        if isinstance(m, dict) and m.get("context_limit") == SNAPSCRIBE_OLD_CONTEXT:
            m["context_limit"] = SNAPSCRIBE_CONTEXT
    api = app.cfg.get("api")
    if isinstance(api, dict) and (overlay.get("api") or {}).get("context_limit") == SNAPSCRIBE_CONTEXT:
        api["context_limit"] = SNAPSCRIBE_CONTEXT
    return [f"Snapscribe context limit 131072 -> 245760: {', '.join(changed)}"]


STEPS = {2: to_2, 3: to_3}
ONCE = {"snapscribe_245760": snapscribe_245760}
DONE_FILE = "migrations.json"


def mark_done(store, names=None) -> None:
    """Record one-time steps as done (all by default): the setup page calls this when it writes provider.json."""
    done = store.read_json(DONE_FILE, {})
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    for n in names or ONCE:
        done.setdefault(n, now)
    store.write_json(DONE_FILE, done)


def run_once(app) -> list[str]:
    st = app.store
    if not st.path("provider.json").is_file():
        return []                                   # nothing saved yet: a fresh folder stays untouched
    done = st.read_json(DONE_FILE, {})
    notes: list[str] = []
    for name, step in ONCE.items():
        if name in done:
            continue
        for n in step(app) or []:
            notes.append(n)
            app.log(f"migrate ({name}): {n}")
        mark_done(st, [name])
    return notes


def run(app) -> list[str]:
    """Bring the data folder up to SCHEMA. Returns short notes of what changed (also written to the log)."""
    st = app.store
    cur = version(st)
    notes: list[str] = []
    while cur < SCHEMA:
        step = STEPS.get(cur + 1)
        if step:
            for n in step(app) or []:
                notes.append(n)
                app.log(f"migrate to {cur + 1}: {n}")
        cur += 1
        st.write_json("schema.json", {"version": cur, "updated": dt.datetime.now().astimezone().isoformat(timespec="seconds")})
    notes += run_once(app)
    return notes
