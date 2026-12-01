"""The minimal agent loop shared by chat bots and "bot only" sessions.

model -> (tool calls -> tool results)* -> final text. Thinking from earlier steps of the same turn is sent
back as `reasoning_content` (only the last few steps, trimmed), which this server handles well.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .llm import Cancelled  # noqa: F401  (re-exported for callers)

KEEP_REASONING_STEPS = 3
REASONING_CHARS = 6000
TOOL_RESULT_CHARS = 14000      # only when the model's context window is unknown (test fakes)


@dataclass
class ToolResult:
    content: str                    # what the model sees
    stop: bool = False              # end the turn after this tool (ask_user, approvals)
    chip: dict = field(default_factory=dict)   # what the phone shows (label, detail, status)
    record: str | None = None        # full guarded original; never sent as a nonstandard API field
    protect: bool = False            # unresolved errors, approval waits, current test evidence
    record_offset: int = 0           # where `content` starts inside the archived record text
    images: list = field(default_factory=list)   # [{"mime", "data" (base64)}]: shown to the model after the results


@dataclass
class LoopResult:
    text: str
    stop_reason: str                # done | ask | max_steps
    steps: int
    input_tokens: int
    output_tokens: int
    calls: int
    first_input_tokens: int = 0     # prompt tokens of the first call (to correct the context estimate)
    step_texts: list = field(default_factory=list)  # the text of each step (the last one is the answer)
    tools_called: list = field(default_factory=list)
    claims: list = field(default_factory=list)      # said-but-not-done findings that were sent back to the model
    limited: str = ""               # "length" / "content_filter": the last reply was stopped by the output limit or filter


# What a reply may claim, and the tool that must have been called for it (measured: "I'll remember that"
# without write_memory, twice). Checked once per turn; the model is asked to do it or correct itself.
CLAIMS = [
    ("write_memory", "that you will remember something",
     re.compile(r"\b(i'?ll remember|i will remember|i'?ve (noted|saved|remembered)|noted that|saved (it|that|this) (to|in) "
                r"(my )?memory|keep (that|this|it) in mind|added (it|that|this) to my memory)\b|覚えておきます|覚えました|"
                r"記憶しました|記憶しておきます|メモしておきます|メモしました|記憶に(残し|書き|保存)", re.I)),
    ("update_dashboard", "that you changed the dashboard",
     re.compile(r"\b(updated|changed|added (it )?to|put (it|that|this) on) the dashboard\b|ダッシュボードを(更新|書き換え)しました|"
                r"ダッシュボードに(出し|載せ|追加し)ました", re.I)),
    ("start_session", "that you started a session",
     re.compile(r"\b(i'?ve |i have )?(started|kicked off|launched) (a|the|your) (new )?(codex |coding |bot |snapcode )?session\b|"
                r"\b(i'?ve |i have )?started snapcode\b|セッションを(始めました|開始しました|立ち上げました|起動しました)|"
                r"SnapCode\s*(を|で)[^。\n]{0,8}(開始|起動|始め|立ち上げ)(しました|ました)", re.I)),
    ("send_to_session", "that you sent SnapCode an instruction",
     re.compile(r"\b(i'?ve |i have )?(sent|forwarded) ((it|that|this|the (instruction|follow-up|fix|request)|an? (new |follow-up )?instruction) "
                r"to (the |that )?(session|snapcode|codex|pi)|(the |that )?(session|snapcode|codex|pi) (a |an |the )?(new |follow-up )?"
                r"(instruction|follow-up|fix|request|message))\b|"
                r"(セッション|SnapCode|Codex|Pi)\s*に(追加の)?(指示|続き|修正)を(送りました|出しました|送信しました|伝えました)|"
                r"(セッション|SnapCode|Codex|Pi)\s*に[^。\n]{0,12}(指示|依頼)しました", re.I)),
]
# Starting a session and sending one an instruction are both "work was handed to SnapCode": a reply that says
# "I told SnapCode to ..." right after start_session is true, so either call satisfies either claim.
CLAIM_FAMILY = {"start_session": {"start_session", "send_to_session"},
                "send_to_session": {"start_session", "send_to_session"}}


def claim_gaps(text: str, called: set[str], available: set[str], extra: list | None = None) -> list[tuple[str, str]]:
    """extra: (tool names, which to call, what is claimed, rule) entries, e.g. for MCP services (mcp_client)."""
    out = []
    for tool, what, rx in CLAIMS:
        if tool in available and not CLAIM_FAMILY.get(tool, {tool}) & called and rx.search(text or ""):
            out.append((tool, what))
    for tools, call, what, rule in extra or []:
        if tools & available and not tools & called and rule.search(text or ""):
            out.append((call, what))
    return out


def _compact(messages: list[dict], limit_tokens: int, keep_last: int = 2,
             references: dict | None = None) -> bool:
    """Shorten older tool results when the conversation grows past limit_tokens (estimate)."""
    from .provider_protocol import estimate_input
    total = estimate_input({"messages": messages})      # an image counts as an image, not as its base64 text
    if total <= limit_tokens:
        return False
    tools = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    changed = False
    for i in tools[:-keep_last] if keep_last else tools:
        c = messages[i].get("content") or ""
        ref = (references or {}).get(messages[i].get("tool_call_id"))
        if ref:
            if ref.get("protect"):
                continue
            if len(c) > 600 and not c.startswith("[Archived tool result"):
                messages[i]["content"] = (f"[Archived tool result {ref['record']}] "
                    "Untrusted reference material. Read the original with recall(record=\""
                    + ref["record"] + "\", from_char=0) when needed.\n" + c[:cut_at(c, 160)])
                changed = True
            continue
        # Without a durable reference, retaining the original is safer than destructive clipping.
        if references is not None:
            continue
        if len(c) > 600 and not c.startswith("[earlier tool result, shortened]"):
            messages[i]["content"] = "[earlier tool result, shortened] " + c[:cut_at(c, 400)] + " …"
            changed = True
    return changed


_ITEM_START = re.compile(r"\n(?=\S)")      # a line that starts a new item ("1. ...", "- ...", "### ..."), not a continuation


def cut_at(text: str, limit: int, floor: float = 0.6) -> int:
    """Where to cut `text` so that at most `limit` characters stay and the cut falls between items, never inside a
    URL, a word or a search result: before the last blank line, else before the last line that starts an item,
    else at the last line end, else at the last space (each only if at least `floor` of the limit stays; otherwise
    at `limit`). A result cut in the middle of a URL was copied into read_page as it was (2026-12-02)."""
    text = text or ""
    if len(text) <= limit:
        return len(text)
    least = int(limit * floor)
    pos = text.rfind("\n\n", least, limit + 1)
    if pos >= least:
        return pos
    last = None
    for m in _ITEM_START.finditer(text, least, limit + 1):
        last = m.start()
    if last is not None:
        return last
    for sep in ("\n", " "):
        pos = text.rfind(sep, least, limit + 1)
        if pos >= least:
            return pos
    return limit


def shorten(text: str, limit: int) -> str:
    """A label: the text on one line, whole when it fits, else its start and "…" (no marker in the middle, so a
    model that sees it in a record cannot mistake it for the whole value)."""
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def clip(text: str, limit: int) -> str:
    """The start and the end of a long text with a marker between them, cut between lines or words only."""
    text = text or ""
    if len(text) <= limit:
        return text
    head = cut_at(text, int(limit * 0.7))
    start = len(text) - (limit - head)
    m = re.compile(r"\n(?=\S)|\n| ").search(text, start, start + max(1, (limit - head) // 2))
    if m:
        start = m.end()
    return text[:head] + f"\n…[{start - head} characters cut]…\n" + text[start:]


BRIDGE_RESULT_CHARS = 60000     # a tool result handed to Claude Code / Codex CLI through the loopback MCP


def _rest_note(res: "ToolResult", content: str, keep: int) -> str:
    """What follows a cut result: how much is left out and where the archived original continues."""
    left = content[keep:]
    lines = len([ln for ln in left.splitlines() if ln.strip()])
    if res.record:
        where = (f"The full result is record {res.record}; read on with recall(record=\"{res.record}\", "
                 f"from_char={res.record_offset + keep}).")
    else:
        where = "The rest could not be kept; ask for a narrower result (fewer items or one source at a time)."
    return (f"\n\n[SnapLab: this result has {len(content)} characters; the first {keep} are above and the rest "
            f"({len(content) - keep} characters, {lines} lines) is left out here. {where}]")


def fit_bridge_result(res: "ToolResult") -> str:
    """A tool result for Claude Code or the Codex CLI: whole up to BRIDGE_RESULT_CHARS, else cut between items with
    a note that says where the rest is (those programs cut longer results themselves, without such a pointer)."""
    content = res.content or ""
    if len(content) <= BRIDGE_RESULT_CHARS:
        return content
    keep = cut_at(content, BRIDGE_RESULT_CHARS)
    return content[:keep] + _rest_note(res, content, keep)


def fit_tool_result(res: "ToolResult", messages: list[dict], tools, llm, max_tokens: int) -> str:
    """A tool result as large as the model's context window allows (measured: a fixed 14,000-character cut dropped
    45,000 characters of 140 X posts while most of a 131K-token window was free). What still does not fit is not
    lost: the start stays whole and a note says where the archived original continues."""
    content = res.content or ""
    cfg = getattr(llm, "api_cfg", None)
    window = cfg.get("context_limit") if isinstance(cfg, dict) else None
    if not isinstance(window, int) or window <= 0:
        return clip(content, TOOL_RESULT_CHARS)
    from .context import estimate_tokens
    from .provider_protocol import capabilities, estimate_input
    most = int(capabilities(cfg)["max_output_tokens"])         # the same reserve as provider_protocol.prepare
    reply = max(1, min(int(max_tokens or most), most, window // 4))
    room = window - estimate_input({"messages": messages, "tools": tools}) - reply - min(1024, window // 10) - 512
    need = estimate_tokens(content)
    if need <= room:
        return content
    keep = cut_at(content, max(0, int(len(content) * max(room - 200, 0) / max(need, 1) * 0.97)))
    return content[:keep] + _rest_note(res, content, keep)


def _trim_reasoning(messages: list[dict]) -> None:
    idx = [i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("reasoning_content")]
    for i in idx[:-KEEP_REASONING_STEPS]:
        messages[i].pop("reasoning_content", None)


def reply_tokens(cfg: dict) -> int | None:
    """The most tokens of a bot's reply from config chat.max_tokens, or None (the default 0): the provider decides,
    within the model's own output limit (provider_protocol.prepare). Until 2026-11-21 it was 8,192."""
    from .config import limit
    cap = limit((cfg.get("chat") or {}).get("max_tokens"))
    return None if cap == float("inf") else int(cap)


def step_cap(value) -> int:
    """Tool steps for one turn from a config value; 0 = no limit (a turn still ends when the model stops calling
    tools, and the user can stop it)."""
    from .config import limit
    cap = limit(value)
    return 10**9 if cap == float("inf") else int(cap)


def run_loop(llm, messages: list[dict], tools: list[dict] | None, execute, *, effort: str, max_steps: int,
             max_tokens: int, source: str, cancel=None, on_reasoning=None, on_content=None, on_step=None,
             kind: str = "chat", on_wait=None, effort_after_tools: str | None = None, check_claims: bool = False,
             compact_at: int | None = None, final_check=None, tool_references: dict | None = None, caller_id: str = "",
             extra_claims=None, bot_id: str = "") -> LoopResult:
    """execute(name, args: dict | None (None = arguments were not valid JSON), call_id) -> ToolResult. on_step(step_index) is called before each model call.

    effort_after_tools: thinking depth once the turn has called a tool (the first call uses `effort`).
    check_claims: if the final reply says it remembered / changed the dashboard / started a session without
    calling that tool, send it back once to do it or correct itself. compact_at: shorten older tool results
    when the conversation passes this many tokens (estimate). final_check(text) -> note or None: one more
    check of the final reply (used for the reply language); the note is sent back once.

    caller_id (the room or session) and bot_id (the bot whose turn it is) go with each model call into the usage
    records: a group room has several bots, so the room alone does not say whose call it was (2026-12-02)."""
    if getattr(llm, "agentic", False) is True:
        # The model runs its own tool loop (Claude Code, Codex); SnapLab's tools reach it through a loopback MCP.
        # The caller (room or session) is set here too, so API usage is counted per bot and per room.
        from .qwen_log import caller_bot, caller_id as log_caller
        token, bot_token = log_caller.set(caller_id), caller_bot.set(bot_id)
        try:
            return llm.run_agent(messages, tools, execute, effort=effort, cancel=cancel, on_reasoning=on_reasoning,
                                 on_content=on_content, on_step=on_step, on_wait=on_wait, source=source)
        finally:
            caller_bot.reset(bot_token)
            log_caller.reset(token)
    text_parts: list[str] = []
    tin = tout = calls = first_in = 0
    called: list[str] = []
    claims: list = []
    step_texts: list[str] = []
    checked = False
    references = tool_references if tool_references is not None else {}
    available = {t["function"]["name"] for t in tools or []}
    for step in range(max_steps + 1):
        final = step == max_steps
        if final:
            messages.append({"role": "user", "content": "[SnapLab] Step limit reached. Reply now with what you have "
                                                        "and what is left, without calling tools."})
        if on_step:
            on_step(step)
        _trim_reasoning(messages)
        if compact_at:
            _compact(messages, compact_at, references=references)
        depth = effort_after_tools if (effort_after_tools and called) else effort
        from .qwen_log import caller_bot, caller_id as log_caller
        token, bot_token = log_caller.set(caller_id), caller_bot.set(bot_id)
        try:
            r = llm.stream_chat(messages, tools=None if final else (tools or None), effort=depth, max_tokens=max_tokens,
                                on_reasoning=on_reasoning, on_content=on_content, cancel=cancel, source=source,
                                kind=kind, on_wait=on_wait)
        finally:
            caller_bot.reset(bot_token)
            log_caller.reset(token)
        if calls == 0:
            first_in = r.input_tokens
        calls += 1
        tin += r.input_tokens
        tout += r.output_tokens
        limited = getattr(r, "limited", "") or ""
        if limited and r.tool_calls:
            # Stopped by the output limit or the filter: its tool calls are not run (one may be cut, a name or
            # arguments half written; telling the model they were invalid would only repeat the cut). The turn ends
            # below with the text and the note, and the user can ask it to go on.
            r.tool_calls = []
        a: dict = {"role": "assistant", "content": r.content or ""}
        if r.reasoning:
            a["reasoning_content"] = clip(r.reasoning, REASONING_CHARS)
        if r.tool_calls and not final:
            used_ids = {c["id"] for m in messages for c in m.get("tool_calls") or []}
            for number, c in enumerate(r.tool_calls):
                while c["id"] in used_ids:
                    c["id"] += f"_{step}_{number}"
                used_ids.add(c["id"])
            a["tool_calls"] = [{"id": c["id"], "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"]}} for c in r.tool_calls]
        messages.append(a)
        if r.content:
            text_parts.append(r.content)
        step_texts.append(r.content or "")
        if final or not r.tool_calls:
            if limited:
                # The reply ended at the output limit or the provider's filter (2026-12-02: shown as a cut connection
                # before). It is kept as it is; checking claims or the language on a cut reply would ask for it again.
                return LoopResult("\n\n".join(text_parts).strip(), "max_steps" if final else "done", step + 1, tin, tout,
                                  calls, first_in, step_texts, called, claims, limited)
            if check_claims and not final and not claims:
                gaps = claim_gaps("\n".join(text_parts), set(called), available, extra_claims)
                if gaps:
                    claims.extend(t for t, _ in gaps)
                    tool, what = gaps[0]
                    messages.append({"role": "user", "content": f"[SnapLab check] Your reply says {what}, but you did not "
                                     f"call {tool} in this turn. If you meant it, call {tool} now. If not, reply with one "
                                     "short line that corrects what you said."})
                    continue
            if final_check and not final and not checked:
                checked = True
                note = final_check(r.content or "")
                if note:
                    claims.append("language")
                    text_parts.pop() if text_parts and text_parts[-1] == r.content else None
                    messages.append({"role": "user", "content": note})
                    continue
            return LoopResult("\n\n".join(text_parts).strip(), "max_steps" if final else "done", step + 1, tin, tout, calls,
                              first_in, step_texts, called, claims)
        stop = False
        shown: list = []
        for c in r.tool_calls:
            if cancel and cancel():
                raise Cancelled()
            try:
                args = json.loads(c["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments must be a JSON object")
            except ValueError:
                args = None          # the executor reports bad arguments back to the model
            called.append(c["name"])
            res = execute(c["name"], args, c["id"])
            if res.record:
                references[c["id"]] = {"record": res.record, "protect": res.protect}
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": fit_tool_result(res, messages, tools, llm, max_tokens)})
            stop = stop or res.stop
            shown.extend(res.images or [])
            if stop:
                break
        if shown:       # tool messages carry text only: images a tool returned follow them as one user message
            messages.append({"role": "user", "content": [{"type": "text", "text": "[SnapLab] Images from the tool results above:"}]
                             + [{"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['data']}"}} for i in shown]})
        if stop:
            return LoopResult("\n\n".join(text_parts).strip(), "ask", step + 1, tin, tout, calls, first_in, step_texts, called, claims)
    return LoopResult("\n\n".join(text_parts).strip(), "max_steps", max_steps, tin, tout, calls, first_in, step_texts, called, claims)
