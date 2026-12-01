"""SnapLab's Markdown as Telegram messages: HTML formatting (the subset Telegram reads), split to fit one message.

Everything that is not a known mark is escaped, so text can never become markup. Telegram refuses a message whose
formatting it cannot read; the caller then sends `plain` instead (telegram.py). A message holds at most 4096
characters; pieces are cut at paragraph, line and word boundaries, and a long code block continues in the next
message as its own block.
"""
from __future__ import annotations

import re

LIMIT = 4096
PIECE = 3900          # what one piece of HTML may use (tags are not counted by Telegram, so this leaves room)

FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+#.-]*)\s*$")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
ITEM = re.compile(r"^(\s*)([-*+•])\s+(.*)$")
NUMBERED = re.compile(r"^(\s*)(\d{1,4}[.)])\s+(.*)$")
QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
TABLE = re.compile(r"^\s*\|.*\|\s*$")
LINK = re.compile(r"\[([^\]\n]+)\]\(((?:https?://|tg://|mailto:)[^\s)<>\"]+)\)")
SAFE_URL = re.compile(r"^(?:https?://|tg://|mailto:)[^\s<>\"]+$")


def units(text: str) -> int:
    """Length as Telegram counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def attr(text: str) -> str:
    return escape(text).replace('"', "&quot;")


def inline(text: str) -> str:
    """One line of Markdown as Telegram HTML: `code`, **bold**, *italic*, ~~struck~~, [links](https://...)."""
    keep: list[str] = []

    def hold(html: str) -> str:
        keep.append(html)
        return f"\x00{len(keep) - 1}\x00"
    s = str(text).replace("\x00", "")
    s = re.sub(r"`([^`\n]+)`", lambda m: hold("<code>" + escape(m.group(1)) + "</code>"), s)
    s = LINK.sub(lambda m: hold(f'<a href="{attr(m.group(2))}">' + escape(m.group(1)) + "</a>"), s)
    s = escape(s)
    s = re.sub(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w])__(?=\S)([^_\n]+?)(?<=\S)__(?![\w])", r"<b>\1</b>", s)
    s = re.sub(r"~~(?=\S)([^~\n]+?)(?<=\S)~~", r"<s>\1</s>", s)
    s = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])", r"<i>\1</i>", s)
    s = re.sub(r"(?<![\w])_(?=[^\s_])([^_\n]+?)(?<=[^\s_])_(?![\w])", r"<i>\1</i>", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], s)


def blocks(text: str) -> list[tuple[str, list[str], str]]:
    """The Markdown cut into blocks: (kind, lines, language). kind: code, table, quote or text (one paragraph)."""
    out: list[tuple[str, list[str], str]] = []
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    para: list[str] = []

    def end_para():
        if para:
            out.append(("text", list(para), ""))
            para.clear()
    while i < len(lines):
        ln = lines[i]
        fence = FENCE.match(ln)
        if fence:
            end_para()
            mark, lang, body = fence.group(1), fence.group(2), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                body.append(lines[i])
                i += 1
            i += 1                                   # the closing fence (or the end of the text)
            out.append(("code", body, lang))
            continue
        if TABLE.match(ln):
            end_para()
            rows = []
            while i < len(lines) and TABLE.match(lines[i]):
                rows.append(lines[i].strip())
                i += 1
            out.append(("table", rows, ""))
            continue
        if QUOTE.match(ln):
            end_para()
            rows = []
            while i < len(lines) and QUOTE.match(lines[i]):
                rows.append(QUOTE.match(lines[i]).group(1))
                i += 1
            out.append(("quote", rows, ""))
            continue
        if not ln.strip():
            end_para()
        else:
            para.append(ln)
        i += 1
    end_para()
    return out


def line_html(ln: str) -> str:
    if RULE.match(ln):
        return "──────"
    m = HEADING.match(ln)
    if m:
        return "<b>" + inline(m.group(1)) + "</b>"
    m = ITEM.match(ln)
    if m:
        return " " * min(len(m.group(1).replace("\t", "  ")), 8) + "• " + inline(m.group(3))
    m = NUMBERED.match(ln)
    if m:
        return " " * min(len(m.group(1).replace("\t", "  ")), 8) + escape(m.group(2)) + " " + inline(m.group(3))
    return inline(ln)


def block_html(kind: str, lines: list[str], lang: str = "") -> str:
    if kind == "code":
        code = escape("\n".join(lines))
        if lang and re.fullmatch(r"[\w+#.-]{1,30}", lang):
            return f'<pre><code class="language-{attr(lang)}">{code}</code></pre>'
        return f"<pre>{code}</pre>"
    if kind == "table":
        return "<pre>" + escape("\n".join(lines)) + "</pre>"
    if kind == "quote":
        return "<blockquote>" + "\n".join(inline(x) for x in lines) + "</blockquote>"
    return "\n".join(line_html(x) for x in lines)


def block_plain(kind: str, lines: list[str]) -> str:
    if kind in ("code", "table"):
        return "\n".join(lines)
    if kind == "quote":
        return "\n".join("> " + x for x in lines)
    return "\n".join(plain_line(x) for x in lines)


def plain_line(ln: str) -> str:
    """A line without Markdown marks: what is sent when Telegram refuses the formatting."""
    s = LINK.sub(lambda m: f"{m.group(1)} ({m.group(2)})", ln)
    m = HEADING.match(s)
    if m:
        s = m.group(1)
    m = ITEM.match(s)
    if m:
        s = m.group(1) + "• " + m.group(3)
    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    return s


def to_html(text: str) -> str:
    return "\n\n".join(block_html(*b) for b in blocks(text))


def to_plain(text: str) -> str:
    return "\n\n".join(block_plain(k, ls) for k, ls, _ in blocks(text))


def _cut_text(text: str, limit: int, measure=units) -> list[str]:
    """A long line cut at spaces (anywhere inside a word longer than a message) into parts whose measure (units of
    the text, or of its HTML) is at most `limit`."""
    out, rest = [], text
    while rest:
        if measure(rest) <= limit:
            out.append(rest)
            break
        lo, hi = 1, len(rest)                    # the longest start that fits (a few measures, not one per word)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if measure(rest[:mid]) <= limit:
                lo = mid
            else:
                hi = mid - 1
        space = max(rest.rfind(" ", 0, lo), rest.rfind("\n", 0, lo))
        if space > lo // 2 and measure(rest[:space + 1]) <= limit:
            lo = space + 1                       # end at a space when one is near
        out.append(rest[:lo])
        rest = rest[lo:]
    return [x for x in out if x]


def _pieces(kind: str, lines: list[str], lang: str, limit: int) -> list[tuple[str, list[str], str]]:
    """A block whose HTML is too long, as several blocks of the same kind that each fit."""
    out: list[tuple[str, list[str], str]] = []
    cur: list[str] = []
    for ln in lines:
        trial = cur + [ln]
        if cur and units(block_html(kind, trial, lang)) > limit:
            out.append((kind, cur, lang))
            cur, trial = [], [ln]
        if units(block_html(kind, trial, lang)) > limit:        # one line alone is too long
            for part in _cut_text(ln, limit, lambda x: units(block_html(kind, [x], lang))):
                out.append((kind, [part], lang))
            continue
        cur = trial
    if cur:
        out.append((kind, cur, lang))
    return out


def _strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&amp;", "&")


def split(text: str, limit: int = PIECE, head: str = "") -> list[tuple[str, str]]:
    """The message as pieces [(html, plain)], each within one Telegram message. head (HTML, already escaped) starts
    the first piece, for example the bot's name in a group."""
    room = limit - (units(head) + 1 if head else 0)
    items: list[tuple[str, list[str], str]] = []
    for kind, lines, lang in blocks(text):
        if units(block_html(kind, lines, lang)) > room:
            items.extend(_pieces(kind, lines, lang, room))
        else:
            items.append((kind, lines, lang))
    pieces: list[tuple[str, str]] = []
    html: list[str] = []
    plain: list[str] = []
    gap = "\n\n"
    for kind, lines, lang in items:
        h, p = block_html(kind, lines, lang), block_plain(kind, lines)
        if html and units(gap.join([*html, h])) > room:
            pieces.append((gap.join(html), gap.join(plain)))
            html, plain = [], []
        html.append(h)
        plain.append(p)
    if html:
        pieces.append((gap.join(html), gap.join(plain)))
    if head:
        first = pieces[0] if pieces else ("", "")
        pieces[:1] = [((head + "\n" + first[0]).strip(), (_strip_tags(head) + "\n" + first[1]).strip())]
    out: list[tuple[str, str]] = []
    for h, p in pieces:
        if units(p) > LIMIT:                    # rare: the plain form came out longer than its HTML
            out.extend((escape(x), x) for x in _cut_text(p, LIMIT))
        elif h.strip() or p.strip():
            out.append((h, p))
    return out
