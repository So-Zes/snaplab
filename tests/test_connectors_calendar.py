"""Connectors, part 3: calendars. CalDAV with an app password and a private iCal address, against local fakes."""
import datetime as dt
import json
import unittest

import helpers  # noqa: F401 - puts the repository on sys.path
from fake_connectors import AppMixin, FakeCalDAV, FakeICS
from snaplab import caldav_client, connector_tools, connectors
from snaplab.plugins import PluginContext

WEEKLY = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:standup\r\nDTSTART;TZID=Asia/Tokyo:20261130T100000\r\n"
          "DTEND;TZID=Asia/Tokyo:20261130T103000\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=6\r\n"
          "EXDATE;TZID=Asia/Tokyo:20261202T100000\r\nSUMMARY:Stand-up\\, team\r\nLOCATION:Room 3\r\n"
          "BEGIN:VALARM\r\nTRIGGER:-PT5M\r\nEND:VALARM\r\nEND:VEVENT\r\n"
          "BEGIN:VEVENT\r\nUID:trip\r\nDTSTART;VALUE=DATE:20261203\r\nDTEND;VALUE=DATE:20261205\r\nSUMMARY:Trip to Osaka\r\n"
          "END:VEVENT\r\nEND:VCALENDAR\r\n")


class ICalTest(unittest.TestCase):
    def test_parse_expand_and_write(self):
        events = caldav_client.parse_events(WEEKLY)
        self.assertEqual(events[0]["summary"], "Stand-up, team")
        start, end = dt.datetime(2026, 11, 29, tzinfo=dt.timezone.utc), dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
        found = caldav_client.in_range(events, start, end)
        stand = [e["start"] for e in found if e["summary"].startswith("Stand")]
        self.assertEqual(stand, ["2026-11-30T10:00+09:00", "2026-12-07T10:00+09:00", "2026-12-09T10:00+09:00",
                                 "2026-12-14T10:00+09:00", "2026-12-16T10:00+09:00"])      # 6 by COUNT, one excluded
        trip = next(e for e in found if e["summary"] == "Trip to Osaka")
        self.assertEqual((trip["start"], trip["end"], trip["all_day"]), ("2026-12-03", "2026-12-05", True))
        text = caldav_client.event_text(uid="u1", summary="会議, 大事" * 10, start=caldav_client.when("2026-12-02T10:00+09:00"),
                                        end=caldav_client.when("2026-12-02T11:00+09:00"), all_day=False, location="Tokyo")
        self.assertTrue(all(len(line.encode("utf-8")) <= 75 for line in text.split("\r\n")))
        again = caldav_client.parse_events(text)[0]
        self.assertEqual(again["summary"], "会議, 大事" * 10)
        self.assertEqual(again["dtstart"], dt.datetime(2026, 12, 2, 1, 0, tzinfo=dt.timezone.utc))
        changed = caldav_client.replace_props(text, {"SUMMARY": "SUMMARY:New", "LOCATION": None})
        self.assertEqual(caldav_client.parse_events(changed)[0].get("location"), None)
        self.assertEqual(caldav_client.parse_events(changed)[0]["summary"], "New")

    def test_monthly_yearly_until_and_daily(self):
        def first_starts(rule, start="20260131T090000Z", days=400):
            text = f"BEGIN:VEVENT\r\nUID:x\r\nDTSTART:{start}\r\nDTEND:{start}\r\nRRULE:{rule}\r\nSUMMARY:x\r\nEND:VEVENT\r\n"
            s = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
            return [e["start"][:10] for e in caldav_client.in_range(caldav_client.parse_events(text), s, s + dt.timedelta(days=days))]
        self.assertEqual(first_starts("FREQ=MONTHLY;COUNT=4"), ["2026-01-31", "2026-03-31", "2026-05-31", "2026-07-31"])
        self.assertEqual(first_starts("FREQ=DAILY;INTERVAL=2;UNTIL=20260206T000000Z"), ["2026-01-31", "2026-02-02", "2026-02-04"])
        self.assertEqual(first_starts("FREQ=YEARLY", days=800), ["2026-01-31", "2027-01-31", "2028-01-31"])

    def test_addresses_are_checked(self):
        with self.assertRaises(caldav_client.CalendarError):
            caldav_client.CalDAV("http://calendar.example.com/", "u", "p")     # a password over plain http
        caldav_client.CalDAV("http://127.0.0.1:9/", "u", "p")


class CalendarTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.dav = self.fake(FakeCalDAV)
        self.dav.put_event("standup", WEEKLY)

    def ctx(self):
        return PluginContext(app=self.app, bot=self.onboarded["bot"], room=None, session=None, folder=None, lang="en", read_web=False)

    def add(self):
        return connectors.save_account(self.app, {"kind": "calendar", "preset": "other", "url": self.dav.base + "/",
                                                  "username": "sam", "password": "cal-pass-1234"})

    def test_discovery_and_account(self):
        acc = self.add()
        self.assertEqual([c["name"] for c in acc["calendars"]], ["Work"])        # the task list is left out
        self.assertEqual(acc["default"], "%s/dav/calendars/sam/work/" % self.dav.base)
        self.assertNotIn("cal-pass-1234", self.app.store.path(connectors.FILE).read_text(encoding="utf-8"))
        for name in ("calendar_events", "calendar_save_event", "calendar_delete_event"):
            self.assertIn(name, self.app.plugin_tools)
        with self.assertRaises(ValueError):
            connectors.save_account(self.app, {"kind": "calendar", "url": self.dav.base + "/", "username": "sam", "password": "x"})

    def test_bot_reads_creates_changes_and_deletes_events(self):
        self.add()
        ctx = self.ctx()
        listed = json.loads(connector_tools.calendar_events(ctx, start="2026-12-07", end="2026-12-07"))
        self.assertEqual([e["summary"] for e in listed["events"]], ["Stand-up, team"])
        self.assertIn("<c:expand", self.dav.reports[-1])                   # the server expands repeats
        made = json.loads(connector_tools.calendar_save_event(ctx, summary="Dentist", start="2026-12-08T15:00+09:00",
                                                              location="Shibuya"))
        self.assertTrue(made["created"])
        stored, _ = self.dav.events[made["event_id"].replace(self.dav.base, "")]
        self.assertIn("SUMMARY:Dentist", stored)
        self.assertIn("DTEND:20261208T070000Z", stored)                     # an hour when no end is given
        day = json.loads(connector_tools.calendar_events(ctx, start="2026-12-08", days=1))
        dentist = next(e for e in day["events"] if e["summary"] == "Dentist")
        changed = json.loads(connector_tools.calendar_save_event(ctx, event_id=dentist["event_id"], summary="Dentist (moved)",
                                                                 start="2026-12-08T16:00+09:00", end="2026-12-08T17:00+09:00"))
        self.assertTrue(changed["updated"])
        stored, _ = self.dav.events[dentist["event_id"].replace(self.dav.base, "")]
        self.assertIn("SUMMARY:Dentist (moved)", stored)
        self.assertIn("LOCATION:Shibuya", stored)                           # untouched lines stay
        all_day = json.loads(connector_tools.calendar_save_event(ctx, summary="Holiday", start="2026-12-24", all_day=True))
        stored, _ = self.dav.events[all_day["event_id"].replace(self.dav.base, "")]
        self.assertIn("DTSTART;VALUE=DATE:20261224", stored)
        self.assertIn("DTEND;VALUE=DATE:20261225", stored)
        json.loads(connector_tools.calendar_delete_event(ctx, event_id=dentist["event_id"]))
        self.assertNotIn(dentist["event_id"].replace(self.dav.base, ""), self.dav.events)

    def test_private_ical_address_is_read_only(self):
        feed = self.fake(FakeICS, text=WEEKLY)
        acc = connectors.save_account(self.app, {"kind": "calendar", "type": "ics", "url": feed.url, "label": "Google"})
        self.assertNotIn(feed.url, self.app.store.path(connectors.FILE).read_text(encoding="utf-8"))   # the address is the secret
        ctx = self.ctx()
        listed = json.loads(connector_tools.calendar_events(ctx, start="2026-12-03", days=1))
        self.assertEqual([e["summary"] for e in listed["events"]], ["Trip to Osaka"])
        self.assertEqual(listed["events"][0]["calendar"], "Google")
        with self.assertRaises(LookupError):
            connector_tools.calendar_save_event(ctx, summary="x", start="2026-12-03")
        self.assertTrue(acc["read_only"])
        tpl = {t["id"]: t for t in connectors.template_view(self.app)}
        self.assertTrue(tpl["calendar_tomorrow"]["available"])


if __name__ == "__main__":
    unittest.main()
