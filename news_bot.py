#!/usr/bin/env python3
"""tom-news v3.2.1 — בוט חדשות אישי: אתר לקריאה, טלגרם רק לדחוף.

כל ריצה: קורא את settings.json, אוסף ידיעות מכלי תקשורת (RSS) ומערוצי טלגרם ציבוריים
(רק מקורות פעילים לפי ההגדרות), מסנן זבל וכפילויות מקומית (בחינם), ושולח את מה שנשאר
לסיכום אחד ב-Claude Haiku. האירועים נשמרים ל-docs/data/events.json (האתר), ורק אירועים
דחופים (חשיבות 3) נשלחים לטלגרם. 3 פעמים ביום נוצר סיכום יומי ל-docs/data/daily.json.
התראות מערכת (QA, תקרה, כישלונות, דוחות) נשלחות לטלגרם תמיד.
"""
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

VERSION = "3.3.1"
IL = ZoneInfo("Asia/Jerusalem")
BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, "state.json")
SOURCES_FILE = os.path.join(BASE, "sources.json")
SETTINGS_FILE = os.path.join(BASE, "settings.json")
REFRESH_FILE = os.path.join(BASE, "refresh.json")   # בקשת "סכם עכשיו" מהאתר
CHANGELOG_FILE = os.path.join(BASE, "CHANGELOG.md")
CHANGELOG_KEEP = 5                 # כמה גרסאות מוצגות ב"מה חדש" באתר
DATA_DIR = os.path.join(BASE, "docs", "data")
SITE_URL = "https://tomtom0506.github.io/tom-news/"

# ---- הגנות עלות (אסור להחליש בלי אישור) ----
MODEL = "claude-haiku-5-5"
PRICE_IN, PRICE_OUT = 0.10, 0.50   # דולר למיליון טוקנים (Haiku 5.5, עד 100K)
COST_RESET = "2026-12-11"          # איפוס חד-פעמי של מוני העלות (טעינת קרדיט חדשה). לשנות = איפוס נוסף
COST_FACTOR = 2.5                  # החיוב בפועל יצא ~פי 2.5 מהחישוב (נ-11.2026: $2 נמדד מול ~$5 בפועל)
MAX_CALLS_PER_DAY = 20             # תקרת קריאות AI ביום (כולל כושלות, כולל סיכום יומי)
MAX_COST_PER_DAY = 0.10            # תקרת עלות יומית בדולרים, אחרי COST_FACTOR (כולל כושלות)
SUMMARY_SLOTS = (7, 14, 22)        # סיכום AI רק בשעות האלה (שעון ישראל) – או בלחיצה על "סכם עכשיו"
SUMMARY_WINDOW_H = 2               # אם הריצה בשעה המדויקת התפספסה – משלימים עד שעתיים אחרי
MANUAL_MIN_GAP_MIN = 15            # "סכם עכשיו" לכל היותר פעם ב-15 דקות
REFRESH_MAX_AGE_H = 2              # בקשת "סכם עכשיו" ישנה מזה – מתעלמים
SUMMARY_MAX_CALLS = 2              # בכל סיכום: עד 2 קריאות (עד 50 ידיעות)
PENDING_MAX = 150                  # תור ידיעות שממתינות לסיכום (החדשות נשמרות)
PENDING_MAX_AGE = timedelta(hours=12)
MAX_ITEMS_PER_CALL = 25            # לכל היותר ידיעות בקריאה אחת
MAX_ITEM_CHARS = 300               # חיתוך כל ידיעה לפני השליחה ל-AI
MAX_OUT_TOKENS = 4000
FAIL_PAUSE_AFTER = 3               # אחרי 3 כישלונות ברצף – הפסקה
FAIL_PAUSE_MIN = 60
# ---- סיכום יומי ----
DAILY_SLOTS = (22,)                # שעון ישראל – סיכום יום אחד, אחרי סיכום 22:00
DAILY_WINDOW_H = 2                 # החלון פתוח שעתיים מכל שעת התחלה
DAILY_MAX_EVENTS = 60              # כמה אירועים של היום נשלחים ל-AI לכל היותר
DAILY_MAX_TOKENS = 800
DAILY_TOP = 4
# ---- QA ----
QA_EVERY_H = 3                     # בדיקת חריגות כל 3 שעות (הודעה רק אם יש בעיה)
HEALTH_HOUR = 9                    # דוח בריאות יומי בשעה 9:00
QA_MAX_AVG_OUT = 3500              # ממוצע קרוב לתקרת התשובה (4000) = חשד לדליפה/חיתוך
QA_MIN_RUNS = 4                    # פחות ריצות ב-3 שעות = ההפעלה החיצונית לא עובדת
# ---- כללי ----
MAX_AGE = timedelta(hours=3)
MAX_MSGS_PER_RUN = 12
TG_MIN_IMPORTANCE = 3              # לטלגרם נשלחים רק אירועים דחופים
MIN_IMPORTANCE = 2                 # אירועים שוליים (1) לא נכנסים להקשר של ה-AI
RECENT_EVENTS_KEEP = 25            # אירועים אחרונים שנשלחים ל-AI לצורך איחוד ואימות
RECENT_EVENTS_HOURS = 6
EVENTS_KEEP_DAYS = 7               # כמה ימים נשמרים באתר
MAX_LINKS_PER_EVENT = 8
DUP_KEEP = 400                     # טביעות טקסט לזיהוי כפילויות
DUP_THRESHOLD = 0.6
KEEP_SEEN = 6000
UA = "Mozilla/5.0 (compatible; tom-news/3.0)"

# ---- נושאים ומדינות ----
TOPICS = ["ביטחון", "פוליטיקה", "כלכלה", "עולם", "טכנולוגיה"]
TOPIC_CODES = {"sec": "ביטחון", "pol": "פוליטיקה", "eco": "כלכלה", "wld": "עולם", "tec": "טכנולוגיה"}
CODE_OF_TOPIC = {v: k for k, v in TOPIC_CODES.items()}
OTHER_TOPIC = "אחר"
COUNTRY_NAMES = {
    "IL": "ישראל", "PS": "עזה/יו\"ש", "LB": "לבנון", "SY": "סוריה", "IR": "איראן", "IQ": "עיראק",
    "YE": "תימן", "JO": "ירדן", "EG": "מצרים", "SA": "ערב הסעודית", "AE": "איחוד האמירויות",
    "QA": "קטאר", "TR": "טורקיה", "US": "ארה\"ב", "GB": "בריטניה", "FR": "צרפת", "DE": "גרמניה",
    "RU": "רוסיה", "UA": "אוקראינה", "CN": "סין", "IN": "הודו", "JP": "יפן", "EU": "האיחוד האירופי",
    "XX": "בינלאומי",
}
DEFAULT_SETTINGS = {
    "telegram_enabled": True,
    "ai_enabled": True,
    "topics": {t: True for t in TOPICS},
    "source_countries": [],
    "event_countries": [],
    "sources": {},
}

# שורות "חתימה" של ערוצים שאין בהן תוכן
BOILER_RE = re.compile(
    r"(t\.me/|https?://|^@\w+|בטלגרם|הצטרפו|הצטרפות|עקבו אחרינו|לפרסום|פרסמו|ווטסאפ|וואטסאפ|"
    r"אינסטגרם|טיקטוק|לשליחת תיעודים|להצטרפות)", re.I)
# פרסומות מובהקות
AD_RE = re.compile(
    r"(קוד קופון|קוד הנחה|% הנחה|הנחה של|להזמנות|להזמנה|לפרטים נוספים חייגו|בית הימורים|קזינו|"
    r"casino|תשואה מובטחת|לתרומות|לתרומה|הגרלה|מבצע השקה|לרכישה|משלוח חינם)", re.I)

SYSTEM_PROMPT = """אתה עורך חדשות. תקבל רשימת ידיעות גולמיות מכלי תקשורת ומערוצי טלגרם, ורשימת אירועים שכבר פורסמו לאחרונה.
המשימה: להפיק עדכוני חדשות קצרים בעברית, אירוע אחד לכל הודעה.

כללים:
1. אחד ידיעות שעוסקות באותו אירוע לאירוע אחד, עם כל המקורות שלו.
2. התעלם מ: פרסומות, קידום ערוצים, ברכות, תפילות, ציטוטים רגשיים בלי מידע, סרטונים בלי הקשר, דעות בלבד, ותוכן שאין בו חדשה. סמן אותם כ-junk.
3. אם ידיעה עוסקת באירוע שכבר פורסם (ברשימת האירועים האחרונים) ואין בה מידע חדש מהותי – סמן אותה כ-dup ואל תיצור אירוע.
4. אם יש מידע חדש מהותי על אירוע קודם – status "update" עם ref של האירוע הקודם.
5. אם אירוע קודם היה שמועה (verified=false) ועכשיו כלי תקשורת (kind=media) מדווח עליו – status "confirmed" עם ref.
6. verified=true רק אם לפחות ידיעה אחת מסוג media תומכת באירוע. ידיעות telegram בלבד = שמועה.
7. headline: עד 10 מילים. summary: משפט אחד, עד 25 מילים. ניסוח ניטרלי ועובדתי, בלי להוסיף עובדות שלא מופיעות בידיעות, בלי פרטים גרפיים.
8. importance: 3 = דחוף/ביטחוני מהותי (רק 3 נשלח כהתראה לטלפון – שמור אותו לדחוף באמת), 2 = חשוב, 1 = שולי.
9. ידיעות יכולות להיות בכל שפה (עברית, אנגלית, ערבית, פרסית). תמיד כתוב בעברית.
10. כלכלה ושווקים: דווח רק על מה שמזיז שווקים – החלטות בנקים מרכזיים, נתוני מאקרו מרכזיים, תנועות חדות במדדים/נפט/מטבעות, אירועים מהותיים בחברות גדולות. נתוני מסחר שגרתיים (imbalance, זרימות, דוחות קטנים) = importance 1.
11. ידיעה ממקור בפרסית/ערבית שמוסיפה זווית שלא מופיעה במקורות אחרים – ציין זאת בסיכום ("לפי תקשורת איראנית/ערבית")
12. tp: נושא האירוע – sec ביטחון, pol פוליטיקה, eco כלכלה, wld עולם (חדשות חוץ אחרות), tec טכנולוגיה. topics בקלט = הנושאים הפעילים בלבד: אירוע שהנושא שלו לא ברשימה – אל תיצור אותו, וסמן את ידיעותיו כ-junk.
13. ec: איפה האירוע קרה – קוד מדינה ISO בן 2 אותיות (IL, PS לעזה/יו"ש, LB, IR, US...), XX אם אין מדינה אחת.

החזר JSON בלבד, קומפקטי, בלי רווחים מיותרים, בלי טקסט נוסף ובלי ```. אל תכלול ב-junk/dup ידיעות שכבר שויכו לאירוע:
{"events":[{"status":"new|update|confirmed","ref":null,"headline":"...","summary":"...","verified":true,"importance":2,"tp":"sec","ec":"IL","item_ids":[1,2]}],"junk":[3,4],"dup":[5]}"""

DAILY_PROMPT = """אתה עורך חדשות. תקבל את האירועים של היום (i מספר, h כותרת, s סיכום, imp חשיבות 1-3, v: y מאומת / n שמועה).
כתוב סיכום של היום בעברית: 2–3 משפטים קצרים, ניטרליים ועובדתיים, רק ממה שמופיע ברשימה. העדף אירועים מאומתים.
בחר 3–4 אירועים החשובים ביותר.
החזר JSON בלבד, קומפקטי, בלי טקסט נוסף ובלי ```:
{"s":"...","top":[1,2,3]}"""


# ------------------------------------------------------------ הגדרות ומקורות

def load_settings(path=None):
    """קורא את settings.json. חסר/שבור/ערך לא תקין = ברירת מחדל לאותו שדה. מחזיר (הגדרות, תקין?)."""
    path = path or SETTINGS_FILE
    out = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        print("settings.json חסר – ברירות מחדל")
        return out, True
    except Exception as e:
        print(f"settings.json שבור ({type(e).__name__}) – ברירות מחדל")
        return out, False
    if not isinstance(raw, dict):
        print("settings.json לא אובייקט – ברירות מחדל")
        return out, False
    ok = True
    for k in ("telegram_enabled", "ai_enabled"):
        if k in raw:
            if isinstance(raw[k], bool):
                out[k] = raw[k]
            else:
                ok = False
    if "topics" in raw:
        if isinstance(raw["topics"], dict):
            for t, v in raw["topics"].items():
                if t in out["topics"] and isinstance(v, bool):
                    out["topics"][t] = v
        else:
            ok = False
    for k in ("source_countries", "event_countries"):
        if k in raw:
            if isinstance(raw[k], list):
                out[k] = [c for c in raw[k] if isinstance(c, str) and c.strip()]
            else:
                ok = False
    if "sources" in raw:
        if isinstance(raw["sources"], dict):
            out["sources"] = {s: v for s, v in raw["sources"].items() if isinstance(v, bool)}
        else:
            ok = False
    if not ok:
        print("settings.json: חלק מהערכים לא תקינים – הוחלפו בברירת מחדל")
    return out, ok


def _topics_of(s):
    t = [x for x in (s.get("topics") or []) if x in TOPICS]
    return t or list(TOPICS)


def normalize_sources(raw):
    """sources.json → רשימה אחידה: id (לסטטיסטיקה ולהגדרות), name (לתצוגה), kind, url, country, topics."""
    names = raw.get("telegram_names", {})
    out = []
    for s in raw.get("media", []):
        out.append({"id": s["name"], "name": s.get("title") or s["name"], "kind": "media", "url": s["url"],
                    "country": s.get("country") or "בינלאומי", "topics": _topics_of(s)})
    for ch in raw.get("telegram", []):
        if isinstance(ch, str):
            ch = {"name": ch}
        cid = ch["name"]
        out.append({"id": cid, "name": ch.get("title") or names.get(cid, cid), "kind": "telegram",
                    "url": f"https://t.me/s/{cid}", "country": ch.get("country") or "בינלאומי",
                    "topics": _topics_of(ch)})
    return out


def active_topics(settings):
    return [t for t in TOPICS if settings["topics"].get(t, True)]


def source_active(src, settings):
    if not settings["sources"].get(src["id"], True):
        return False
    if not any(settings["topics"].get(t, True) for t in src["topics"]):
        return False
    sc = settings["source_countries"]
    return not sc or src["country"] in sc


def country_name(code):
    if not isinstance(code, str) or not code.strip():
        return COUNTRY_NAMES["XX"]
    code = code.strip().upper()
    return COUNTRY_NAMES.get(code, code)


def safe_link(u):
    return u if isinstance(u, str) and re.match(r"^https?://", u, re.I) else ""


# ------------------------------------------------------------ איסוף

def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "he,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def strip_tags(s):
    s = re.sub(r"<br\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(data, source):
    root = ET.fromstring(data)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        f = {}
        for c in el:
            ct = _local(c.tag)
            if ct == "link":
                val = (c.text or "").strip() or c.get("href", "")
                if val and "link" not in f:
                    f["link"] = val
            elif ct in ("title", "guid", "id", "pubDate", "published", "updated"):
                f.setdefault(ct, (c.text or "").strip())
        title = strip_tags(f.get("title", ""))
        if not title:
            continue
        link = f.get("link", "")
        uid = f.get("guid") or f.get("id") or link or title
        items.append({"id": f"rss:{source}:{uid}", "kind": "media", "source": source,
                      "text": title, "link": link,
                      "when": parse_date(f.get("pubDate") or f.get("published") or f.get("updated"))})
    return items


_POST_RE = re.compile(r'data-post="([^"]+)"')
_TEXT_RE = re.compile(r'class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')


def parse_tg(page, channel):
    items = []
    for chunk in page.split('class="tgme_widget_message_wrap')[1:]:
        m, t = _POST_RE.search(chunk), _TEXT_RE.search(chunk)
        if not m or not t:
            continue
        text = strip_tags(t.group(1))
        if not text:
            continue
        d = _TIME_RE.search(chunk)
        post = m.group(1)
        items.append({"id": f"tg:{post}", "kind": "telegram", "source": channel, "text": text,
                      "link": f"https://t.me/{post}", "when": parse_date(d.group(1)) if d else None})
    return items


def collect(sources):
    """sources = רשימה מנורמלת של המקורות הפעילים בלבד."""
    items, failed = [], []
    for s in sources:
        try:
            if s["kind"] == "media":
                got = parse_feed(fetch(s["url"]), s["id"])
            else:
                got = parse_tg(fetch(s["url"]).decode("utf-8", "ignore"), s["id"])
            items += got
            if not got and s["kind"] == "telegram":
                failed.append(s["id"])
            print(f"{'✓' if got or s['kind'] == 'media' else '✗'} {s['id']}: {len(got)}")
        except Exception as e:
            failed.append(s["id"])
            print(f"✗ {s['id']}: {type(e).__name__}: {e}")
    return items, failed


# ------------------------------------------------------------ סינון מקומי (חינם)

def clean_text(text):
    lines = [ln.strip() for ln in text.split("\n")]
    keep = [ln for ln in lines if ln and not BOILER_RE.search(ln)]
    return re.sub(r"\s+", " ", " ".join(keep)).strip()


def fingerprint(text):
    t = re.sub(r"[^\w\s]", " ", text.lower())
    words = [w for w in t.split() if len(w) > 1]
    return set(words)


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def local_filter(items, state):
    """מחזיר (טובים, זבל, כפולים). מעדכן את מאגר טביעות הטקסט."""
    recent = [set(x) for x in state.get("fps", [])]
    good, junk, dups = [], [], []
    for it in items:
        txt = clean_text(it["text"]) if it["kind"] == "telegram" else it["text"]
        if len(txt) < 25 or (it["kind"] == "telegram" and AD_RE.search(txt)):
            junk.append(it)
            continue
        fp = fingerprint(txt)
        if any(jaccard(fp, r) >= DUP_THRESHOLD for r in recent):
            dups.append(it)
            continue
        recent.append(fp)
        it["clean"] = txt[:MAX_ITEM_CHARS]
        good.append(it)
    state["fps"] = [sorted(x) for x in recent[-DUP_KEEP:]]
    return good, junk, dups


# ------------------------------------------------------------ Claude

def claude_request(api_key, system, user_text, max_tokens):
    """קריאה אחת ל-API. מחזיר (טקסט, טוקני קלט, טוקני פלט, stop_reason). שגיאת API = חריגה."""
    payload = {"model": MODEL, "max_tokens": max_tokens, "system": system,
               "thinking": {"type": "disabled"},   # סיכום לא צריך "חשיבה" – היא מחויבת כטוקני תשובה
               "messages": [{"role": "user", "content": user_text}]}
    data = None
    for _ in range(2):
        req = urllib.request.Request("https://api.anthropic.com/v1/messages",
                                     data=json.dumps(payload).encode(), headers={
            "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:300]
            if e.code == 400 and "thinking" in body and "thinking" in payload:
                print(f"הפרמטר thinking נדחה, שולח בלעדיו: {body}")
                payload.pop("thinking")
                continue
            raise RuntimeError(f"API {e.code}: {body}")
    blocks = data.get("content", [])
    kinds = {}
    for b in blocks:
        kinds[b.get("type")] = kinds.get(b.get("type"), 0) + len(b.get("text", "") or b.get("thinking", "") or "")
    print(f"סוגי תוכן בתשובה (תווים): {kinds}")
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    usage = data.get("usage", {})
    return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0), data.get("stop_reason")


def call_claude(api_key, items, recent_events, topic_codes):
    payload_items = [{"id": i + 1, "kind": it["kind"], "source": it["source"], "text": it["clean"]}
                     for i, it in enumerate(items)]
    user = json.dumps({"topics": topic_codes, "recent_events": recent_events, "items": payload_items},
                      ensure_ascii=False, separators=(",", ":"))
    text, tin, tout, stop = claude_request(api_key, SYSTEM_PROMPT, user, MAX_OUT_TOKENS)
    try:
        return extract_json(text, stop), tin, tout, stop
    except ValueError:
        return None, tin, tout, stop


def extract_json(text, stop_reason=None):
    """מחלץ את אובייקט ה-JSON גם אם יש טקסט או ``` מסביבו."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        print(f"תשובת AI ללא JSON (stop={stop_reason}): {text[:300]!r}")
        raise ValueError(f"no JSON in reply (stop={stop_reason})")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        print(f"JSON שבור (stop={stop_reason}): {text[:300]!r}")
        raise ValueError(f"bad JSON: {e} (stop={stop_reason})")


def account(u, stamp, tin, tout, stop):
    """כל קריאה – גם כושלת – נספרת בתקרות. מחזיר את העלות."""
    cost = (tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT) * COST_FACTOR
    u["day_calls"] = u.get("day_calls", 0) + 1
    u["week_calls"] = u.get("week_calls", 0) + 1
    u["day_cost"] = u.get("day_cost", 0.0) + cost
    u["week_cost"] = u.get("week_cost", 0.0) + cost
    u["total_cost"] = u.get("total_cost", 0.0) + cost
    win_add(u, stamp, calls=1, cost=cost, out=tout, truncs=1 if stop == "max_tokens" else 0)
    return cost


def caps_reached(u):
    return u.get("day_calls", 0) >= MAX_CALLS_PER_DAY or u.get("day_cost", 0.0) >= MAX_COST_PER_DAY


def is_paused(u, now):
    p = parse_date(u.get("paused_until", ""))
    return bool(p and now < p)


# ------------------------------------------------------------ טלגרם

def tg_send(token, chat, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    for _ in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20):
                return True
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            if e.code == 429:
                m = re.search(r'"retry_after":\s*(\d+)', body)
                time.sleep((int(m.group(1)) if m else 5) + 1)
                continue
            print(f"שליחה נכשלה ({e.code}): {body[:200]}")
            return False
        except Exception as e:
            print(f"שגיאת רשת בשליחה: {type(e).__name__}")
            time.sleep(3)
    return False


def fmt_event(ev, items, src_names, now):
    hhmm = now.astimezone(IL).strftime("%H:%M")
    srcs, links = [], []
    for iid in ev.get("item_ids", []):
        if isinstance(iid, int) and 1 <= iid <= len(items):
            it = items[iid - 1]
            name = src_names.get(it["source"], it["source"])
            if name not in srcs:
                srcs.append(name)
            if safe_link(it["link"]) and len(links) < 2 and (it["kind"] == "media" or not links):
                links.append(it["link"])
    st = ev.get("status", "new")
    if st == "confirmed":
        head = "🔁 <b>אושר ✅</b>"
    elif ev.get("verified"):
        head = "✅ <b>מאומת</b>"
    else:
        head = "⚠️ <b>שמועה</b>"
    if st == "update":
        head += " · עדכון"
    if ev.get("importance") == 3:
        head = "🔴 " + head
    n = len(srcs)
    head += f" · {n} {'מקור' if n == 1 else 'מקורות'} · {hhmm}"
    out = (f"{head}\n<b>{html.escape(str(ev.get('headline', '')))}</b>\n"
           f"{html.escape(str(ev.get('summary', '')))}")
    if srcs:
        out += f"\n<i>{html.escape(', '.join(srcs))}</i>"
    for i, ln in enumerate(links):
        out += f'\n<a href="{html.escape(ln, quote=True)}">מקור {i + 1}</a>'
    return out


# ------------------------------------------------------------ מצב, נתונים לאתר ודוחות

def load_state():
    if not os.path.exists(STATE_FILE):
        return None
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    seen = st.get("seen", {})
    if len(seen) > KEEP_SEEN:
        st["seen"] = dict(sorted(seen.items(), key=lambda kv: kv[1])[-KEEP_SEEN:])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))


def _write_json(name, obj):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def load_events():
    try:
        with open(os.path.join(DATA_DIR, "events.json"), encoding="utf-8") as f:
            evs = json.load(f).get("events", [])
        return [e for e in evs if isinstance(e, dict) and e.get("t")]
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"events.json לא קריא ({type(e).__name__}) – מתחיל רשימה חדשה")
        return []


def prune_events(evs, now):
    cutoff = now - timedelta(days=EVENTS_KEEP_DAYS)
    keep = [e for e in evs if (parse_date(e["t"]) or now) >= cutoff]
    return sorted(keep, key=lambda e: e["t"], reverse=True)


def bump(st, source, key, n=1):
    s = st.setdefault("stats", {}).setdefault(source, {"in": 0, "junk": 0, "dup": 0, "used": 0})
    s[key] = s.get(key, 0) + n


def month_estimate(u, now):
    hist = [v for v in u.get("cost_hist", {}).values() if isinstance(v, (int, float))]
    if hist:
        return sum(hist) / len(hist) * 30
    il = now.astimezone(IL)
    frac = max((il.hour * 60 + il.minute) / 1440, 1 / 24)
    return u.get("day_cost", 0.0) / frac * 30


def read_changelog(path=None, keep=CHANGELOG_KEEP):
    """CHANGELOG.md → [{v, date, items}] לגרסאות האחרונות (ל"מה חדש" באתר). בלי AI."""
    try:
        with open(path or CHANGELOG_FILE, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        m = re.match(r"^##\s+v?([\w.]+)\s*(?:·\s*(.+))?$", line.strip())
        if m:
            if len(out) == keep:
                break
            out.append({"v": m.group(1), "date": (m.group(2) or "").strip(), "items": []})
        elif out and line.startswith("- "):
            out[-1]["items"].append(re.sub(r"\*\*|`", "", line[2:]).strip())
    return out


def write_status(st, settings, settings_ok, sources, now):
    u = st.get("usage", {})
    names = {s["id"]: s["name"] for s in sources}
    _write_json("status.json", {
        "version": VERSION,
        "last_run": now.isoformat(timespec="seconds"),
        "day_cost": round(u.get("day_cost", 0.0), 4),
        "day_calls": u.get("day_calls", 0),
        "cap_cost": MAX_COST_PER_DAY,
        "cap_calls": MAX_CALLS_PER_DAY,
        "month_estimate": round(month_estimate(u, now), 3),
        "spent_since": round(u.get("total_cost", 0.0), 4),
        "cost_since": u.get("cost_since"),
        "paused_until": u.get("paused_until") if is_paused(u, now) else None,
        "summary": {"slots": [f"{h:02d}:00" for h in SUMMARY_SLOTS],
                    "next": (next_summary(now) or now).isoformat(timespec="seconds"),
                    "last": u.get("last_ai"), "pending": len(st.get("pending", [])),
                    "manual_gap_min": MANUAL_MIN_GAP_MIN,
                    "refresh_done": u.get("refresh_done"), "refresh_note": u.get("refresh_note", "")},
        "failed_sources": [names.get(s, s) for s in st.get("last_failed", [])],
        "settings_ok": settings_ok,
        "changelog": read_changelog(),
        "settings": settings,
        "topics": TOPICS,
        "source_countries": sorted({s["country"] for s in sources}),
        "event_countries": sorted(set(COUNTRY_NAMES.values())),
        "sources": [{"id": s["id"], "name": s["name"], "kind": s["kind"], "country": s["country"],
                     "topics": s["topics"], "active": source_active(s, settings)} for s in sources],
    })


def weekly_report(st, src_names):
    u = st.get("usage", {})
    week_cost = u.get("week_cost", 0.0)
    lines = [f"📊 <b>דוח שבועי</b> · גרסה {VERSION}",
             f"עלות השבוע: ${week_cost:.3f} · מצטבר: ${u.get('total_cost', 0.0):.3f}",
             f"קריאות AI השבוע: {u.get('week_calls', 0)}", "", "<b>מקורות</b> (נקלטו / זבל / כפול / שימושי):"]
    rows = []
    for src, s in st.get("stats", {}).items():
        tot = s.get("in", 0)
        used = s.get("used", 0)
        ratio = used / tot if tot else 0
        flag = " ⚠️ רעש גבוה" if tot >= 30 and ratio < 0.15 else ""
        rows.append((ratio, f"{html.escape(src_names.get(src, src))}: {tot} / {s.get('junk', 0)} / "
                            f"{s.get('dup', 0)} / {used} ({ratio:.0%}){flag}"))
    lines += [r for _, r in sorted(rows)]
    lines.append("\nמקור עם ⚠️ מבזבז טוקנים בלי לתרום – אפשר לכבות אותו בהגדרות באתר.")
    return "\n".join(lines)


# ------------------------------------------------------------ QA

def win_add(u, now_iso, **kw):
    """מונים לחלון 3 שעות (w3) ולחלון יומי (w24)."""
    for key in ("w3", "w24"):
        w = u.setdefault(key, {"start": now_iso})
        for k, v in kw.items():
            if k == "src_fail":
                d = w.setdefault("src_fail", {})
                for s in v:
                    d[s] = d.get(s, 0) + 1
            else:
                w[k] = w.get(k, 0) + v


def qa_check(u, now, src_names):
    """בודק את חלון 3 השעות. מחזיר רשימת בעיות (ריקה = תקין) ומאפס את החלון."""
    w = u.get("w3")
    if not w:
        return None
    start = parse_date(w.get("start"))
    if not start or now - start < timedelta(hours=QA_EVERY_H):
        return None
    hours = max((now - start).total_seconds() / 3600, 0.1)
    issues = []
    runs, calls = w.get("runs", 0), w.get("calls", 0)
    if runs < QA_MIN_RUNS:
        issues.append(f"רק {runs} ריצות ב-{hours:.0f} שעות (צפוי ~{int(hours * 6)}) – בדוק את cron-job.org")
    if calls:
        avg_out = w.get("out", 0) / calls
        if avg_out > QA_MAX_AVG_OUT:
            issues.append(f"ממוצע {avg_out:.0f} טוקני תשובה לקריאה (תקין: ~2,500) – חשד לדליפת טוקנים")
    day_cost = u.get("day_cost", 0.0)   # הסיכומים מרוכזים ב-3 שעות – לכן בודקים את היום כולו, לא קצב
    if day_cost > MAX_COST_PER_DAY * 0.8:
        issues.append(f"עלות היום ${day_cost:.3f} – קרוב לתקרה (${MAX_COST_PER_DAY})")
    if w.get("truncs", 0):
        issues.append(f"{w['truncs']} תשובות נחתכו (max_tokens)")
    if w.get("fails", 0) >= 2:
        issues.append(f"{w['fails']} סיכומים נכשלו")
    bad = [src_names.get(s, s) for s, n in w.get("src_fail", {}).items() if runs and n >= runs * 0.5]
    if bad:
        issues.append(f"מקורות שלא נקראים: {', '.join(bad)}")
    u["w3"] = {"start": now.isoformat()}
    return issues


def health_report(u, now):
    w = u.get("w24", {})
    calls = w.get("calls", 0)
    avg_out = (w.get("out", 0) / calls) if calls else 0
    cost = w.get("cost", 0.0)
    u["w24"] = {"start": now.isoformat()}
    return (f"🩺 <b>דוח בריאות יומי</b> · גרסה {VERSION}\n"
            f"ריצות: {w.get('runs', 0)} · קריאות AI: {calls} · התראות דחופות שנשלחו: {w.get('sent', 0)}\n"
            f"עלות 24 שעות: ${cost:.3f} (≈ ${cost * 30:.2f} לחודש) · ממוצע תשובה: {avg_out:.0f} טוקנים\n"
            f"כישלונות: {w.get('fails', 0)} · תשובות שנחתכו: {w.get('truncs', 0)}\n"
            f"עלות מצטברת שנמדדה: ${u.get('total_cost', 0.0):.2f}\n"
            f"<i>לא הגיע דוח כזה יום אחד? הבוט לא רץ.</i>")


# ------------------------------------------------------------ סיכום יומי

def daily_slot(now):
    """מחזיר את שעת החלון הפתוח עכשיו (22) או None מחוץ לחלונות."""
    h = now.astimezone(IL).hour
    for s in DAILY_SLOTS:
        if s <= h < s + DAILY_WINDOW_H:
            return s
    return None


def event_allowed(ev, settings):
    """האם אירוע שמור עדיין מתאים להגדרות (לסיכום היומי)."""
    tops = active_topics(settings)
    if len(tops) < len(TOPICS) and ev.get("topic") not in tops:
        return False
    ec = settings["event_countries"]
    return not ec or ev.get("ec") in ec


def maybe_daily(st, events, settings, api_key, now):
    """daily.json – פעם אחת ביום (22:00 שעון ישראל), קריאת AI אחת, נספרת בתקרות."""
    u = st["usage"]
    slot = daily_slot(now)
    if slot is None:
        return False
    il = now.astimezone(IL)
    today = il.strftime("%Y-%m-%d")
    key = f"{today}@{slot}"
    if u.get("daily_slot") == key:
        return False
    if not settings["ai_enabled"] or not api_key:
        print("סיכום יומי: AI כבוי – מדלג")
        return False
    if caps_reached(u) or is_paused(u, now):
        print("סיכום יומי: תקרה/השהיה – מדלג")
        return False
    todays = [e for e in events if (parse_date(e["t"]) or now).astimezone(IL).strftime("%Y-%m-%d") == today
              and event_allowed(e, settings)]
    base = {"date": today, "slot": f"{slot:02d}:00", "generated": now.isoformat(timespec="seconds"),
            "count": len(todays)}
    u["daily_slot"] = key        # פעם אחת בכל חלון – גם אם הקריאה תיכשל (הגנת עלות)
    if not todays:
        _write_json("daily.json", dict(base, summary="", top=[]))
        print("סיכום יומי: אין אירועים היום – נשמר מצב ריק בלי AI")
        return True
    pick = sorted(todays, key=lambda e: e["t"], reverse=True)          # החדשים קודם...
    pick = sorted(pick, key=lambda e: -importance_of({"importance": e.get("imp")}))[:DAILY_MAX_EVENTS]  # ...והחשובים בראש
    payload = [{"i": i + 1, "h": e.get("h", ""), "s": e.get("s", ""), "imp": e.get("imp", 1),
                "v": "n" if e.get("v") == "rumor" else "y"} for i, e in enumerate(pick)]
    stamp = now.isoformat()
    try:
        text, tin, tout, stop = claude_request(api_key, DAILY_PROMPT,
                                               json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                                               DAILY_MAX_TOKENS)
    except Exception as e:
        win_add(u, stamp, fails=1)
        print(f"סיכום יומי נכשל: {e}")
        return False
    cost = account(u, stamp, tin, tout, stop)
    print(f"סיכום יומי: {tin} in / {tout} out = ${cost:.4f} (stop={stop}, {len(pick)} אירועים)")
    try:
        res = extract_json(text, stop)
        summary = res.get("s")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("no summary")
    except (ValueError, AttributeError) as e:
        win_add(u, stamp, fails=1)
        print(f"סיכום יומי: תשובה לא תקינה ({e})")
        return False
    top = []
    for i in res.get("top", []) if isinstance(res.get("top"), list) else []:
        if isinstance(i, int) and 1 <= i <= len(pick) and pick[i - 1] not in top:
            top.append(pick[i - 1])
    if not top:
        top = pick[:DAILY_TOP]
    _write_json("daily.json", dict(base, summary=summary.strip(), top=top[:DAILY_TOP]))
    return True


# ------------------------------------------------------------ אירועים

def build_record(ev, batch, src_by_id, stamp):
    """אירוע מה-AI → רשומה לאתר. בלי AI נוסף – רק מה שכבר נוצר."""
    srcs, countries = [], []
    for iid in ev.get("item_ids", []) or []:
        if isinstance(iid, int) and 1 <= iid <= len(batch):
            it = batch[iid - 1]
            s = src_by_id.get(it["source"], {})
            entry = {"n": s.get("name", it["source"]), "k": it["kind"], "u": safe_link(it.get("link"))}
            if entry not in srcs and len(srcs) < MAX_LINKS_PER_EVENT:
                srcs.append(entry)
            c = s.get("country")
            if c and c not in countries:
                countries.append(c)
    status = ev.get("status") if ev.get("status") in ("new", "update", "confirmed") else "new"
    verify = "confirmed" if status == "confirmed" else ("verified" if ev.get("verified") else "rumor")
    return {"ref": hashlib.md5((str(ev.get("headline", "")) + stamp).encode()).hexdigest()[:6],
            "t": stamp, "h": str(ev.get("headline", "")), "s": str(ev.get("summary", "")),
            "topic": TOPIC_CODES.get(ev.get("tp"), OTHER_TOPIC), "ec": country_name(ev.get("ec")),
            "sc": countries, "v": verify, "imp": ev["importance"], "st": status,
            "of": ev.get("ref") if status != "new" and isinstance(ev.get("ref"), str) else None,
            "src": srcs}


def importance_of(ev):
    try:
        return min(max(int(ev.get("importance") or 1), 1), 3)
    except (TypeError, ValueError):
        return 1


# ------------------------------------------------------------ ריצה

def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not token or not chat:
        print("חסרים הסודות TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        sys.exit(1)

    with open(SOURCES_FILE, encoding="utf-8") as f:
        sources = normalize_sources(json.load(f))
    settings, settings_ok = load_settings()
    print(f"הגדרות: טלגרם={'פעיל' if settings['telegram_enabled'] else 'כבוי'}, "
          f"AI={'פעיל' if settings['ai_enabled'] else 'כבוי'}, נושאים={active_topics(settings)}")

    st = load_state()
    first_run = st is None
    st = st or {}
    st.setdefault("seen", {})
    now = datetime.now(timezone.utc)
    events = prune_events(load_events(), now)
    try:
        run(st, first_run, settings, sources, events, token, chat, api_key, now)
    finally:   # שומרים תמיד – כדי שכל קריאת AI שבוצעה תיספר בתקרה גם אם משהו קרס
        save_state(st)
        _write_json("events.json", {"events": events})
        write_status(st, settings, settings_ok, sources, now)


def run(st, first_run, settings, sources, events, token, chat, api_key, now):
    src_names = {s["id"]: s["name"] for s in sources}
    src_by_id = {s["id"]: s for s in sources}
    today = now.astimezone(IL).strftime("%Y-%m-%d")
    week = now.astimezone(IL).strftime("%G-W%V")
    u = st.setdefault("usage", {})
    if u.get("day") != today:
        if u.get("day"):
            hist = u.setdefault("cost_hist", {})
            hist[u["day"]] = round(u.get("day_cost", 0.0), 5)
            for d in sorted(hist)[:-7]:
                del hist[d]
        u.update(day=today, day_calls=0, day_cost=0.0, cap_notified=False)
    if u.get("cost_reset") != COST_RESET:   # איפוס חד-פעמי: מכאן סופרים לפי החיוב האמיתי
        u.update(cost_reset=COST_RESET, cost_since=now.isoformat(timespec="seconds"), day_cost=0.0,
                 week_cost=0.0, total_cost=0.0, cost_hist={}, cap_notified=False)
        print(f"מוני העלות אופסו ({COST_RESET})")
    if u.get("week") != week:
        if u.get("week") and st.get("stats"):
            tg_send(token, chat, weekly_report(st, src_names))
            st["stats"] = {}
        u.update(week=week, week_cost=0.0, week_calls=0)

    stamp = now.isoformat()
    win_add(u, stamp, runs=1)
    if not first_run:
        issues = qa_check(u, now, src_names)
        if issues:
            tg_send(token, chat, "🩺 <b>בדיקת QA – נמצאו בעיות</b>\n• " +
                    "\n• ".join(html.escape(i) for i in issues))
        if now.astimezone(IL).hour >= HEALTH_HOUR and u.get("health_day") != today:
            if u.get("health_day"):
                tg_send(token, chat, health_report(u, now))
            else:
                u["w24"] = {"start": now.isoformat(), "runs": 1}
            u["health_day"] = today
        if u.get("version") != VERSION:
            tg_send(token, chat,
                    f"🟢 <b>גרסה {VERSION} פעילה</b>\n"
                    f"סיכום AI רק ב-7:00, 14:00 ו-22:00, או בכפתור \"סכם עכשיו\" באתר (הגדרות).\n"
                    f"דחופים 🔴 בטלגרם מגיעים בזמני הסיכום. סיכום היום באתר ב-22:00.\n{SITE_URL}")
    u["version"] = VERSION

    active = [s for s in sources if source_active(s, settings)]
    print(f"מקורות פעילים: {len(active)}/{len(sources)}")
    items, failed = collect(active)
    st["last_failed"] = failed
    if failed:
        win_add(u, stamp, src_fail=failed)
    new, ids = [], set()
    for it in items:
        if it["id"] in st["seen"] or it["id"] in ids:
            continue
        ids.add(it["id"])
        new.append(it)
    for it in new:
        st["seen"][it["id"]] = stamp

    if first_run:
        local_filter(new, st)  # בונה מאגר כפילויות מהקיים, בלי לשלוח
        msg = (f"🟢 <b>גרסה {VERSION} פעילה</b>\n"
               f"כל הידיעות באתר, כאן רק דחופים 🔴 והתראות מערכת.\n{SITE_URL}\n\n"
               f"מקורות פעילים: {len(active)}")
        if failed:
            msg += f"\nנכשלו: {html.escape(', '.join(src_names.get(f, f) for f in failed))}"
        tg_send(token, chat, msg)
        return

    fresh = [i for i in new if i["when"] is None or now - i["when"] <= MAX_AGE]
    for it in fresh:
        bump(st, it["source"], "in")
    good, junk, dups = local_filter(fresh, st)
    for it in junk:
        bump(st, it["source"], "junk")
    for it in dups:
        bump(st, it["source"], "dup")
    queue_add(st, good, now)
    print(f"חדשים {len(new)}, טריים {len(fresh)}, אחרי סינון מקומי {len(good)} "
          f"(זבל {len(junk)}, כפול {len(dups)}), ממתינות לסיכום {len(st['pending'])}")

    why = summary_due(u, now, settings, api_key)
    if why:
        summarize_pending(st, why, settings, sources, events, token, chat, api_key, now, stamp)
    maybe_daily(st, events, settings, api_key, now)   # אחרי הסיכום – כדי שיכלול את אירועי 22:00


# ------------------------------------------------------------ תור וזמני סיכום

def queue_add(st, good, now):
    """ידיעות שעברו סינון מקומי → תור. נשמרות בין ריצות עד הסיכום הבא (לא הולכות לאיבוד)."""
    q = st.setdefault("pending", [])
    for it in good:
        q.append({"id": it["id"], "kind": it["kind"], "source": it["source"], "clean": it["clean"],
                  "link": it.get("link", ""), "when": it["when"].isoformat() if it.get("when") else None,
                  "added": now.isoformat()})
    queue_prune(st, now)


def queue_prune(st, now):
    q = []
    for it in st.get("pending", []):
        t = parse_date(it.get("when") or it.get("added") or "")
        if t and now - t <= PENDING_MAX_AGE:
            q.append(it)
    q.sort(key=lambda i: i.get("when") or i.get("added") or "")
    st["pending"] = q[-PENDING_MAX:]


def summary_slot(now):
    """שעת הסיכום שהחלון שלה פתוח עכשיו (7/14/22) או None."""
    h = now.astimezone(IL).hour
    for s in SUMMARY_SLOTS:
        if s <= h < s + SUMMARY_WINDOW_H:
            return s
    return None


def next_summary(now):
    il = now.astimezone(IL)
    for add in range(0, 2):
        d = (il + timedelta(days=add)).date()
        for s in SUMMARY_SLOTS:
            t = datetime(d.year, d.month, d.day, s, tzinfo=IL)
            if t > il:
                return t.astimezone(timezone.utc)
    return None


def read_refresh(path=None):
    """refresh.json מהאתר → זמן הבקשה, או None. קובץ חסר/שבור = אין בקשה."""
    try:
        with open(path or REFRESH_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    return parse_date(raw.get("requested", "")) if isinstance(raw, dict) and isinstance(raw.get("requested"), str) else None


def summary_due(u, now, settings, api_key):
    """'slot' / 'manual' / None. כל בקשה מטופלת פעם אחת – גם אם נדחתה (הגנת עלות)."""
    why = None
    req = read_refresh()
    done = parse_date(u.get("refresh_done", ""))
    if req and (not done or req > done):
        u["refresh_done"] = req.isoformat()
        last = parse_date(u.get("last_ai", ""))
        if now - req > timedelta(hours=REFRESH_MAX_AGE_H) or req - now > timedelta(minutes=10):
            u["refresh_note"] = "בקשה ישנה – לא טופלה"
        elif last and now - last < timedelta(minutes=MANUAL_MIN_GAP_MIN):
            u["refresh_note"] = f"סיכום אחרון לפני פחות מ-{MANUAL_MIN_GAP_MIN} דקות – לא סוכם שוב"
        else:
            u["refresh_note"] = ""
            why = "manual"
    slot = summary_slot(now)
    if slot is not None:
        key = f"{now.astimezone(IL).strftime('%Y-%m-%d')}@{slot}"
        if u.get("sum_slot") != key:
            u["sum_slot"] = key            # פעם אחת בכל חלון – גם אם ייכשל
            why = why or "slot"
    if why and not (settings["ai_enabled"] and api_key and active_topics(settings)):
        print("זמן סיכום, אבל AI כבוי / אין מפתח / אין נושאים – מדלג")
        if why == "manual":
            u["refresh_note"] = "סיכום AI כבוי בהגדרות"
        return None
    return why


def summarize_pending(st, why, settings, sources, events, token, chat, api_key, now, stamp):
    """מסכם את התור: עד SUMMARY_MAX_CALLS קריאות של MAX_ITEMS_PER_CALL ידיעות (החדשות ביותר)."""
    u = st["usage"]
    queue_prune(st, now)
    q = st["pending"]
    if not q:
        print(f"סיכום ({why}): אין ידיעות ממתינות – בלי AI")
        u["last_ai"] = stamp
        return
    take = q[-MAX_ITEMS_PER_CALL * SUMMARY_MAX_CALLS:]
    if len(q) > len(take):
        print(f"{len(q) - len(take)} ידיעות ישנות בתור לא ייכנסו לסיכום")
    chunks = [take[i:i + MAX_ITEMS_PER_CALL] for i in range(0, len(take), MAX_ITEMS_PER_CALL)]
    for chunk in chunks:
        if caps_reached(u):
            if not u.get("cap_notified"):
                tg_send(token, chat, f"⏸️ הגעתי לתקרה היומית (${u.get('day_cost', 0):.2f}, "
                                     f"{u.get('day_calls', 0)} קריאות). ממשיך מחר.")
                u["cap_notified"] = True
            break
        if is_paused(u, now):
            print(f"מושהה עד {u.get('paused_until')}")
            break
        batch = [dict(it, when=parse_date(it["when"]) if it.get("when") else None) for it in chunk]
        if not summarize_batch(st, batch, settings, sources, events, token, chat, api_key, now, stamp):
            break
        done = {it["id"] for it in chunk}
        st["pending"] = [it for it in st["pending"] if it["id"] not in done]
    else:
        st["pending"] = []          # כל מה שלא נכנס (ישן מדי) – יוצא מהתור


def summarize_batch(st, batch, settings, sources, events, token, chat, api_key, now, stamp):
    """קריאת סיכום אחת (+ניסיון חוזר עם חצי כשנחתך). True = הצליח."""
    u = st["usage"]
    src_names = {s["id"]: s["name"] for s in sources}
    src_by_id = {s["id"]: s for s in sources}
    batch.sort(key=lambda i: i["when"] or now)
    cutoff = now - timedelta(hours=RECENT_EVENTS_HOURS)
    recent = [e for e in st.get("events", []) if parse_date(e["t"]) and parse_date(e["t"]) >= cutoff]
    recent = recent[-RECENT_EVENTS_KEEP:]
    recent_for_ai = [{"ref": e["ref"], "headline": e["h"], "verified": e["v"]} for e in recent]
    topic_codes = [CODE_OF_TOPIC[t] for t in active_topics(settings)]

    result, err = None, None
    for attempt in range(2):
        try:
            result, tin, tout, stop = call_claude(api_key, batch, recent_for_ai, topic_codes)
        except Exception as e:          # שגיאת API/רשת – לא מנסים שוב
            err = e
            break
        cost = account(u, stamp, tin, tout, stop)
        print(f"AI ניסיון {attempt + 1}: {tin} in / {tout} out = ${cost:.4f} (stop={stop}, {len(batch)} ידיעות)")
        if isinstance(result, dict):
            break
        result = None
        err = ValueError(f"תשובה לא תקינה (stop={stop})")
        if stop == "max_tokens" and len(batch) > 5:
            batch = batch[-(len(batch) // 2):]   # נחתך – מנסים עם חצי מהידיעות
        if caps_reached(u):
            break
    if result is None:
        u["fails"] = u.get("fails", 0) + 1
        win_add(u, stamp, fails=1)
        print(f"שגיאת AI ({u['fails']} ברצף): {err}")
        hint = "\n(נגמר הקרדיט – צריך לטעון)" if re.search(r"credit|balance", str(err), re.I) else ""
        if u["fails"] >= FAIL_PAUSE_AFTER:
            u["paused_until"] = (now + timedelta(minutes=FAIL_PAUSE_MIN)).isoformat()
            u["fails"] = 0
            tg_send(token, chat, f"⚠️ {FAIL_PAUSE_AFTER} כישלונות ברצף – משהה את הסיכום לשעה.\n"
                                 f"{html.escape(str(err)[:200])}{hint}")
        elif u.get("fails") == 1 and hint:
            tg_send(token, chat, f"⚠️ הסיכום נכשל: {html.escape(str(err)[:200])}{hint}")
        return False
    u["fails"] = 0
    u["last_ai"] = stamp

    for key in ("junk", "dup"):
        for iid in result.get(key, []) if isinstance(result.get(key), list) else []:
            if isinstance(iid, int) and 1 <= iid <= len(batch):
                bump(st, batch[iid - 1]["source"], key)

    tops = active_topics(settings)
    all_topics = len(tops) == len(TOPICS)
    raw_events = [e for e in result.get("events", []) if isinstance(e, dict)] \
        if isinstance(result.get("events"), list) else []
    kept, dropped = [], 0
    for ev in raw_events:
        ev["importance"] = importance_of(ev)
        topic = TOPIC_CODES.get(ev.get("tp"))
        if (topic is None and not all_topics) or (topic is not None and topic not in tops):
            dropped += 1
            continue
        ec = settings["event_countries"]
        if ec and country_name(ev.get("ec")) not in ec:
            dropped += 1
            continue
        kept.append(ev)
    if dropped:
        print(f"{dropped} אירועים סוננו לפי נושא/מדינה")

    by_ref = {e.get("ref"): e for e in events}
    stored = st.setdefault("events", [])
    urgent = []
    for ev in kept:
        for iid in ev.get("item_ids", []) or []:
            if isinstance(iid, int) and 1 <= iid <= len(batch):
                bump(st, batch[iid - 1]["source"], "used")
        rec = build_record(ev, batch, src_by_id, stamp)
        if rec["st"] == "confirmed" and rec["of"] in by_ref:
            by_ref[rec["of"]]["v"] = "confirmed"
        events.insert(0, rec)
        if ev["importance"] >= MIN_IMPORTANCE:
            stored.append({"ref": rec["ref"], "h": rec["h"], "v": rec["v"] != "rumor", "t": stamp})
        if ev["importance"] >= TG_MIN_IMPORTANCE:
            urgent.append(ev)
    st["events"] = stored[-60:]

    sent_ok = 0
    if settings["telegram_enabled"]:
        for ev in urgent[:MAX_MSGS_PER_RUN]:
            if tg_send(token, chat, fmt_event(ev, batch, src_names, now)):
                sent_ok += 1
            time.sleep(3.2)
    elif urgent:
        print(f"טלגרם כבוי בהגדרות – {len(urgent)} דחופים לא נשלחו (נשמרו באתר)")
    win_add(u, stamp, sent=sent_ok)
    print(f"נשמרו {len(kept)} אירועים לאתר, נשלחו לטלגרם {sent_ok}/{len(urgent)} דחופים")
    return True


if __name__ == "__main__":
    main()
