"""Best-effort, secret-filtered records of complete and interrupted model streams.

data/qwen_log/<day>.jsonl (replies) and wire-<day>.jsonl (raw streams of SnapCode calls), one file per local day.
Days older than config qwen_log.keep_days (30 by default; 0 keeps every day) are removed once a day (2026-12-02:
until then the files only grew). qwen_log.enabled false writes nothing."""
from contextvars import ContextVar
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import threading

caller_id = ContextVar('qwen_caller_id', default='')
caller_bot = ContextVar('qwen_caller_bot', default='')      # the bot whose turn makes the call (usage "by bot")
_lock = threading.Lock()
_pruned: dict = {}                  # folder -> the day it was last pruned
DAY_FILE = re.compile(r'^(?:wire-)?(\d{4}-\d{2}-\d{2})\.jsonl$')


class QwenLog:
    def __init__(self, data_dir, guard, enabled=True, keep_days=30):
        self.folder = Path(data_dir) / 'qwen_log'
        self.guard = guard
        self.enabled = enabled
        try:
            self.keep_days = max(0, int(keep_days or 0))
        except (TypeError, ValueError):
            self.keep_days = 30

    @classmethod
    def from_config(cls, cfg: dict, guard):
        conf = cfg.get('qwen_log') or {}
        return cls(cfg['data_dir'], guard, conf.get('enabled', True), conf.get('keep_days', 30))

    def prune(self, today: date | None = None) -> list[str]:
        """Remove the day files older than keep_days. Called with the store lock of this module held."""
        today = today or datetime.now().astimezone().date()
        if not self.keep_days:
            return []
        oldest = today - timedelta(days=self.keep_days)
        gone = []
        try:
            files = list(self.folder.iterdir()) if self.folder.is_dir() else []
        except OSError:
            return []
        for f in files:
            m = DAY_FILE.match(f.name)
            try:
                if m and date.fromisoformat(m.group(1)) < oldest:
                    f.unlink()
                    gone.append(f.name)
            except (OSError, ValueError):
                pass
        return gone

    def _file(self, prefix: str, now: datetime) -> Path:
        """The day's file; the folder is pruned once a day. Call with _lock held."""
        key = str(self.folder)
        if _pruned.get(key) != now.date():
            _pruned[key] = now.date()
            self.prune(now.date())
        self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder / (prefix + now.strftime('%Y-%m-%d') + '.jsonl')

    def write(self, kind, ident, model, reply):
        if not self.enabled:   # every model (2026-12-10: Snapscribe's endpoint now names it snapscribe-v1.2)
            return
        try:
            now = datetime.now().astimezone()
            record = dict(timestamp=now.isoformat(), caller_type=kind, caller_id=ident,
                          model=model, reasoning=reply.reasoning, content=reply.content,
                          tool_calls=reply.tool_calls, input_tokens=reply.input_tokens,
                          output_tokens=reply.output_tokens, finished=reply.finished)
            record['reasoning_tokens'] = getattr(reply, 'reasoning_tokens', None)
            record['finish_reason'] = getattr(reply, 'finish_reason', '')
            line = self.guard.clean(json.dumps(record, ensure_ascii=False)) + '\n'
            with _lock:
                with self._file('', now).open('a', encoding='utf-8', newline='') as f:
                    f.write(line)
        except Exception:
            pass  # Recording must never prevent a reply or tool call.

    def wire(self, ident, request_id, phase, **data):
        """Only response bodies and tool schemas, never request headers or credentials."""
        if not self.enabled:
            return
        if data.get('raw'):
            capture = Capture()
            for line in data['raw'].splitlines():
                if line.startswith('data:'):
                    try:
                        capture.observe(json.loads(line[5:].strip()))
                    except (ValueError, TypeError):
                        pass
            joined = capture.reply.content + capture.reply.reasoning + ''.join(c['arguments'] for c in capture.reply.tool_calls)
            if self.guard.contains(joined):
                data['raw'] = '[Raw stream withheld because reconstructed content contains a credential.]'
        now = datetime.now().astimezone()
        record = dict(timestamp=now.isoformat(), caller_id=ident, request_id=request_id, phase=phase, **data)
        line = self.guard.clean(json.dumps(record, ensure_ascii=False)) + '\n'
        with _lock:
            with self._file('wire-', now).open('a', encoding='utf-8', newline='') as f:
                f.write(line)


class WireResponse:
    def __init__(self, response):
        self.response = response
        self.lines = []

    def __iter__(self):
        for raw in self.response:
            self.lines.append(raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw))
            yield raw

    def close(self):
        self.response.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Capture:
    """Observe raw SSE before the UI can disconnect; retain partial tool arguments."""
    def __init__(self):
        from .llm import Reply
        self.reply = Reply(finished=False)
        self.calls = {}

    def observe(self, event):
        from .provider_protocol import tool_fragments
        r = self.reply
        u = event.get('usage') or {}
        r.input_tokens = u.get('prompt_tokens') or r.input_tokens
        r.output_tokens = u.get('completion_tokens') or r.output_tokens
        for choice in event.get('choices') or []:
            d = choice.get('delta') or {}
            r.reasoning += d.get('reasoning_content') or d.get('reasoning') or ''
            r.content += d.get('content') or ''
            r.finished = choice.get('finish_reason') in ('stop', 'tool_calls', 'function_call') or r.finished
            if choice.get('finish_reason'):
                r.finish_reason = choice['finish_reason']
            for tc in tool_fragments(d):
                c = self.calls.setdefault(tc.get('index', 0), dict(name='', arguments=''))
                fn = tc.get('function') or {}
                c['name'] += fn.get('name') or ''
                c['arguments'] += fn.get('arguments') or ''
        r.tool_calls = list(self.calls.values())
