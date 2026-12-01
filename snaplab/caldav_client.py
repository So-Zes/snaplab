"""Calendars for bots that work without registering anything: CalDAV with an app password (iCloud, Fastmail,
Nextcloud and most other providers), and a calendar's private iCal address for reading (Google Calendar's "secret
address in iCal format", Outlook's published calendar). Standard library only.

Google's own CalDAV takes OAuth only, so Google Calendar is read through its iCal address here, or fully through the
Google Calendar connector (connector_catalog.py). CalDAV servers expand repeating events themselves (calendar-query
with <C:expand>); for an iCal address SnapLab expands the common repeat rules (daily, weekly with days, monthly and
yearly; INTERVAL, COUNT, UNTIL, EXDATE).
"""
from __future__ import annotations

import base64
import datetime as dt
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

from .provider_protocol import open_request

TIMEOUT_S = 60
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "a": "http://apple.com/ns/ical/"}
PRESETS = {
    "icloud": {"label": "iCloud", "url": "https://caldav.icloud.com/", "help": "https://support.apple.com/en-us/102525"},
    "fastmail": {"label": "Fastmail", "url": "https://caldav.fastmail.com/dav/",
                 "help": "https://www.fastmail.help/hc/en-us/articles/1500000278342"},
    "nextcloud": {"label": "Nextcloud", "url": "https://YOUR-SERVER/remote.php/dav/"},
    "other": {"label": "Other (CalDAV)", "url": ""},
    "ics": {"label": "iCal address (read only)", "url": ""},
}


class CalendarError(ValueError):
    """A readable reason (never the password or the private address)."""


# ------------------------------------------------------------------ iCalendar text

def unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", str(text or "")).replace("\r\n", "\n").split("\n")


def unescape(value: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


def escape(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def fold(line: str) -> str:
    out, raw = [], line.encode("utf-8")
    while len(raw) > 74:
        cut = 74
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:      # never inside a UTF-8 character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = b" " + raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n".join(out)


def parse_prop(line: str) -> tuple[str, dict, str]:
    """"DTSTART;TZID=Asia/Tokyo:20261202T100000" -> ("DTSTART", {"TZID": "Asia/Tokyo"}, "20261202T100000")."""
    head, _, value = line.partition(":")
    # a parameter value may be quoted and hold a colon
    m = re.match(r'^([^;:]+)((?:;[^;:=]+=(?:"[^"]*"|[^;:]*))*):(.*)$', line)
    if m:
        head_name, params_raw, value = m.group(1), m.group(2), m.group(3)
    else:
        head_name, params_raw = head.split(";")[0], ";".join(head.split(";")[1:])
    params = {}
    for k, v in re.findall(r';([^;:=]+)=("[^"]*"|[^;:]*)', params_raw or ""):
        params[k.upper()] = v.strip('"')
    return head_name.upper(), params, value


def _zone(name: str | None):
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - unknown zone or no tz database on this PC
        return None


def parse_time(value: str, params: dict) -> tuple[dt.datetime | dt.date, bool]:
    """(a datetime with a zone, or a date for an all-day value, all_day)."""
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        return dt.date(int(v[:4]), int(v[4:6]), int(v[6:8])), True
    m = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", v)
    if not m:
        raise CalendarError(f"unreadable time {v!r}")
    t = dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    if m.group(3):
        return t.replace(tzinfo=dt.timezone.utc), False
    zone = _zone(params.get("TZID"))
    return (t.replace(tzinfo=zone) if zone else t.astimezone()), False       # floating time: this PC's zone


def parse_events(text: str) -> list[dict]:
    """Every VEVENT of a calendar text: {uid, summary, start, end, all_day, location, description, rrule, exdates,
    recurrence_id, status}."""
    events, cur, depth = [], None, 0
    for line in unfold(text):
        if not line:
            continue
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            cur, depth = {"exdates": []}, 0
            continue
        if cur is None:
            continue
        if upper.startswith("BEGIN:"):
            depth += 1                     # VALARM inside the event
            continue
        if upper.startswith("END:"):
            if upper == "END:VEVENT" and depth == 0:
                events.append(cur)
                cur = None
            else:
                depth = max(0, depth - 1)
            continue
        if depth:
            continue
        name, params, value = parse_prop(line)
        try:
            if name in ("DTSTART", "DTEND"):
                cur[name.lower()], cur["all_day" if name == "DTSTART" else "_end_all_day"] = parse_time(value, params)
            elif name == "DURATION":
                cur["duration"] = value
            elif name == "RECURRENCE-ID":
                cur["recurrence_id"], _ = parse_time(value, params)
            elif name == "EXDATE":
                for part in value.split(","):
                    cur["exdates"].append(parse_time(part, params)[0])
            elif name in ("SUMMARY", "LOCATION", "DESCRIPTION", "UID", "STATUS", "RRULE", "URL"):
                cur[name.lower()] = unescape(value) if name not in ("RRULE",) else value
        except CalendarError:
            continue
    for e in events:
        if "dtend" not in e and "dtstart" in e:
            e["dtend"] = _plus_duration(e["dtstart"], e.get("duration"), e.get("all_day"))
    return [e for e in events if "dtstart" in e]


def _plus_duration(start, duration: str | None, all_day: bool):
    m = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", str(duration or ""))
    if m and any(m.groups()):
        w, d, h, mi, s = (int(x or 0) for x in m.groups())
        return start + dt.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return start + dt.timedelta(days=1) if all_day else start


def _as_dt(value) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value
    return dt.datetime(value.year, value.month, value.day).astimezone()


def iso(value) -> str:
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="minutes")
    return value.isoformat()


# ------------------------------------------------------------------ repeating events (for iCal addresses)

DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _add_months(d, months: int):
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    try:
        return d.replace(year=y, month=m)
    except ValueError:
        return None                      # the 31st in a shorter month: no event that month (RFC 5545)


def expand(event: dict, start: dt.datetime, end: dt.datetime, max_items: int = 5000) -> list[dict]:
    """Occurrences of one event between start and end. Rules SnapLab cannot read give the first occurrence only."""
    first = event["dtstart"]
    length = _as_dt(event["dtend"]) - _as_dt(first)
    rule = dict(p.split("=", 1) for p in str(event.get("rrule") or "").split(";") if "=" in p)
    out = []

    def keep(s):
        e_ = s + length if isinstance(s, dt.datetime) else s + length
        if _as_dt(s) < end and _as_dt(e_) > start and not any(_as_dt(x) == _as_dt(s) for x in event.get("exdates") or []):
            out.append({**event, "dtstart": s, "dtend": e_})

    freq = rule.get("FREQ")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        keep(first)
        return out
    interval = max(1, int(rule.get("INTERVAL", "1") or 1))
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    until = None
    if rule.get("UNTIL"):
        try:
            until, _ = parse_time(rule["UNTIL"], {})
            until = _as_dt(until)
        except CalendarError:
            until = None
    bydays = [d[-2:] for d in rule.get("BYDAY", "").split(",") if d[-2:] in DAYS] if freq == "WEEKLY" else []
    n, made, step = 0, 0, 0
    while made < max_items:
        if freq == "DAILY":
            cands = [first + dt.timedelta(days=interval * step)]
        elif freq == "WEEKLY":
            base = first + dt.timedelta(weeks=interval * step)
            if bydays:
                monday = base - dt.timedelta(days=base.weekday())
                cands = sorted(monday + dt.timedelta(days=DAYS.index(d)) for d in bydays)
                cands = [c for c in cands if _as_dt(c) >= _as_dt(first)]
            else:
                cands = [base]
        elif freq == "MONTHLY":
            cands = [c for c in [_add_months(first, interval * step)] if c is not None]
        else:
            cands = [c for c in [_add_months(first, 12 * interval * step)] if c is not None]
        step += 1
        stop = False
        for c in cands:
            if until is not None and _as_dt(c) > until:
                stop = True
                break
            n += 1
            if count is not None and n > count:
                stop = True
                break
            keep(c)
            made += 1
        if stop or (cands and _as_dt(cands[-1]) >= end) or step > 50000:
            break
    return out


def view(e: dict, calendar: str = "") -> dict:
    out = {"summary": e.get("summary") or "(no title)", "start": iso(e["dtstart"]), "end": iso(e["dtend"]),
           "all_day": bool(e.get("all_day"))}
    for key in ("location", "description", "status", "url"):
        if e.get(key):
            out[key] = e[key][:2000] if key == "description" else e[key]
    if e.get("rrule"):
        out["repeats"] = True
    if e.get("href"):
        out["event_id"] = e["href"]
    if calendar:
        out["calendar"] = calendar
    return out


def in_range(events: list[dict], start: dt.datetime, end: dt.datetime, calendar: str = "", expand_rules: bool = True) -> list[dict]:
    found = []
    overridden = {(e.get("uid"), _as_dt(e["recurrence_id"])) for e in events if e.get("recurrence_id")}
    for e in events:
        if e.get("recurrence_id"):
            items = [e] if _as_dt(e["dtstart"]) < end and _as_dt(e["dtend"]) > start else []
        elif e.get("rrule") and expand_rules:
            items = [x for x in expand(e, start, end) if (e.get("uid"), _as_dt(x["dtstart"])) not in overridden]
        else:
            items = [e] if _as_dt(e["dtstart"]) < end and _as_dt(e["dtend"]) > start else []
        found += items
    found.sort(key=lambda x: _as_dt(x["dtstart"]))
    return [view(x, calendar) for x in found]


def event_text(*, uid: str, summary: str, start, end, all_day: bool, location: str = "", description: str = "") -> str:
    def stamp(v, all_day_):
        if all_day_:
            return ";VALUE=DATE:" + v.strftime("%Y%m%d")
        return ":" + v.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//SnapLab//Connectors//EN", "BEGIN:VEVENT", f"UID:{uid}",
             "DTSTAMP:" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
             "DTSTART" + stamp(start, all_day), "DTEND" + stamp(end, all_day), "SUMMARY:" + escape(summary)]
    if location:
        lines.append("LOCATION:" + escape(location))
    if description:
        lines.append("DESCRIPTION:" + escape(description))
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(fold(x) for x in lines) + "\r\n"


def when(value: str, *, all_day: bool = False):
    """A time the bot gave: "2026-12-02", "2026-12-02T10:00" (this PC's zone) or with an offset."""
    text = str(value or "").strip()
    if not text:
        raise CalendarError("give a start time")
    if all_day or re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return dt.date.fromisoformat(text[:10])
        except ValueError:
            raise CalendarError(f"unreadable date {text!r}; use YYYY-MM-DD") from None
    try:
        t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise CalendarError(f"unreadable time {text!r}; use YYYY-MM-DDTHH:MM") from None
    return t if t.tzinfo else t.astimezone()


def replace_props(text: str, changes: dict) -> str:
    """Change SUMMARY, DTSTART, DTEND, LOCATION and DESCRIPTION of the first VEVENT; other lines stay as they are."""
    lines, out, inside, depth, done = unfold(text), [], False, 0, set()
    for line in lines:
        upper = line.upper()
        if upper == "BEGIN:VEVENT" and not done:
            inside, depth = True, 0
            out.append(line)
            continue
        if inside:
            if upper.startswith("BEGIN:"):
                depth += 1
            elif upper.startswith("END:"):
                if upper == "END:VEVENT" and depth == 0:
                    for key, value in changes.items():
                        if key not in done and value is not None:
                            out.append(value)
                    done.update(changes)
                    inside = False
                else:
                    depth -= 1
            elif depth == 0:
                name = parse_prop(line)[0]
                if name == "DURATION" and "DTEND" in changes:
                    continue
                if name in changes:
                    if name not in done and changes[name] is not None:
                        out.append(changes[name])
                    done.add(name)
                    continue
        out.append(line)
    return "\r\n".join(fold(x) for x in out if x != "") + "\r\n"


# ------------------------------------------------------------------ CalDAV

def _host_ok(a: str, b: str) -> bool:
    """Credentials follow a redirect only within the same site (iCloud sends you to pNN-caldav.icloud.com)."""
    ha, hb = (urllib.parse.urlsplit(a).hostname or ""), (urllib.parse.urlsplit(b).hostname or "")
    return ".".join(ha.split(".")[-2:]) == ".".join(hb.split(".")[-2:])


class CalDAV:
    def __init__(self, url: str, username: str = "", password: str = "", *, timeout: float = TIMEOUT_S):
        u = urllib.parse.urlsplit(str(url or "").strip())
        if u.scheme not in ("https", "http") or not u.netloc:
            raise CalendarError("enter the calendar server's https:// address")
        if u.scheme == "http" and (u.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
            raise CalendarError("use the https:// address (a password must not cross the Internet unencrypted)")
        self.url, self.username, self.password, self.timeout = url.strip(), username, password, timeout

    def request(self, method: str, url: str, body: str | None = None, *, depth: str | None = None,
                headers: dict | None = None) -> tuple[int, dict, str]:
        first = url
        for _ in range(6):
            h = {"User-Agent": "SnapLab", **(headers or {})}
            if body is not None:
                h.setdefault("Content-Type", "application/xml; charset=utf-8")
            if depth is not None:
                h["Depth"] = depth
            if self.username and _host_ok(first, url):
                h["Authorization"] = "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
            req = urllib.request.Request(url, data=body.encode("utf-8") if body is not None else None, headers=h, method=method)
            try:
                with open_request(req, timeout=self.timeout) as resp:
                    return resp.status, dict(resp.headers), resp.read(20_000_000).decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code in (301, 302, 307, 308) and e.headers.get("Location"):
                    url = urllib.parse.urljoin(url, e.headers["Location"])
                    continue
                if e.code in (401, 403):
                    raise CalendarError("the calendar server refused the user name or app password") from None
                try:
                    text = e.read(200_000).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    text = ""
                return e.code, dict(e.headers or {}), text
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise CalendarError(f"the calendar server is not reachable ({getattr(e, 'reason', e)})") from None
        raise CalendarError("the calendar server redirects in a circle")

    def _propfind(self, url: str, props: str, depth: str = "0") -> list[tuple[str, ET.Element]]:
        body = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
                f'xmlns:a="http://apple.com/ns/ical/"><d:prop>{props}</d:prop></d:propfind>')
        status, _, text = self.request("PROPFIND", url, body, depth=depth)
        if status != 207:
            raise CalendarError(f"the calendar server answered HTTP {status} (is this a CalDAV address?)")
        return self._responses(text, url)

    @staticmethod
    def _responses(text: str, base: str) -> list[tuple[str, ET.Element]]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            raise CalendarError("the calendar server sent an unreadable answer") from None
        out = []
        for r in root.findall("d:response", NS):
            href = (r.findtext("d:href", default="", namespaces=NS) or "").strip()
            out.append((urllib.parse.urljoin(base, href), r))
        return out

    def _href_prop(self, url: str, tag: str) -> str | None:
        """The address inside one property, for example d:current-user-principal."""
        for _, r in self._propfind(url, f"<{tag}/>"):
            el = r.find(f".//{tag}/d:href", NS)
            if el is not None and (el.text or "").strip():
                return urllib.parse.urljoin(url, el.text.strip())
        return None

    def home(self) -> str:
        principal = self._href_prop(self.url, "d:current-user-principal") or self.url
        return self._href_prop(principal, "c:calendar-home-set") or principal

    def calendars(self) -> list[dict]:
        home = self.home()
        out = []
        for href, r in self._propfind(home, "<d:resourcetype/><d:displayname/><c:supported-calendar-component-set/>"
                                            "<a:calendar-color/><d:current-user-privilege-set/>", depth="1"):
            if r.find(".//d:resourcetype/c:calendar", NS) is None:
                continue
            comps = [c.get("name") for c in r.findall(".//c:supported-calendar-component-set/c:comp", NS)]
            if comps and "VEVENT" not in comps:
                continue                            # task lists and reminders
            name = r.findtext(".//d:displayname", default="", namespaces=NS) or href.rstrip("/").rsplit("/", 1)[-1]
            privs = [p.tag.split("}")[-1] for p in r.findall(".//d:current-user-privilege-set/d:privilege/*", NS)]
            out.append({"id": href, "name": name, **({"read_only": True} if privs and not {"write", "write-content", "all"} & set(privs) else {})})
        if not out:
            raise CalendarError("no calendars were found at this address")
        return out

    def events(self, calendar: str, start: dt.datetime, end: dt.datetime) -> list[dict]:
        s, e = (x.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") for x in (start, end))
        body = ('<?xml version="1.0" encoding="utf-8"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                f'<d:prop><d:getetag/><c:calendar-data><c:expand start="{s}" end="{e}"/></c:calendar-data></d:prop>'
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                f'<c:time-range start="{s}" end="{e}"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
        status, _, text = self.request("REPORT", calendar, body, depth="1")
        if status != 207:
            raise CalendarError(f"the calendar server could not list events (HTTP {status})")
        found = []
        for href, r in self._responses(text, calendar):
            data = r.findtext(".//c:calendar-data", default="", namespaces=NS)
            for ev in parse_events(data):
                ev["href"] = href
                found.append(ev)
        return found

    def get(self, href: str) -> tuple[str, str]:
        status, headers, text = self.request("GET", href)
        if status != 200:
            raise CalendarError(f"there is no event {href} (HTTP {status})")
        return text, headers.get("ETag") or headers.get("Etag") or ""

    def put(self, href: str, text: str, *, etag: str = "", new: bool = False) -> None:
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if new:
            headers["If-None-Match"] = "*"
        elif etag:
            headers["If-Match"] = etag
        status, _, _ = self.request("PUT", href, text, headers=headers)
        if status not in (200, 201, 204):
            raise CalendarError(f"the calendar server did not save the event (HTTP {status})"
                                + (": it changed meanwhile; read it again" if status == 412 else ""))

    def delete(self, href: str) -> None:
        status, _, _ = self.request("DELETE", href)
        if status not in (200, 204, 404):
            raise CalendarError(f"the calendar server did not delete the event (HTTP {status})")

    def create(self, calendar: str, **fields) -> dict:
        uid = f"{uuid.uuid4()}@snaplab"
        href = calendar.rstrip("/") + "/" + uid.replace("@", "-") + ".ics"
        self.put(href, event_text(uid=uid, **fields), new=True)
        return {"event_id": href, "uid": uid}


def fetch_ics(url: str, *, timeout: float = TIMEOUT_S) -> str:
    """The text of a private iCal address (webcal:// is https://)."""
    url = re.sub(r"^webcals?://", "https://", str(url or "").strip(), flags=re.I)
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("https", "http") or not u.netloc:
        raise CalendarError("enter the calendar's iCal address (https://...ics)")
    req = urllib.request.Request(url, headers={"User-Agent": "SnapLab", "Accept": "text/calendar, */*"})
    try:
        with open_request(req, timeout=timeout) as resp:
            text = resp.read(30_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 307, 308) and e.headers.get("Location"):
            return fetch_ics(urllib.parse.urljoin(url, e.headers["Location"]), timeout=timeout)
        raise CalendarError(f"the calendar address answered HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise CalendarError(f"the calendar address is not reachable ({getattr(e, 'reason', e)})") from None
    if "BEGIN:VCALENDAR" not in text[:2000].upper():
        raise CalendarError("this address does not give a calendar (iCal text)")
    return text
