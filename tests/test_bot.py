"""בדיקות tom-news v3 – הכל עם נתוני דמה. אין שום גישה לרשת: urlopen חסום בכל הבדיקות,
ה-API של Anthropic והשליחה לטלגרם מוחלפים בפונקציות דמה.
הרצה: python3 -m unittest discover -s tests -v"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import news_bot as nb  # noqa: E402
import csp_hash  # noqa: E402

with open(os.path.join(ROOT, "sources.json"), encoding="utf-8") as _f:
    REAL_SOURCES = json.load(_f)
SRC_BY_URL = {s["url"]: s for s in nb.normalize_sources(REAL_SOURCES)}


def il(y, m, d, h, mi=0):
    """זמן בשעון ישראל → UTC."""
    return datetime(y, m, d, h, mi, tzinfo=nb.IL).astimezone(timezone.utc)


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def words(seed):
    """6 מילים ייחודיות – כדי שהסינון המקומי לא יסמן כפילות."""
    h = hashlib.md5(seed.encode()).hexdigest()
    return " ".join(f"מילה{h[i:i + 5]}" for i in range(0, 30, 5))


class Bot:
    """סביבת הרצה מבודדת: תיקייה זמנית, זמן קבוע, fetch/AI/טלגרם מזויפים."""

    def __init__(self, tc, now, settings=None, settings_raw=None, state=None, ai=None, api_key="test-key"):
        self.tc, self.now = tc, now
        self.dir = tempfile.mkdtemp()
        tc.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copy(os.path.join(ROOT, "sources.json"), self.dir)
        if settings_raw is not None:
            with open(os.path.join(self.dir, "settings.json"), "w", encoding="utf-8") as f:
                f.write(settings_raw)
        elif settings is not None:
            write_json(os.path.join(self.dir, "settings.json"), settings)
        if state is None:   # מצב "ותיק" שקט: בלי דוח בריאות / הודעת גרסה / QA
            state = {"seen": {}, "usage": {"version": nb.VERSION, "day": self.il_day(), "cost_reset": nb.COST_RESET,
                                           "health_day": self.il_day(),
                                           "week": now.astimezone(nb.IL).strftime("%G-W%V"),
                                           "w3": {"start": now.isoformat()}}}
        if state is not False:
            write_json(os.path.join(self.dir, "state.json"), state)
        self.ai = ai or (lambda req: {"events": []})
        self.api_key = api_key
        self.fetched, self.ai_calls, self.sent = [], [], []
        self.manual = False   # ריצה מכפתור "סכם עכשיו" (SUMMARIZE_NOW=true)

    def il_day(self):
        return self.now.astimezone(nb.IL).strftime("%Y-%m-%d")

    # ---- דמה ----
    def fetch(self, url, timeout=20):
        self.fetched.append(url)
        s = SRC_BY_URL[url]
        text = f"{s['id']} מדווח {words(url + str(self.now))}"
        when = self.now - timedelta(minutes=5)
        if s["kind"] == "media":
            return (f'<?xml version="1.0"?><rss><channel><item><title>{text}</title>'
                    f'<link>https://example.com/{abs(hash(url))}</link><guid>{url}{self.now}</guid>'
                    f'<pubDate>{format_datetime(when)}</pubDate></item></channel></rss>').encode()
        post = f"{s['id']}/{abs(hash(str(self.now))) % 99999}"
        return (f'<div class="tgme_widget_message_wrap"><div data-post="{post}">'
                f'<div class="tgme_widget_message_text js-message_text">{text}</div>'
                f'<time datetime="{when.isoformat()}"></time></div>').encode()

    def claude(self, api_key, system, user, max_tokens):
        req = {"system": system, "user": json.loads(user), "max_tokens": max_tokens}
        self.ai_calls.append(req)
        out = self.ai(req)
        if isinstance(out, tuple):
            return out
        return json.dumps(out, ensure_ascii=False), 1000, 500, "end_turn"

    def send(self, token, chat, text):
        self.sent.append(text)
        return True

    def run(self):
        now = self.now

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        def no_net(*a, **k):
            raise AssertionError("ניסיון גישה לרשת בבדיקה!")

        env = {"TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "y", "ANTHROPIC_API_KEY": self.api_key,
               "SUMMARIZE_NOW": "true" if self.manual else ""}
        d = self.dir
        with mock.patch.multiple(nb, STATE_FILE=os.path.join(d, "state.json"),
                                 SOURCES_FILE=os.path.join(d, "sources.json"),
                                 SETTINGS_FILE=os.path.join(d, "settings.json"),
                                 DATA_DIR=os.path.join(d, "docs", "data"),
                                 datetime=FakeDT, fetch=self.fetch, claude_request=self.claude,
                                 tg_send=self.send), \
                mock.patch("urllib.request.urlopen", no_net), \
                mock.patch.object(nb.time, "sleep", lambda s: None), \
                mock.patch.dict(os.environ, env):
            nb.main()
        return self

    # ---- קריאת תוצאות ----
    def data(self, name):
        p = os.path.join(self.dir, "docs", "data", name)
        return read_json(p) if os.path.exists(p) else None


    def state(self):
        return read_json(os.path.join(self.dir, "state.json"))

    def summary_calls(self):
        return [c for c in self.ai_calls if c["system"] == nb.SYSTEM_PROMPT]

    def daily_calls(self):
        return [c for c in self.ai_calls if c["system"] == nb.DAILY_PROMPT]


def ai_events(*specs):
    """בונה פונקציית AI: כל spec = (tp, importance, ec). כל אירוע מקבל ידיעה אחת."""
    def f(req):
        items = req["user"]["items"]
        evs = []
        for i, (tp, imp, ec) in enumerate(specs):
            evs.append({"status": "new", "ref": None, "headline": f"כותרת {tp} {i}", "summary": "סיכום",
                        "verified": True, "importance": imp, "tp": tp, "ec": ec,
                        "item_ids": [min(i + 1, len(items))]})
        return {"events": evs, "junk": [], "dup": []}
    return f


NOON = il(2026, 11, 27, 14, 10)  # בתוך חלון סיכום (14:00), מחוץ לחלון הסיכום היומי (22:00)


class TestAiSwitch(unittest.TestCase):
    def test_ai_disabled_zero_api_calls_and_items_marked_seen(self):
        b = Bot(self, NOON, settings={"ai_enabled": False}).run()
        self.assertEqual(b.ai_calls, [])
        self.assertGreater(len(b.state()["seen"]), 0, "הידיעות צריכות להיות מסומנות כנראו")
        self.assertGreater(len(b.fetched), 0)

    def test_ai_disabled_no_daily_even_in_window(self):
        b = Bot(self, il(2026, 11, 27, 8, 10), settings={"ai_enabled": False})
        b.run()
        self.assertEqual(b.ai_calls, [])
        self.assertIsNone(b.data("daily.json"))

    def test_real_claude_request_blocked_in_tests(self):
        """שומר: גם קריאה ישירה ל-API האמיתי לא יוצאת לרשת בבדיקות."""
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("net")):
            with self.assertRaises(AssertionError):
                nb.claude_request("k", "s", "u", 10)


class TestTopics(unittest.TestCase):
    def test_topic_off_sources_not_read_and_events_not_saved(self):
        topics = {t: True for t in nb.TOPICS}
        topics["ביטחון"] = False
        b = Bot(self, NOON, settings={"topics": topics},
                ai=ai_events(("sec", 3, "IL"), ("eco", 2, "US"))).run()
        fetched_ids = {SRC_BY_URL[u]["id"] for u in b.fetched}
        self.assertNotIn("New_security8200", fetched_ids, "מקור שכל הנושאים שלו כבויים לא אמור להיקרא")
        self.assertIn("ynet", fetched_ids, "מקור עם נושא פעיל נוסף ממשיך להיקרא")
        self.assertEqual(len(b.summary_calls()), 1)
        self.assertNotIn("sec", b.summary_calls()[0]["user"]["topics"])
        evs = b.data("events.json")["events"]
        self.assertEqual([e["topic"] for e in evs], ["כלכלה"])
        self.assertEqual(b.sent, [], "אירוע ביטחון דחוף סונן – לא נשלח")

    def test_unknown_topic_kept_only_when_all_topics_on(self):
        b = Bot(self, NOON, ai=ai_events(("zzz", 2, "IL"))).run()
        self.assertEqual(b.data("events.json")["events"][0]["topic"], nb.OTHER_TOPIC)
        topics = {t: True for t in nb.TOPICS}
        topics["עולם"] = False
        b2 = Bot(self, NOON, settings={"topics": topics}, ai=ai_events(("zzz", 2, "IL"))).run()
        self.assertEqual(b2.data("events.json")["events"], [])

    def test_all_topics_off_no_sources_no_ai(self):
        b = Bot(self, NOON, settings={"topics": {t: False for t in nb.TOPICS}}).run()
        self.assertEqual(b.fetched, [])
        self.assertEqual(b.ai_calls, [])

    def test_country_filters(self):
        b = Bot(self, NOON, settings={"source_countries": ["ארה\"ב"], "event_countries": ["ארה\"ב"]},
                ai=ai_events(("eco", 2, "US"), ("sec", 2, "IR"))).run()
        self.assertEqual({SRC_BY_URL[u]["country"] for u in b.fetched}, {"ארה\"ב"})
        evs = b.data("events.json")["events"]
        self.assertEqual([e["ec"] for e in evs], ["ארה\"ב"])

    def test_source_switch_off(self):
        b = Bot(self, NOON, settings={"sources": {"ynet": False, "amitsegal": False}}).run()
        ids = {SRC_BY_URL[u]["id"] for u in b.fetched}
        self.assertFalse(ids & {"ynet", "amitsegal"})
        self.assertIn("BBC", ids)


class TestTelegram(unittest.TestCase):
    def test_only_urgent_sent(self):
        b = Bot(self, NOON, ai=ai_events(("sec", 3, "IL"), ("pol", 2, "IL"), ("eco", 1, "US"))).run()
        self.assertEqual(len(b.sent), 1)
        self.assertIn("🔴", b.sent[0])
        self.assertIn("כותרת sec 0", b.sent[0])
        self.assertEqual(len(b.data("events.json")["events"]), 3, "כל האירועים נשמרים לאתר")

    def test_telegram_disabled_only_system_alerts(self):
        st = {"seen": {}, "usage": {"version": nb.VERSION, "day": "2026-11-27", "health_day": "2026-11-27",
                                    "week": NOON.astimezone(nb.IL).strftime("%G-W%V"),
                                    "w3": {"start": NOON.isoformat()}, "day_calls": 0, "day_cost": 0.0}}
        b = Bot(self, NOON, settings={"telegram_enabled": False}, state=st,
                ai=ai_events(("sec", 3, "IL"))).run()
        self.assertEqual(b.sent, [], "דחוף לא נשלח כשהטלגרם כבוי")
        self.assertEqual(len(b.data("events.json")["events"]), 1, "אבל נשמר לאתר")
        # התראת מערכת (תקרה) – נשלחת גם כשהטלגרם כבוי
        st["usage"]["day_calls"] = nb.MAX_CALLS_PER_DAY
        b2 = Bot(self, NOON, settings={"telegram_enabled": False}, state=st).run()
        self.assertEqual(b2.ai_calls, [])
        self.assertEqual(len(b2.sent), 1)
        self.assertIn("תקרה", b2.sent[0])

    def test_version_notice_is_system_message(self):
        st = {"seen": {}, "usage": {"day": "2026-11-27", "health_day": "2026-11-27",
                                    "week": NOON.astimezone(nb.IL).strftime("%G-W%V"),
                                    "w3": {"start": NOON.isoformat()}}}
        b = Bot(self, NOON, settings={"telegram_enabled": False}, state=st).run()
        self.assertEqual(len(b.sent), 1)
        self.assertIn(nb.SITE_URL, b.sent[0])
        b.now = NOON + timedelta(minutes=30)
        b.sent.clear()
        b.run()
        self.assertEqual(b.sent, [], "הודעת הגרסה נשלחת פעם אחת בלבד")


class TestDaily(unittest.TestCase):
    """סיכום היום: אחרי כל סיכום (7/14/22), פעם אחת בכל חלון."""
    def daily_ai(self, req):
        if req["system"] == nb.DAILY_PROMPT:
            return {"s": "יום עמוס. שני משפטים.", "top": [1, 2, 99, "x"]}
        return ai_events(("sec", 2, "IL"), ("pol", 3, "IL"))(req)

    def test_after_each_slot_once_per_window(self):
        b = Bot(self, il(2026, 11, 27, 11, 0), ai=self.daily_ai)
        b.run()                                   # מחוץ לחלונות – אין כלום
        self.assertEqual(b.ai_calls, [])
        for t, expect in [((14, 5), 1), ((14, 40), 1), ((15, 59), 1), ((19, 0), 1), ((22, 5), 2), ((23, 50), 2)]:
            b.now = il(2026, 11, 27, *t)
            b.run()
            self.assertEqual(len(b.daily_calls()), expect, f"בשעה {t}")
        d = b.data("daily.json")
        self.assertEqual(d["slot"], "22:00")
        self.assertEqual(d["summary"], "יום עמוס. שני משפטים.")
        self.assertTrue(1 <= len(d["top"]) <= 4)
        self.assertTrue(all("h" in e for e in d["top"]))
        b.now = il(2026, 11, 28, 7, 1)            # יום חדש – סיכום בוקר על הלילה
        b.run()
        self.assertEqual(len(b.daily_calls()), 3)
        d = b.data("daily.json")
        self.assertEqual((d["date"], d["slot"]), ("2026-11-28", "07:00"))
        self.assertGreater(d["count"], 0, "סיכום הבוקר כולל את אירועי 7:00")

    def test_daily_runs_after_22_summary_and_counted(self):
        b = Bot(self, il(2026, 11, 27, 22, 5), ai=self.daily_ai).run()
        self.assertEqual([c["system"] for c in b.ai_calls], [nb.SYSTEM_PROMPT, nb.DAILY_PROMPT],
                         "קודם הסיכום של 22:00, אחריו סיכום היום (שכולל אותו)")
        self.assertEqual(b.state()["usage"]["day_calls"], 2)
        self.assertGreater(b.data("daily.json")["count"], 0)

    def test_daily_skipped_when_cap_reached(self):
        st = {"seen": {}, "usage": {"version": nb.VERSION, "day": "2026-11-27", "health_day": "2026-11-27",
                                    "week": "2026-W48", "w3": {"start": il(2026, 11, 27, 22).isoformat()},
                                    "day_cost": nb.MAX_COST_PER_DAY, "cost_reset": nb.COST_RESET}}
        b = Bot(self, il(2026, 11, 27, 22, 5), state=st, ai=self.daily_ai).run()
        self.assertEqual(b.ai_calls, [])

    def test_daily_empty_day_no_ai(self):
        b = Bot(self, il(2026, 11, 27, 22, 5),
                ai=lambda r: {"events": []} if r["system"] == nb.SYSTEM_PROMPT else self.fail("לא אמור לקרוא AI"))
        b.run()
        self.assertEqual(b.daily_calls(), [])
        d = b.data("daily.json")
        self.assertEqual(d["top"], [])
        self.assertEqual(d["count"], 0)

    def test_daily_bad_reply_not_retried(self):
        def ai(req):
            if req["system"] == nb.DAILY_PROMPT:
                return ("לא JSON", 100, 50, "end_turn")
            return ai_events(("sec", 2, "IL"))(req)
        b = Bot(self, il(2026, 11, 27, 22, 5), ai=ai).run()
        b.now = il(2026, 11, 27, 22, 30)
        b.run()
        self.assertEqual(len(b.daily_calls()), 1, "כישלון לא גורר ניסיון חוזר באותו יום")
        self.assertIsNone(b.data("daily.json"))
        self.assertEqual(b.state()["usage"]["day_calls"], 2, "גם הקריאה הכושלת נספרת")


class TestSettingsFile(unittest.TestCase):
    def test_missing(self):
        s, ok = nb.load_settings("/nonexistent/settings.json")
        self.assertTrue(ok)
        self.assertEqual(s, nb.DEFAULT_SETTINGS)

    def test_broken_and_wrong_types(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "s.json")
        for raw in ["{not json", "[]", "null", '"x"']:
            with open(p, "w") as f:
                f.write(raw)
            s, ok = nb.load_settings(p)
            self.assertFalse(ok, raw)
            self.assertEqual(s, nb.DEFAULT_SETTINGS)
        write_json(p, {
            "ai_enabled": "no", "telegram_enabled": False, "topics": {"ביטחון": 0, "כלכלה": False, "zzz": False},
            "source_countries": "ישראל", "event_countries": ["ישראל", 5, ""], "sources": {"ynet": False, "x": 1}})
        s, ok = nb.load_settings(p)
        self.assertFalse(ok)
        self.assertTrue(s["ai_enabled"])
        self.assertFalse(s["telegram_enabled"])
        self.assertTrue(s["topics"]["ביטחון"])
        self.assertFalse(s["topics"]["כלכלה"])
        self.assertNotIn("zzz", s["topics"])
        self.assertEqual(s["source_countries"], [])
        self.assertEqual(s["event_countries"], ["ישראל"])
        self.assertEqual(s["sources"], {"ynet": False})

    def test_full_run_with_broken_settings(self):
        b = Bot(self, NOON, settings_raw="{{{ broken", ai=ai_events(("sec", 3, "IL"))).run()
        self.assertEqual(len(b.summary_calls()), 1)
        self.assertEqual(len(b.sent), 1)
        self.assertFalse(b.data("status.json")["settings_ok"])

    def test_full_run_without_settings(self):
        b = Bot(self, NOON, ai=ai_events(("sec", 2, "IL"))).run()
        self.assertTrue(b.data("status.json")["settings_ok"])


class TestDataAndCost(unittest.TestCase):
    def test_changelog_in_status(self):
        b = Bot(self, NOON).run()
        cl = b.data("status.json")["changelog"]
        self.assertEqual(cl[0]["v"], nb.VERSION, "רשומת CHANGELOG לגרסה הנוכחית חסרה")
        self.assertTrue(cl[0]["date"] and cl[0]["items"])
        self.assertLessEqual(len(cl), nb.CHANGELOG_KEEP)
        self.assertFalse(any("**" in i for c in cl for i in c["items"]))

    def test_changelog_missing_file(self):
        self.assertEqual(nb.read_changelog("/nonexistent.md"), [])

    def test_status_json(self):
        b = Bot(self, NOON, settings={"sources": {"ynet": False}}, ai=ai_events(("sec", 2, "IL"))).run()
        s = b.data("status.json")
        self.assertEqual(s["version"], nb.VERSION)
        self.assertGreater(s["day_cost"], 0)
        self.assertGreater(s["month_estimate"], 0)
        self.assertEqual(len(s["sources"]), len(SRC_BY_URL))
        self.assertFalse(next(x for x in s["sources"] if x["id"] == "ynet")["active"])
        self.assertIn("ישראל", s["source_countries"])

    def test_failed_sources_in_status(self):
        b = Bot(self, NOON)
        orig = b.fetch

        def fetch(url, timeout=20):
            if SRC_BY_URL[url]["id"] == "CNBC":
                raise OSError("down")
            return orig(url, timeout)
        b.fetch = fetch
        b.run()
        self.assertIn("CNBC", b.data("status.json")["failed_sources"])

    def test_event_record_and_prune_and_confirm(self):
        old = {"ref": "aaa111", "t": (NOON - timedelta(days=8)).isoformat(), "h": "ישן", "v": "rumor"}
        rumor = {"ref": "bbb222", "t": (NOON - timedelta(hours=1)).isoformat(), "h": "שמועה", "v": "rumor",
                 "imp": 2, "topic": "ביטחון", "ec": "ישראל"}
        b = Bot(self, NOON, ai=lambda r: {"events": [{"status": "confirmed", "ref": "bbb222", "headline": "אושר",
                                                       "summary": "ס", "verified": True, "importance": "2",
                                                       "tp": "sec", "ec": "il", "item_ids": [1, 999, "x"]}]})
        os.makedirs(os.path.join(b.dir, "docs", "data"))
        write_json(os.path.join(b.dir, "docs", "data", "events.json"), {"events": [old, rumor]})
        b.run()
        evs = b.data("events.json")["events"]
        self.assertNotIn("aaa111", [e["ref"] for e in evs], "אירוע מעל 7 ימים נמחק")
        self.assertEqual(evs[0]["v"], "confirmed")
        self.assertEqual(evs[0]["of"], "bbb222")
        self.assertEqual(evs[0]["imp"], 2)
        self.assertEqual(evs[0]["ec"], "ישראל")
        self.assertEqual(len(evs[0]["src"]), 1)
        self.assertTrue(evs[0]["src"][0]["u"].startswith("https://"))
        self.assertEqual(next(e for e in evs if e["ref"] == "bbb222")["v"], "confirmed")

    def test_unsafe_links_dropped(self):
        rec = nb.build_record({"headline": "h", "importance": 2, "item_ids": [1]},
                              [{"source": "ynet", "kind": "media", "link": "javascript:alert(1)"}], {}, "t")
        self.assertEqual(rec["src"][0]["u"], "")

    def test_garbage_ai_reply_counted_and_pause(self):
        st = {"seen": {}, "usage": {"version": nb.VERSION, "day": "2026-11-27", "health_day": "2026-11-27",
                                    "week": "2026-W48", "w3": {"start": NOON.isoformat()}, "fails": 2}}
        b = Bot(self, NOON, state=st, ai=lambda r: ("בלי JSON", 1000, 4000, "max_tokens")).run()
        u = b.state()["usage"]
        self.assertEqual(len(b.summary_calls()), 2, "ניסיון + ניסיון עם חצי מהידיעות")
        self.assertEqual(u["day_calls"], 2)
        self.assertIn("paused_until", u)
        self.assertEqual(len(b.sent), 1)
        self.assertIn("משהה", b.sent[0])

    def test_events_wrong_shape_no_crash(self):
        for reply in [{"events": "x"}, {"events": [1, None, {"importance": "abc", "tp": "sec"}]}, [1, 2]]:
            b = Bot(self, NOON, ai=lambda r, reply=reply: reply).run()
            self.assertIsNotNone(b.data("events.json"))

    def test_sent_counter_saved(self):
        """באג מ-v2: מונה ההודעות שנשלחו עודכן אחרי השמירה ולכן אבד."""
        b = Bot(self, NOON, ai=ai_events(("sec", 3, "IL"))).run()
        self.assertEqual(b.state()["usage"]["w24"]["sent"], 1)

    def test_first_run(self):
        b = Bot(self, NOON, state=False).run()
        self.assertEqual(b.ai_calls, [])
        self.assertEqual(len(b.sent), 1)
        self.assertIsNotNone(b.data("status.json"))


class TestSchedule(unittest.TestCase):
    """v3.3: סיכום AI רק ב-7/14/22 או ב"סכם עכשיו". בינתיים – איסוף לתור, בלי AI."""
    def test_no_ai_outside_slots_items_queued_then_summarized(self):
        b = Bot(self, il(2026, 11, 27, 11, 0), ai=ai_events(("sec", 2, "IL")))
        b.run()
        self.assertEqual(b.ai_calls, [])
        queued = len(b.state()["pending"])
        self.assertGreater(queued, 0, "הידיעות נשמרות בתור ולא נזרקות")
        b.now = il(2026, 11, 27, 12, 0)
        b.run()
        self.assertEqual(b.ai_calls, [])
        b.now = il(2026, 11, 27, 14, 3)
        b.run()
        self.assertEqual(len(b.summary_calls()), 2, "יותר מ-25 ממתינות – שתי קריאות")
        sent_ids = sum(len(c["user"]["items"]) for c in b.summary_calls())
        self.assertLessEqual(sent_ids, nb.MAX_ITEMS_PER_CALL * nb.SUMMARY_MAX_CALLS)
        self.assertEqual(b.state()["pending"], [], "אחרי סיכום מוצלח התור מתרוקן")

    def test_once_per_slot_and_all_three_slots(self):
        b = Bot(self, il(2026, 11, 27, 7, 0), ai=ai_events(("sec", 2, "IL")))
        b.run()
        runs_with_ai = [(7, 0)] if b.summary_calls() else []
        for t in [(7, 30), (8, 59), (9, 0), (13, 59), (14, 0), (15, 50), (16, 0), (22, 0), (23, 59)]:
            before = len(b.summary_calls())
            b.now = il(2026, 11, 27, *t)
            b.run()
            if len(b.summary_calls()) > before:
                runs_with_ai.append(t)
        self.assertEqual(runs_with_ai, [(7, 0), (14, 0), (22, 0)], "סיכום אחד בכל אחת מ-7/14/22")

    def test_slot_catch_up_within_window_only(self):
        b = Bot(self, il(2026, 11, 27, 8, 40), ai=ai_events(("sec", 2, "IL"))).run()
        self.assertEqual(len(b.summary_calls()), 1, "ריצת 7:00 התפספסה – משלימים עד 9:00")
        b2 = Bot(self, il(2026, 11, 27, 9, 5), ai=ai_events(("sec", 2, "IL"))).run()
        self.assertEqual(b2.ai_calls, [])

    def test_old_queue_items_dropped(self):
        b = Bot(self, il(2026, 11, 27, 23, 30)).run()   # אחרי סיכום 22 (החלון פתוח עד 24) – נכנסות לתור
        b.now = il(2026, 11, 28, 1, 0)
        b.run()
        n = len(b.state()["pending"])
        self.assertGreater(n, 0)
        nb_ = nb
        st = b.state()
        nb_.queue_prune(st, il(2026, 11, 28, 13, 30))
        self.assertLess(len(st["pending"]), n, "ידיעות מלפני יותר מ-12 שעות יוצאות מהתור")

    def test_ai_failure_keeps_queue(self):
        def boom(req):
            raise RuntimeError("API 500")
        b = Bot(self, il(2026, 11, 27, 11, 0), ai=boom).run()
        n = len(b.state()["pending"])
        b.now = il(2026, 11, 27, 14, 5)
        b.run()
        self.assertEqual(len(b.ai_calls), 1, "שגיאת API – לא ממשיכים לקריאה השנייה")
        self.assertGreaterEqual(len(b.state()["pending"]), n, "הידיעות נשארות לסיכום הבא")

    def test_manual_summary(self):
        b = Bot(self, il(2026, 11, 27, 11, 0), ai=ai_events(("sec", 2, "IL")))
        b.manual = True
        b.run()
        self.assertEqual(len(b.summary_calls()), 1, "סכם עכשיו – מסכם מחוץ לשעות")
        b.manual = False
        b.now = il(2026, 11, 27, 11, 10)
        b.run()
        self.assertEqual(len(b.summary_calls()), 1, "ריצה רגילה (cron) לא מסכמת")
        b.manual = True
        b.now = il(2026, 11, 27, 11, 12)
        b.run()
        self.assertEqual(len(b.summary_calls()), 1, "פחות מ-15 דקות מהסיכום הקודם – לא מסכם")
        self.assertIn("15", b.data("status.json")["summary"]["refresh_note"])
        b.now = il(2026, 11, 27, 11, 20)
        b.run()
        self.assertGreaterEqual(len(b.summary_calls()), 2)
        self.assertEqual(b.state()["pending"], [])
        sm = b.data("status.json")["summary"]
        self.assertEqual(sm["refresh_note"], "")
        self.assertEqual(datetime.fromisoformat(sm["refresh_at"]), il(2026, 11, 27, 11, 20))

    def test_manual_also_refreshes_daily(self):
        def ai(req):
            if req["system"] == nb.DAILY_PROMPT:
                return {"s": "סיכום יום מעודכן.", "top": [1]}
            return ai_events(("sec", 2, "IL"))(req)
        b = Bot(self, il(2026, 11, 27, 20, 30), ai=ai)
        b.manual = True
        b.run()
        self.assertEqual([c["system"] for c in b.ai_calls][-1], nb.DAILY_PROMPT, "סכם עכשיו מעדכן גם את סיכום היום")
        d = b.data("daily.json")
        self.assertEqual((d["date"], d["slot"], d["summary"]), ("2026-11-27", "20:30", "סיכום יום מעודכן."))
        b.manual = False
        b.now = il(2026, 11, 27, 22, 5)
        b.run()
        self.assertEqual(len(b.daily_calls()), 2, "סיכום 22:00 עדיין רץ")
        self.assertEqual(b.data("daily.json")["slot"], "22:00")

    def test_manual_daily_not_when_rejected_or_failed(self):
        def boom(req):
            raise RuntimeError("API 500")
        b = Bot(self, il(2026, 11, 27, 11, 0), ai=boom)
        b.manual = True
        b.run()
        self.assertEqual(b.daily_calls(), [], "הסיכום נכשל – לא מוסיפים קריאה לסיכום היום")
        ok = Bot(self, il(2026, 11, 27, 11, 0), ai=lambda r: {"s": "x", "top": []} if r["system"] == nb.DAILY_PROMPT
                 else ai_events(("sec", 2, "IL"))(r))
        ok.manual = True
        ok.run()
        ok.now = il(2026, 11, 27, 11, 5)       # פחות מ-15 דקות – נדחה, בלי סיכום יום נוסף
        ok.run()
        self.assertEqual(len(ok.daily_calls()), 1)

    def test_manual_env_values_and_ai_off(self):
        for val in ("", "false", "False", "1", "yes"):
            b = Bot(self, il(2026, 11, 27, 11, 0))
            with mock.patch.dict(os.environ, {"SUMMARIZE_NOW": val}):
                b.manual = False
                b.run()
            self.assertEqual(b.ai_calls, [], f"SUMMARIZE_NOW={val!r} לא אמור לסכם")
        off = Bot(self, il(2026, 11, 27, 11, 0), settings={"ai_enabled": False})
        off.manual = True
        off.run()
        self.assertEqual(off.ai_calls, [])
        self.assertIn("כבוי", off.data("status.json")["summary"]["refresh_note"])

    def test_manual_respects_daily_cap(self):
        st = {"seen": {}, "usage": {"version": nb.VERSION, "day": "2026-11-27", "health_day": "2026-11-27",
                                    "week": "2026-W48", "w3": {"start": il(2026, 11, 27, 11).isoformat()},
                                    "day_cost": nb.MAX_COST_PER_DAY, "cost_reset": nb.COST_RESET}}
        b = Bot(self, il(2026, 11, 27, 11, 0), state=st)
        b.manual = True
        b.run()
        self.assertEqual(b.ai_calls, [], "גם סכם עכשיו נעצר בתקרה היומית")

    def test_status_has_summary_info(self):
        b = Bot(self, il(2026, 11, 27, 17, 0)).run()
        sm = b.data("status.json")["summary"]
        self.assertEqual(sm["slots"], ["07:00", "14:00", "22:00"])
        self.assertEqual(datetime.fromisoformat(sm["next"]), il(2026, 11, 27, 22, 0))
        self.assertGreater(sm["pending"], 0)
        late = Bot(self, il(2026, 11, 27, 23, 30)).run()
        self.assertEqual(datetime.fromisoformat(late.data("status.json")["summary"]["next"]), il(2026, 11, 28, 7, 0))

    def test_one_time_cost_reset(self):
        st = {"seen": {}, "usage": {"version": nb.VERSION, "day": "2026-12-11", "health_day": "2026-12-11",
                                    "week": "2026-W50", "w3": {"start": il(2026, 12, 11, 17).isoformat()},
                                    "day_cost": 0.14, "week_cost": 0.5, "total_cost": 2.02, "day_calls": 3,
                                    "cost_hist": {"2026-12-07": 0.09}, "cap_notified": True}}
        b = Bot(self, il(2026, 12, 11, 17, 30), state=st).run()
        u = b.state()["usage"]
        self.assertEqual((u["day_cost"], u["week_cost"], u["total_cost"], u["cost_hist"]), (0.0, 0.0, 0.0, {}))
        self.assertEqual(u["day_calls"], 3, "מונה הקריאות להיום (תקרה) לא מתאפס")
        self.assertEqual(u["cost_reset"], nb.COST_RESET)
        status = b.data("status.json")
        self.assertEqual(status["spent_since"], 0.0)
        self.assertEqual(status["month_estimate"], 0.0)
        b.now = il(2026, 12, 11, 22, 5)             # סיכום – נספר; ואין איפוס שני
        b.ai = ai_events(("sec", 2, "IL"))
        b.run()
        u2 = b.state()["usage"]
        self.assertGreater(u2["total_cost"], 0)
        self.assertEqual(u2["cost_since"], u["cost_since"])
        self.assertEqual(b.data("status.json")["spent_since"], round(u2["total_cost"], 4))

    def test_cost_factor_and_caps(self):
        u = {}
        cost = nb.account(u, NOON.isoformat(), 1000, 500, "end_turn")
        self.assertAlmostEqual(cost, (1000 * nb.PRICE_IN + 500 * nb.PRICE_OUT) / 1e6 * nb.COST_FACTOR)
        self.assertLessEqual(nb.MAX_COST_PER_DAY, 0.15, "אסור להחליש את התקרה")
        self.assertLessEqual(nb.MAX_CALLS_PER_DAY, 90)
        self.assertLessEqual(nb.MAX_ITEMS_PER_CALL, 25)

    def test_qa_cost_alert_uses_day_cost_not_burst_rate(self):
        start = NOON - timedelta(hours=3, minutes=1)
        u = {"w3": {"start": start.isoformat(), "runs": 18, "calls": 2, "cost": 0.01, "out": 4000},
             "day_cost": 0.01}
        self.assertEqual(nb.qa_check(u, NOON, {}), [], "סיכום מרוכז אחד לא אמור להתריע")
        u = {"w3": {"start": start.isoformat(), "runs": 18}, "day_cost": nb.MAX_COST_PER_DAY * 0.9}
        self.assertTrue(any("תקרה" in i for i in nb.qa_check(u, NOON, {})))


class TestSite(unittest.TestCase):
    PAGE = os.path.join(ROOT, "docs", "index.html")

    def page(self):
        with open(self.PAGE, encoding="utf-8") as f:
            return f.read()

    def test_stale_daily_not_shown_as_today(self):
        p = self.page()
        self.assertIn("d.date === ilDate(new Date())", p)
        self.assertIn("ilHour(new Date()) < MORNING_DONE_H", p)
        self.assertIn("var MORNING_DONE_H = 9;", p)
        self.assertIn("todayTop()", p)
        self.assertIn("כנראה תקלה", p)
        self.assertNotIn("יתעדכן ב-22:00", p)

    def test_summarize_now_button(self):
        p = self.page()
        today = p[p.index('<section id="tab-today">'):p.index('<section id="tab-all"')]
        self.assertIn('id="sumnow"', today, "הכפתור בלשונית היום, ליד סיכום היום")
        self.assertIn("actions/workflows/news.yml/dispatches", p)
        self.assertIn('inputs: {summarize: "true"}', p)
        self.assertNotIn("refresh.json", p)

    def test_only_actions_token_stored(self):
        """v3.4: רק טוקן ה-Actions נשמר בטלפון. טוקן ההגדרות (Contents) – לעולם לא."""
        p = self.page()
        keys = set(re.findall(r'store\(\s*("[^"]+"|RTOK_KEY)\s*,\s*(?![\s]|null)', p))
        self.assertEqual(keys, {"RTOK_KEY", '"theme"', '"tab"'}, f"נשמרים מפתחות לא צפויים: {keys}")
        self.assertIn('var RTOK_KEY = "tn_actions_token"', p)
        self.assertIsNone(re.search(r'store\([^)]*\$\("tok"\)', p), "טוקן ההגדרות נשמר")
        self.assertIn('id="rtok" type="password" autocomplete="off"', p)
        self.assertIn("Actions: Read and write", p)
        self.assertNotIn("rtok().textContent", p)

    def test_csp_hash_matches_script(self):
        p = self.page()
        self.assertIn(f"'sha256-{csp_hash.script_hash(p)}'", p,
                      "ה-hash ב-CSP לא תואם לסקריפט – להריץ python3 tests/csp_hash.py")

    def test_site_version_matches_bot(self):
        m = re.search(r'var SITE_VERSION = "([^"]+)"', self.page())
        self.assertEqual(m.group(1), nb.VERSION, "לעדכן SITE_VERSION ב-docs/index.html")

    def test_token_never_stored(self):
        """החלטת תומר (v3.1): הטוקן לא נשמר בטלפון. מותר רק למחוק טוקן ישן."""
        p = self.page()
        self.assertIsNone(re.search(r'store\("gh_token",(?!\s*null\))', p), "הטוקן נשמר בטלפון")
        self.assertIsNone(re.search(r'(localStorage|sessionStorage)\.setItem\([^)]*tok', p), "הטוקן נשמר בטלפון")
        self.assertIn('store("gh_token", null)', p)

    def test_hidden_attribute_wins_over_css(self):
        """באג שנתפס ב-QA של 3.1: display:flex דרס את hidden – פס "גרסה חדשה" הופיע תמיד."""
        self.assertIn("[hidden]{display:none !important}", self.page())

    def test_token_field_uses_keychain_autofill(self):
        """v3.2.1: טופס עם username + current-password כדי שמחזיק המפתחות יציע לשמור/למלא."""
        p = self.page()
        self.assertIn('<form id="saveform" autocomplete="on">', p)
        self.assertRegex(p, r'<input id="user" name="username" type="text" autocomplete="username"')
        self.assertRegex(p, r'<input id="tok" name="password" type="password" autocomplete="current-password"')
        self.assertIn('id="save" type="submit"', p)
        self.assertIn("ev.preventDefault()", p)

    def test_noindex_and_no_secrets(self):
        p = self.page()
        self.assertIn('<meta name="robots" content="noindex, nofollow">', p)
        self.assertNotRegex(p, r"(github_pat_[A-Za-z0-9]|ghp_[A-Za-z0-9]|sk-ant-)")
        self.assertNotIn("innerHTML", p)

    @unittest.skipUnless(shutil.which("node"), "node לא מותקן")
    def test_js_syntax(self):
        js = re.search(r"<script>(.*?)</script>", self.page(), re.S).group(1)
        f = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
        f.write(js)
        f.close()
        self.addCleanup(os.unlink, f.name)
        r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class TestIcons(unittest.TestCase):
    DOCS = os.path.join(ROOT, "docs")

    @staticmethod
    def png_size(path):
        with open(path, "rb") as f:
            head = f.read(24)
        assert head[:8] == b"\x89PNG\r\n\x1a\n", path
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")

    def test_png_icons_exist_with_right_size(self):
        for name, size in [("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512),
                           ("favicon-32.png", 32)]:
            self.assertEqual(self.png_size(os.path.join(self.DOCS, "icons", name)), (size, size), name)

    def test_manifest_valid_and_files_exist(self):
        with open(os.path.join(self.DOCS, "manifest.webmanifest"), encoding="utf-8") as f:
            m = json.load(f)
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(m["short_name"])
        for icon in m["icons"]:
            self.assertTrue(os.path.exists(os.path.join(self.DOCS, icon["src"])), icon["src"])

    def test_page_links_icons_and_csp_allows_manifest(self):
        with open(os.path.join(self.DOCS, "index.html"), encoding="utf-8") as f:
            page = f.read()
        for href in re.findall(r'<link rel="(?:icon|apple-touch-icon|manifest)" href="([^"]+)"', page):
            self.assertTrue(os.path.exists(os.path.join(self.DOCS, href)), href)
        self.assertIn('rel="apple-touch-icon"', page)
        self.assertIn("manifest-src 'self'", page)


if __name__ == "__main__":
    unittest.main()
