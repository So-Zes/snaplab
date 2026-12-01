# Skills

A skill is a reusable procedure that every bot (and SnapCode) can follow: when to use it, the steps, the decision
rules and what the result must look like. SnapLab keeps one shared library of them in the open **SKILL.md** format
(Agent Skills), so a skill written for Codex, Pi or another agent works here, and a skill written here works there.
The code is `snaplab/skills.py`; the screen is **Dashboard › Team work, skills and people › Skills** (`#/skills`).

## The format

A skill is a folder with a `SKILL.md` and, optionally, bundled files:

```
weekly-report/
  SKILL.md
  scripts/count.py        any files the steps use (scripts/, references/, assets/ ...)
```

```markdown
---
name: weekly-report
description: Write the weekly report from the week's projects and sessions. Use when the user asks for the weekly report.
---

## When to use
...
## Steps
1. ...
## Decision rules
- ...
## Output requirements
- ...
```

- `name`: lowercase letters, digits and single hyphens, at most 64 characters, the same as the folder name. A
  name typed with spaces or capitals is turned into one (`Weekly Report` → `weekly-report`); a name in another
  script is refused with a message, since the format allows only these characters.
- `description` (required, at most 1024 characters): what the skill does and when to use it. Bots choose skills
  by it.
- Other front matter fields (`license`, `metadata`, `allowed-tools`, ...) are kept as they are.

## Where it lives

| Place | What |
|---|---|
| `data/skills/<name>/` | The library: `SKILL.md` and bundled files |
| `data/skills.json` | Who made or changed each skill, where it came from (a bot, a room, a SnapCode session, an import), whether web material was read before it was written, and which bots each skill is pinned for |
| `data/skills-deleted/<name>-<time>/` | A deleted skill, kept aside |
| the archive (key `skill:<name>`) | Every version of every `SKILL.md`, so `recall` finds old versions |
| `data/sessions/<sid>.skills.json` | Which skills (and which digests) a SnapCode workspace was given |

Text files are cleaned of secret values (the guard) before they are written; a binary file that holds a secret
value is refused.

## What bots do with skills

- **The list.** Every bot's instructions carry the list of skills (name and description). When a request matches
  one, the bot reads it with `read_skill` and follows it.
- **Pinned skills.** A skill pinned for a bot (on the skill's page, on the bot's screen, or with `pin_skill`) is
  always in that bot's context in full.
- **Loaded by itself.** When the latest message names a skill, or most of its content words are in a skill's name
  and description (config `skills.auto_min_coverage`, 0.6, and `skills.auto_min_terms`, 2), SnapLab puts that
  skill's full text into the latest message, as memory lane 1 does with records (`skills.auto_block`).
  `"skills": {"auto": false}` turns this off; a named skill is still loaded.
- **Tools.** `list_skills` (with `query` to search), `read_skill` (also a bundled file), `save_skill` (create or
  change; "save what we just did as a skill"), `delete_skill`, `pin_skill`. Bot-only SnapCode sessions have
  `list_skills` and `read_skill`.
- **Scheduled tasks.** `schedule_task(..., skill="weekly-report")`: each run's note carries the skill's current
  text.
- **SnapCode.** `start_session(..., skills=["weekly-report"])` and `send_to_session(..., skills=[...])` tell the
  session which skills to use (the bot-only harness gets their text in the instruction).

## SnapCode: Codex and Pi

Before every Pi or Codex turn, the library is copied into the job's workspace at `.agents/skills/snaplab/<name>/`
(`SkillLibrary.to_workspace`); the copies go to the Linux workspace with the other files and are kept out of the
project's git history (`.git/info/exclude`). The turn's instruction says where they are and how to write a new
one. After the turn, a skill the agent added or changed in that folder comes back with the turn's files and is
taken into the library (`SkillLibrary.collect`), marked as written by that session; the session's timeline says
so. A skill the agent removed from the folder stays in the library (delete it on the Skills screen or with
`delete_skill`). Before the next turn, anything the agent wrote that did not reach the library is taken in first.

How each agent reads them (checked 2026-12-01):

- **Codex CLI** discovers skills itself. Its repository scope is `.agents/skills` in the working directory and in
  each parent up to the project root, scanned recursively (up to 6 levels; hidden folders are skipped), so
  `.agents/skills/snaplab/<name>/SKILL.md` is found. It also reads `$HOME/.agents/skills`, `$CODEX_HOME/skills`
  (deprecated), `/etc/codex/skills` and its bundled system skills. The skill list goes into its instructions when
  `[skills] include_instructions = true` (SnapLab sets it for the Linux workspace) and, for a model in a model
  catalog, `include_skills_usage_instructions` (SnapLab's catalog for Codex on Windows sets it). Sources: the
  Codex skills documentation (developers.openai.com/codex/skills, now learn.chatgpt.com/docs/build-skills),
  `codex-rs/ext/skills/src/host_roots.rs` and `loader/` in github.com/openai/codex, and `config.schema.json`
  (`SkillsConfig`).
- **Pi** (`@earendil-works/pi-coding-agent` 1.5) discovers `~/.pi/agent/skills`, `~/.agents/skills`, and in a
  project `.pi/skills` and `.agents/skills` (from the working directory up to the git root). Project skills load
  only for a trusted project, and SnapCode runs Pi with `--no-approve`, so SnapLab names each skill folder of the
  workspace with `--skill <dir>` (`adapters.skill_dirs`); explicit `--skill` paths load without project trust. Pi
  puts each skill's name, description and path into its system prompt and reads the SKILL.md when a task matches.
  Sources: Pi's `docs/skills.md`, `docs/cli.md` and `docs/security.md` (unpkg.com/@earendil-works/pi-coding-agent),
  and `dist/core/resource-loader.js` (CLI skill paths are not trust-gated).

Skills in the project's own `.agents/skills/` (outside `snaplab/`) belong to the project: Codex finds them, Pi gets
them with `--skill` as well, and SnapLab does not take them into its library.

## The Skills screen

The list (search, which bots each skill is pinned for, whether SnapCode wrote it), a skill's page (the rendered
instructions, bundled files, a pin switch per bot, the raw SKILL.md), **New skill** and **Edit** (the raw SKILL.md),
**Import SKILL.md or .zip** and **Import a folder** (every folder in it that holds a SKILL.md becomes a skill), and
**Delete**. A bot's screen shows its pinned skills.

Web API: `GET /api/skills`, `GET /api/skills/<name>`, `GET /api/skills/<name>/file?path=...`,
`POST /api/skills` with `action` save, delete, pin or import (`snaplab/teamwork_api.py`).
