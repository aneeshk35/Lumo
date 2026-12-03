#!/usr/bin/env python3
"""Lumo: multiplayer SAT practice game server.

Zero dependencies: Python 3 standard library only.
Real-time updates via Server-Sent Events (SSE); actions via JSON POST.
"""

import copy
import hashlib
import json
import mimetypes
import os
import queue
import random
import re
import string
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import accounts
import bots

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DATA_DIR = os.path.join(BASE_DIR, "data")
DESMOS_KEY_FILE = os.path.join(DATA_DIR, "desmos_key.txt")

# Desmos's publicly documented demo key. Fine for local development; a real
# deployment should supply its own via DESMOS_API_KEY or data/desmos_key.txt.
DESMOS_DEMO_KEY = "dcb31709b452b1cf9dc26972add0fda6"


def desmos_api_key():
    key = (os.environ.get("DESMOS_API_KEY") or "").strip()
    if key:
        return key
    try:
        with open(DESMOS_KEY_FILE, encoding="utf-8") as f:
            key = f.read().strip()
            if key:
                return key
    except OSError:
        pass
    return DESMOS_DEMO_KEY

PORT = int(os.environ.get("PORT", 3000))

# When the frontend is hosted separately (e.g. on Vercel) the browser calls this
# server cross-origin. List those origins in ALLOWED_ORIGINS, comma separated.
# Same-origin deploys need nothing: the header is only sent for listed origins.
# The production frontend is always allowed so it works even without the env var.
ALLOWED_ORIGINS = ["https://lumosat.vercel.app"] + [
    o.strip().rstrip("/") for o in (os.environ.get("ALLOWED_ORIGINS") or "").split(",") if o.strip()
]

with open(os.path.join(DATA_DIR, "questions.json"), encoding="utf-8") as f:
    QUESTIONS = json.load(f)
# Generated math drills, about a quarter of them typed-answer (tools/gen_math.py).
MATH_FILE = os.path.join(DATA_DIR, "math.json")
if os.path.exists(MATH_FILE):
    with open(MATH_FILE, encoding="utf-8") as f:
        QUESTIONS += json.load(f)
# Reading and Writing: AI-written grammar and transition questions plus College Board practice
# questions, as plain text (see the README). This file holds every English question.
ENGLISH_FILE = os.path.join(DATA_DIR, "english.json")
if os.path.exists(ENGLISH_FILE):
    with open(ENGLISH_FILE, encoding="utf-8") as f:
        QUESTIONS += json.load(f)
# Figures (tools/gen_figures.py): SVGs for existing questions plus questions
# that are answered from a graph, diagram, chart, or table.
FIGURES_FILE = os.path.join(DATA_DIR, "figures.json")
if os.path.exists(FIGURES_FILE):
    with open(FIGURES_FILE, encoding="utf-8") as f:
        _figures = json.load(f)
    for _q in QUESTIONS:
        if _q["id"] in _figures["attach"]:
            _q["figure"] = _figures["attach"][_q["id"]]
    QUESTIONS += _figures["questions"]

QUESTIONS_BY_ID = {q["id"]: q for q in QUESTIONS}
# "More like this": math templates can build fresh copies of a question on
# demand. Those copies live here (not in the bank) so a session can serve them.
VARIANTS = {}
VARIANTS_MAX = 5000
# The template that writes each math skill, so a hand-written question can get
# generated copies of the same kind.
SKILL_TPL = {}
for _q in QUESTIONS:
    if _q.get("tpl"):
        SKILL_TPL.setdefault(_q["skill"], _q["tpl"])


def find_question(qid):
    return QUESTIONS_BY_ID.get(qid) or VARIANTS.get(qid)


def rich_for_play(q):
    """The pictured parts of a question that a player may see before answering. Never the
    explanation: it stays on the server until the answer is locked in."""
    rich = q.get("rich")
    return {k: v for k, v in rich.items() if k != "explanation"} if rich else None


def similar_questions(qid, count):
    """New questions like `qid`: generated copies for math, then other
    questions on the same skill, then the same domain and difficulty."""
    src = find_question(qid)
    if not src:
        return []
    out = []
    tpl = src.get("tpl") or SKILL_TPL.get(src["skill"])
    if tpl:
        try:
            import sys
            tools = os.path.join(BASE_DIR, "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import gen_math
            with LOCK:   # the generator keeps module-level state
                made = gen_math.variants(tpl, src["skill"], count,
                                         avoid={q["question"] for q in QUESTIONS if q.get("tpl") == tpl})
            for q in made:
                VARIANTS[q["id"]] = q
                out.append(q)
            while len(VARIANTS) > VARIANTS_MAX:
                VARIANTS.pop(next(iter(VARIANTS)))
        except Exception as e:   # never block practice on the generator
            print("variant generation failed:", e)
    for same in (lambda q: q["skill"] == src["skill"],
                 lambda q: q["domain"] == src["domain"] and q["difficulty"] == src["difficulty"]):
        if len(out) >= count:
            break
        taken = {q["id"] for q in out} | {qid}
        pool = [q for q in QUESTIONS if same(q) and q["id"] not in taken]
        random.shuffle(pool)
        out += pool[: count - len(out)]
    return out[:count]


# All saved state (accounts, classes, tutor applications, friends) lives in
# Supabase. Nothing is written to this server's disk.
DB = accounts.open_store(lambda msg: print(msg, flush=True))
ACCOUNTS = accounts.Accounts(DB)
ACCOUNT_ROUTES = {"/api/signup", "/api/login", "/api/me", "/api/save", "/api/logout"}
STORAGE_ROUTES = {"/api/class_create", "/api/class_join", "/api/class_list", "/api/class_get",
                  "/api/class_report", "/api/class_assign", "/api/class_leave",
                  "/api/tutor_apply", "/api/tutor_status", "/api/tutor_withdraw"}
PUBLIC_ROOT = os.path.realpath(PUBLIC_DIR)


def asset_version():
    """A short fingerprint of the site's own files. Render and Vercel deploy the
    same commit, so when this changes, the website changed too, and an open tab
    still running the old files is told to reload."""
    h = hashlib.sha256()
    for name in sorted(os.listdir(PUBLIC_DIR)):
        if name.endswith((".html", ".css", ".js")):
            with open(os.path.join(PUBLIC_DIR, name), "rb") as f:
                h.update(name.encode() + b"\0" + f.read())
    return h.hexdigest()[:12]


ASSET_VERSION = asset_version()
PAGE_ALIASES = {"/privacy": "/privacy.html", "/terms": "/terms.html"}  # short links to the legal pages
REPORT_REASONS = {"wrong-answer", "unclear", "difficulty", "display", "other"}
REPORTS_PER_HOUR = 20
REPORTS_SENT = {}     # reporter -> [timestamps] in the last hour
REPORTED = set()      # (reporter, question id): one report per question per player
MAX_BODY = 600 * 1024        # a profile is capped at 512 KB; nothing else is close
RATE = {}                    # ip -> (tokens, last refill)
RATE_LOCK = threading.Lock()
RATE_PER_SEC = 20            # sustained requests per second per address (a school shares one)
RATE_BURST = 120

# Content Security Policy for the page. Scripts only from this site, the pinned
# GSAP files on jsDelivr (also checked by SRI), and Desmos. No inline script,
# no eval, no plugins, no framing. Inline style attributes are allowed because
# the UI sets styles on elements; styles can't run code.
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://www.desmos.com",
    "style-src 'self' 'unsafe-inline' https://www.desmos.com",
    "img-src 'self' data: blob: https://www.desmos.com",
    "font-src 'self' data: https://www.desmos.com",
    "connect-src 'self' https://lumo-3vut.onrender.com https://www.desmos.com",
    "worker-src 'self' blob:",
    "frame-src 'self'",          # only the sandboxed Desmos frame below
    "frame-ancestors 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
])
# desmos-frame.html: Desmos compiles expressions with eval, so it gets its own
# document and policy. The parent loads it with sandbox="allow-scripts" (an
# opaque origin), so even code run by eval there can't touch the app's
# storage, cookies, or DOM.
DESMOS_FRAME = "desmos-frame.html"
DESMOS_CSP = "; ".join([
    "default-src 'none'",
    "script-src 'self' https://www.desmos.com 'unsafe-eval'",
    "style-src 'self' 'unsafe-inline' https://www.desmos.com",
    "img-src data: blob: https://www.desmos.com",
    "font-src data: https://www.desmos.com",
    "connect-src https://www.desmos.com",
    "worker-src blob:",
    "frame-ancestors 'self'",
    "base-uri 'none'",
    "form-action 'none'",
])

# Time per question in timed play (duels, 2v2, parties). Practice is untimed.
TIMER_MS = {"easy": 90000, "medium": 120000, "hard": 180000}
BASE_POINTS = {"easy": 500, "medium": 750, "hard": 1000}
STREAK_BONUS = 100
STREAK_CAP = 500
MAX_PLAYERS = 20
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

LOCK = threading.RLock()
PARTIES = {}
MATCH_QUEUE = []  # waiting tickets: {ticket, name, section, count, created, result}
QUEUE_TTL = 120  # seconds a matched ticket waits for its owner to collect it
# A searching player's page polls every 1.5s. A ticket unpolled for longer than
# this belongs to a closed tab and must never be matched with a real person.
WAIT_TTL = 8
NO_SHOW_SECS = 12  # a matched player who never connects is replaced by a bot
DUEL_REVEAL_SECS = 7

# 2v2: four players, two teams, one Reading specialist and one Math specialist
# per team. Answering inside your own specialty pays a bonus.
TEAM_SIZE = 2
TEAM_PLAYERS = 4
SPECIALIST_BONUS = 1.25

CLASSES = {}   # code -> class dict (mirrored to lumo_classes)
TUTORS = {}    # player id -> application dict (mirrored to lumo_tutors)
STORE_READY = threading.Event()  # set once the saved state has loaded from Supabase
PERSIST = queue.Queue()          # writes to Supabase, applied in order off the request path
MAX_PARTIES = 3000
MAX_QUEUE = 2000
PRESENCE = {}  # player id -> {code, name, elo, activity, lastSeen, invites, requests, friends}
PRESENCE_BY_CODE = {}  # friend code -> player id
PRESENCE_STORED = threading.Event()  # set once lumo_presence has loaded; until then rows stay in memory
PRESENCE_TTL = 45      # seconds without a ping before a friend reads as offline
PRESENCE_SWEEP = 86400  # without Supabase, drop presence rows untouched for a day
PRESENCE_SAVE_EVERY = 300  # at most one last-seen write per player per five minutes
MAX_FRIEND_REQUESTS = 30
FRIEND_ROUTES = {"/api/presence", "/api/friend_lookup", "/api/friend_respond", "/api/invite"}
INVITE_TTL = 90        # seconds an unaccepted duel invite survives
FRIEND_CODE_LEN = 6


def now_ms():
    return int(time.time() * 1000)


def log(event):
    """Security-relevant events go to stdout, which Render keeps as logs.
    Never pass passwords or tokens in here."""
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {event}", flush=True)


def persist(fn, *args):
    if DB:
        PERSIST.put((fn, args))


def persist_worker():
    while True:
        fn, args = PERSIST.get()
        for attempt in range(6):
            try:
                fn(*args)
                break
            except accounts.StorageError as err:
                log(f"storage write failed: {err}; retrying")
                time.sleep(min(30, 2 ** attempt))
        else:
            log("storage write dropped after retries")


def load_saved_state():
    """Pull classes, tutor applications, and friend codes into memory at boot.
    Retries until Supabase answers; the features stay closed until then."""
    while True:
        try:
            classes = DB.select("lumo_classes", columns="code,data")
            tutors = DB.select("lumo_tutors", columns="player_id,data")
            with LOCK:
                CLASSES.update({r["code"]: r["data"] for r in classes})
                TUTORS.update({r["player_id"]: r["data"] for r in tutors})
            if not load_presence():
                threading.Thread(target=retry_presence, daemon=True).start()
            STORE_READY.set()
            log(f"loaded {len(classes)} classes, {len(tutors)} tutor applications")
            return
        except accounts.StorageError as err:
            text = str(err)
            hint = (" (the secret key was rejected; check SUPABASE_SERVICE_KEY)" if "(401)" in text or "(403)" in text
                    else " (tables missing; run supabase/schema.sql in the SQL editor)" if "(404)" in text
                    else "")
            log(f"can't load saved state yet: {text}{hint}")
            time.sleep(10)


def save_class(code):
    cls = CLASSES.get(code)
    if cls is None:
        persist(DB.delete, "lumo_classes", {"code": code})
    else:
        persist(DB.upsert, "lumo_classes",
                {"code": code, "data": copy.deepcopy(cls), "updated_at": accounts.iso_now()}, "code")


def save_tutor(pid):
    app = TUTORS.get(pid)
    if app is None:
        persist(DB.delete, "lumo_tutors", {"player_id": pid})
    else:
        persist(DB.upsert, "lumo_tutors",
                {"player_id": pid, "data": copy.deepcopy(app), "updated_at": accounts.iso_now()}, "player_id")


PLAYER_KEY_RE = re.compile(r"^[A-Za-z0-9-]{20,64}$")


def player_id(body):
    """The browser's playerKey is a bearer secret for classes, friends, and
    tutoring. The server only ever keeps a hash of it, in memory and in
    Supabase, so a leaked table can't be used to impersonate anyone."""
    raw = str(body.get("playerKey") or "")
    if not PLAYER_KEY_RE.match(raw):
        return ""
    return hashlib.sha256(b"lumo-player:" + raw.encode()).hexdigest()[:40]


def clip(value, limit, fallback=""):
    """Trim any client-supplied string to a sane length, minus control characters."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value if value is not None else "")).strip()
    return text[:limit] or fallback


def clean_int(value, lo, hi, default=0):
    try:
        return max(lo, min(int(value), hi))
    except (TypeError, ValueError):
        return default


def generate_code(taken=None, length=5):
    """A short, human-readable code that avoids look-alike characters."""
    taken = PARTIES if taken is None else taken
    while True:
        code = "".join(random.choice(CODE_CHARS) for _ in range(length))
        if code not in taken:
            return code


def friend_code_ok(code):
    return len(code) == FRIEND_CODE_LEN and all(c in CODE_CHARS for c in code)


def presence_row(pid, code, name="", elo=1200, last_seen=None, requests=None):
    """Register a player under a friend code, in memory. Callers hold LOCK."""
    last_seen = time.time() if last_seen is None else last_seen
    row = {"code": code, "name": name, "elo": elo, "activity": "", "lastSeen": last_seen,
           "savedAt": last_seen, "invites": [], "requests": requests or [], "friends": set()}
    PRESENCE[pid] = row
    PRESENCE_BY_CODE[code] = pid
    return row


def save_presence(pid):
    """Friend codes, names, last-online times, and pending friend requests
    live in Supabase so a restart never wipes anyone's friends list."""
    row = PRESENCE.get(pid)
    if row is None:
        return
    row["savedAt"] = time.time()
    if not PRESENCE_STORED.is_set():
        return
    persist(DB.upsert, "lumo_presence", {
        "player_id": pid, "code": row["code"], "name": row["name"], "elo": row["elo"],
        "last_seen": int(row["lastSeen"]), "requests": copy.deepcopy(row["requests"]),
        "updated_at": accounts.iso_now(),
    }, "player_id")


def load_presence():
    """Pull every saved friend code into memory. False if lumo_presence can't
    be read yet (an older database), in which case rows stay in memory."""
    try:
        rows = []
        while True:
            page = DB.select("lumo_presence", columns="player_id,code,name,elo,last_seen,requests",
                             order="player_id.asc", limit=1000, extra={"offset": str(len(rows))})
            rows += page
            if len(page) < 1000:
                break
    except accounts.StorageError as err:
        hint = " (run supabase/schema.sql to add lumo_presence)" if "(404)" in str(err) else ""
        log(f"can't load friend codes yet: {err}{hint}")
        return False
    with LOCK:
        saved = set()
        for r in rows:
            code = str(r.get("code") or "")
            saved.add(r["player_id"])
            # Anyone who pinged before a late load keeps their newer row.
            if r["player_id"] in PRESENCE or code in PRESENCE_BY_CODE or not friend_code_ok(code):
                continue
            presence_row(r["player_id"], code, r.get("name") or "", r.get("elo") or 1200,
                         float(r.get("last_seen") or 0),
                         [q for q in (r.get("requests") or []) if isinstance(q, dict)])
        PRESENCE_STORED.set()
        for pid in [p for p in PRESENCE if p not in saved]:
            save_presence(pid)
    log(f"loaded {len(rows)} friend codes")
    return True


def retry_presence():
    while not load_presence():
        time.sleep(60)


NAME_JUNK = re.compile(r"[\x00-\x1f\x7f<>&\"'`\\]")


def sanitize_name(name):
    """Names are shown to other players. The client escapes them too; this is
    defence in depth against markup and control characters."""
    return (NAME_JUNK.sub("", str(name or "")).strip()[:16]) or "Player"


def clean_elo(elo):
    """Ratings are kept on the client; the server only relays them for pairing."""
    try:
        return max(100, min(int(elo), 4000))
    except (TypeError, ValueError):
        return 1200


DIFFICULTIES = ("easy", "medium", "hard")


def parse_number(text):
    """A typed answer as an exact Fraction, or None. Accepts 7, -3, 3.5, .5, 7/2."""
    from fractions import Fraction
    t = str(text or "").strip().replace("\u2212", "-").replace(" ", "")
    if not t or len(t) > 8:
        return None
    try:
        if t.count("/") == 1:
            num, den = t.split("/")
            if not num or not den or "." in den:
                return None
            return Fraction(Fraction(num), Fraction(den))
        return Fraction(t)
    except (ValueError, ZeroDivisionError):
        return None


def grade_response(q, text):
    """Grade a typed answer the way the digital SAT does: any equivalent form
    counts (7/2 = 3.5), and a long decimal counts if it is the true value
    rounded or cut off to at least three decimal places (2/3 as .666 or .667)."""
    got = parse_number(text)
    if got is None:
        return False
    raw = str(text).strip()
    places = len(raw.split(".", 1)[1]) if "." in raw and "/" not in raw else 0
    for ans in q["answers"]:
        want = parse_number(ans)
        if want is None:
            continue
        if got == want:
            return True
        if places >= 3 and abs(float(got) - float(want)) < 10 ** -places:
            return True
    return False


class Party:
    def __init__(self, code, settings, questions, mode="party"):
        self.code = code
        self.host_id = None
        self.players = {}  # pid -> player dict
        self.settings = settings
        self.questions = questions
        self.q_index = 0
        self.phase = "lobby"
        self.current_answers = {}  # pid -> {choice, points, correct}
        self.ends_at = 0
        self.timer = None
        # "party" (host controls), "duel" (1v1 ready-up + auto-advance), or
        # "team" (2v2: same ready-up and auto-advance, scores summed per team).
        self.mode = mode
        self.ready = set()  # pids that have readied up (duel and team modes)
        self.teams = {}     # pid -> "A" or "B"      (team mode only)
        self.roles = {}     # pid -> "rw" or "math"  (team mode only)
        # Practice has no per-question clock and no speed bonus; ranked duels,
        # 2v2, and multiplayer parties keep both.
        self.untimed = bool(settings.get("practice")) and mode == "party"
        self.bot_plans = {}  # pid -> this question's plan for each bot
        self.ranked = False  # set by the ranked queue; only these move Elo
        self.seen = []       # question ids to avoid on a rematch
        # The last reveal and final results, so a player whose event stream
        # dropped can catch up through /api/sync instead of freezing.
        self.last_reveal = None
        self.last_over = None
        self.over_personal = None

    def auto_advances(self):
        return self.mode in ("duel", "team")

    def assign_team(self, pid):
        """Seat the next arrival: A/B alternating, Reading then Math per team."""
        seat = sum(1 for x in self.teams if x in self.players and x != pid)
        self.teams[pid] = "A" if seat % 2 == 0 else "B"
        self.roles[pid] = "rw" if seat < TEAM_SIZE else "math"

    def team_scores(self):
        totals = {"A": {"team": "A", "score": 0, "correct": 0, "members": []},
                  "B": {"team": "B", "score": 0, "correct": 0, "members": []}}
        for pid, p in self.players.items():
            side = self.teams.get(pid)
            if side not in totals:
                continue
            totals[side]["score"] += p["score"]
            totals[side]["correct"] += p["correct"]
            totals[side]["members"].append(p["name"])
        return [totals["A"], totals["B"]]

    # ---- helpers ----
    def connected(self):
        return [p for p in self.players.values() if p["connected"]]

    def unique_name(self, name):
        taken = {p["name"] for p in self.players.values()}
        if name not in taken:
            return name
        i = 2
        while f"{name} {i}" in taken:
            i += 1
        return f"{name} {i}"

    def add_player(self, name, elo=None, bot=None, account=None):
        pid = uuid.uuid4().hex
        self.players[pid] = {
            "id": pid, "name": self.unique_name(sanitize_name(name)),
            "score": 0, "streak": 0, "correct": 0, "answers": [],
            "connected": True, "queues": [], "elo": clean_elo(elo),
            # A bot has no event stream; the server plays its turns (see bots.py).
            "bot": bot,
            # Signed-in players in ranked games: whose account the result goes to.
            "account": account,
        }
        return pid

    def humans(self):
        return [p for p in self.players.values() if not p["bot"] and p["connected"]]

    def lobby_state(self):
        return {
            "code": self.code,
            "mode": self.mode,
            "settings": self.settings,
            "players": [
                {"name": p["name"], "isHost": p["id"] == self.host_id, "elo": p["elo"],
                 "connected": p["connected"], "ready": p["id"] in self.ready,
                 "team": self.teams.get(p["id"]), "role": self.roles.get(p["id"]),
                 "bot": bool(p["bot"])}
                for p in self.players.values()
            ],
            "questionCount": len(self.questions),
            "teamSize": TEAM_SIZE if self.mode == "team" else None,
        }

    def leaderboard(self):
        board = [
            {"name": p["name"], "score": p["score"], "streak": p["streak"], "elo": p["elo"],
             "correct": p["correct"], "connected": p["connected"],
             "team": self.teams.get(p["id"]), "role": self.roles.get(p["id"]),
             "bot": bool(p["bot"])}
            for p in self.players.values()
        ]
        board.sort(key=lambda p: -p["score"])
        return board

    def public_question(self):
        q = self.questions[self.q_index]
        return {
            "id": q["id"],
            "index": self.q_index,
            "total": len(self.questions),
            "section": q["section"], "domain": q["domain"], "skill": q["skill"],
            "difficulty": q["difficulty"],
            "passage": q.get("passage"),
            "figure": q.get("figure"),
            "rich": rich_for_play(q),
            "type": q.get("type", "mcq"),
            "question": q["question"], "choices": q.get("choices") or [],
            "basePoints": BASE_POINTS[q["difficulty"]],
            "untimed": self.untimed,
            "durationMs": None if self.untimed else TIMER_MS[q["difficulty"]],
            "endsAt": None if self.untimed else self.ends_at,
            "serverNow": now_ms(),
        }

    def broadcast(self, event, data):
        payload = (event, json.dumps(data))
        for p in self.players.values():
            for q in list(p["queues"]):
                q.put(payload)

    def broadcast_personal(self, event, data, personal):
        """Like broadcast, but each player's copy carries `you`: their own
        name and result, so a client never has to find itself by name."""
        for p in self.players.values():
            if not p["queues"]:
                continue
            payload = (event, json.dumps(dict(data, you=personal(p))))
            for q in list(p["queues"]):
                q.put(payload)

    # ---- game flow ----
    def start_question(self):
        q = self.questions[self.q_index]
        self.phase = "question"
        self.current_answers = {}
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.untimed:
            self.ends_at = 0
        else:
            self.ends_at = now_ms() + TIMER_MS[q["difficulty"]]
            self.timer = threading.Timer(TIMER_MS[q["difficulty"]] / 1000 + 0.5, self.end_question)
            self.timer.daemon = True
            self.timer.start()
        self.broadcast("question", self.public_question())
        self.schedule_bots()

    # ---- answers (people and bots share one path) ----
    def submit(self, player, choice, response, frac=None):
        """Record an answer for the current question. `frac` is the share of
        the clock left; bots pass the one from their planned thinking time."""
        q = self.questions[self.q_index]
        if q.get("type") == "spr":
            correct = grade_response(q, response)
        else:
            correct = choice == q["answer"]
        if frac is None:
            if self.untimed:
                frac = 1.0   # practice: full points however long it takes
            else:
                remaining = max(0, self.ends_at - now_ms())
                if remaining <= 0:
                    return False
                frac = remaining / TIMER_MS[q["difficulty"]]

        points = 0
        if correct:
            player["streak"] += 1
            streak_bonus = min(STREAK_CAP, (player["streak"] - 1) * STREAK_BONUS)
            points = round(BASE_POINTS[q["difficulty"]] * (0.5 + 0.5 * frac)) + streak_bonus
            # 2v2: answering inside the section you were assigned pays extra.
            if self.mode == "team" and self.roles.get(player["id"]) == q["section"]:
                points = round(points * SPECIALIST_BONUS)
            player["score"] += points
            player["correct"] += 1
        else:
            player["streak"] = 0
        player["answers"].append({"qId": q["id"], "choice": choice, "response": response,
                                  "correct": correct, "points": points})
        self.current_answers[player["id"]] = {"choice": choice, "response": response,
                                              "points": points, "correct": correct}

        self.broadcast("answer_progress", {
            "answered": len(self.current_answers),
            "total": len(self.connected()),
        })
        if len(self.current_answers) >= len(self.connected()):
            t = threading.Timer(0.6, self.end_question)
            t.daemon = True
            t.start()
        elif not player["bot"] and all(p["id"] in self.current_answers for p in self.humans()):
            self.hurry_bots()
        return True

    # ---- bots ----
    def bots_list(self):
        return [p for p in self.players.values() if p["bot"]]

    def schedule_bots(self):
        """Give each bot a plan for this question and wake it when it's done thinking."""
        q = self.questions[self.q_index]
        rng = random.Random()
        self.bot_plans = {}
        for p in self.bots_list():
            plan = bots.plan_answer(p["bot"], q, TIMER_MS[q["difficulty"]], rng)
            plan["choice"], plan["response"] = bots.pick_choice(q, plan["correct"], rng)
            if plan["response"] and not plan["correct"] and grade_response(q, plan["response"]):
                plan["response"] = "-999"  # the "slip" happened to be right; keep it wrong
            self.bot_plans[p["id"]] = plan
            if not plan["timeout"]:
                self._wake_bot(p["id"], plan["delay"])

    def _wake_bot(self, pid, delay):
        index = self.q_index
        t = threading.Timer(delay, self._bot_answer, args=(pid, index))
        t.daemon = True
        t.start()

    def _bot_answer(self, pid, index):
        with LOCK:
            player = self.players.get(pid)
            plan = self.bot_plans.get(pid)
            if (self.phase != "question" or self.q_index != index or not player
                    or not plan or pid in self.current_answers):
                return
            q = self.questions[index]
            # Score from the bot's own thinking time, even when it's woken early
            # because every person has already answered.
            frac = max(0.0, 1 - plan["think"] / (TIMER_MS[q["difficulty"]] / 1000))
            self.submit(player, plan["choice"], plan["response"], frac)

    def hurry_bots(self):
        """Everyone real has answered. Don't make them sit through a bot's full
        thinking time: bots still due to answer do so within a few seconds, and
        a bot that was going to run out of time does it now."""
        index = self.q_index
        latest = 0.0
        for pid, plan in self.bot_plans.items():
            if pid in self.current_answers or plan["timeout"]:
                continue
            delay = min(plan["delay"], random.uniform(1.2, 3.5) * max(bots.BOT_PACE, 0.2))
            self._wake_bot(pid, delay)
            latest = max(latest, delay)
        if any(plan["timeout"] and pid not in self.current_answers
               for pid, plan in self.bot_plans.items()):
            t = threading.Timer(latest + 1.0, self._close_if, args=(index,))
            t.daemon = True
            t.start()

    def _close_if(self, index):
        with LOCK:
            if self.phase == "question" and self.q_index == index:
                self.end_question()

    def ready_bots(self):
        """Bots ready up a moment after the lobby opens, like a person would."""
        for p in self.bots_list():
            t = threading.Timer(random.uniform(1.5, 4.0) * max(bots.BOT_PACE, 0.2),
                                self._bot_ready, args=(p["id"],))
            t.daemon = True
            t.start()

    def _bot_ready(self, pid):
        with LOCK:
            if self.phase != "lobby" or pid not in self.players:
                return
            self.ready.add(pid)
            self.broadcast("lobby_update", self.lobby_state())
            self.maybe_start()

    def seat_bot(self, leaving_pid):
        """Put a bot in a ranked seat a person has left, so the others still get
        their game. The bot inherits the seat's team and role."""
        gone = self.players.pop(leaving_pid, None)
        team, role = self.teams.pop(leaving_pid, None), self.roles.pop(leaving_pid, None)
        self.ready.discard(leaving_pid)
        people = [p for p in self.players.values() if not p["bot"]]
        target = sum(p["elo"] for p in people) / len(people) if people else (gone or {}).get("elo", 1200)
        bot = bots.make_bot(random.Random(), target, {p["name"] for p in self.players.values()})
        pid = self.add_player(bot["name"], bot["elo"], bot=bot)
        if team:
            self.teams[pid], self.roles[pid] = team, role
        t = threading.Timer(random.uniform(1.0, 2.5) * max(bots.BOT_PACE, 0.2), self._bot_ready, args=(pid,))
        t.daemon = True
        t.start()
        return pid

    def replace_no_shows(self):
        """A matched player whose page never connected (a closed tab) gets a bot."""
        with LOCK:
            if self.phase != "lobby" or PARTIES.get(self.code) is not self:
                return
            missing = [p["id"] for p in self.players.values() if not p["bot"] and not p["queues"]]
            if not missing:
                return
            if len(missing) == len(self.humans()) and not any(p["queues"] for p in self.players.values()):
                PARTIES.pop(self.code, None)   # nobody showed up at all
                self.phase = "ended"
                return
            for pid in missing:
                self.seat_bot(pid)
            self.broadcast("lobby_update", self.lobby_state())
            self.maybe_start()

    def maybe_start(self):
        """Duels and 2v2 start once every seat is filled and ready."""
        connected = self.connected()
        needed = TEAM_PLAYERS if self.mode == "team" else 2
        if (self.phase == "lobby" and self.auto_advances() and len(connected) >= needed
                and all(p["id"] in self.ready for p in connected)):
            self.broadcast("game_started", {})
            self.start_question()

    def end_question(self):
        with LOCK:
            if self.phase != "question":
                return
            if self.timer:
                self.timer.cancel()
            self.phase = "reveal"
            q = self.questions[self.q_index]
            counts = [0, 0, 0, 0]
            per_player = {}
            for p in self.players.values():
                ans = self.current_answers.get(p["id"])
                if ans is None:
                    p["streak"] = 0
                    p["answers"].append({"qId": q["id"], "choice": None, "correct": False, "points": 0})
                    per_player[p["name"]] = {"correct": False, "points": 0}
                else:
                    if ans["choice"] is not None:
                        counts[ans["choice"]] += 1
                    per_player[p["name"]] = {"correct": ans["correct"], "points": ans["points"]}
            is_last = self.q_index >= len(self.questions) - 1
            spr = q.get("type") == "spr"
            def mine(p):
                ans = self.current_answers.get(p["id"])
                return {"name": p["name"], "answered": ans is not None,
                        "correct": bool(ans and ans["correct"]), "points": ans["points"] if ans else 0}

            self.last_reveal = {
                "type": q.get("type", "mcq"),
                "correctIndex": None if spr else q["answer"],
                "correctAnswer": q["answers"][0] if spr else None,
                "correctCount": sum(1 for a in self.current_answers.values() if a["correct"]),
                "explanation": q["explanation"],
                "explanationRich": (q.get("rich") or {}).get("explanation"),
                "counts": counts,
                "perPlayer": per_player,
                "leaderboard": self.leaderboard(),
                "isLast": is_last,
                "autoAdvanceSecs": DUEL_REVEAL_SECS if self.auto_advances() else None,
                "teamScores": self.team_scores() if self.mode == "team" else None,
            }
            self.broadcast_personal("reveal", self.last_reveal, mine)
            if self.auto_advances():
                self.timer = threading.Timer(DUEL_REVEAL_SECS, self.auto_advance)
                self.timer.daemon = True
                self.timer.start()

    def auto_advance(self):
        with LOCK:
            if self.phase != "reveal":
                return
            if self.q_index >= len(self.questions) - 1:
                self.end_game()
            else:
                self.q_index += 1
                self.start_question()

    def end_game(self):
        self.phase = "ended"
        board = self.leaderboard()
        total = len(self.questions)
        ratings = self.rate() if self.ranked else None

        breakdowns = {}
        for p in self.players.values():
            by_domain = {}
            for i, a in enumerate(p["answers"]):
                if i >= len(self.questions):
                    break
                domain = self.questions[i]["domain"]
                d = by_domain.setdefault(domain, {"correct": 0, "total": 0})
                d["total"] += 1
                if a["correct"]:
                    d["correct"] += 1
            breakdowns[p["name"]] = by_domain

        # Every question with its answer, so players can go back through the
        # match. Safe to send now: each one was already revealed at the time.
        review = []
        for q in self.questions:
            spr = q.get("type") == "spr"
            review.append({
                "id": q["id"], "section": q["section"], "domain": q["domain"], "skill": q["skill"],
                "difficulty": q["difficulty"], "type": q.get("type", "mcq"),
                "question": q["question"], "passage": q.get("passage"), "figure": q.get("figure"),
                "rich": q.get("rich"),
                "choices": q.get("choices") or [],
                "correctIndex": None if spr else q["answer"],
                "correctAnswer": q["answers"][0] if spr else None,
                "explanation": q["explanation"],
            })

        def personal(p):
            by_id = {a["qId"]: a for a in p["answers"]}
            answers = []
            for q in self.questions:
                a = by_id.get(q["id"])
                answers.append({"choice": a.get("choice") if a else None,
                                "response": a.get("response") if a else None,
                                "correct": bool(a and a["correct"]), "points": a["points"] if a else 0})
            return {"name": p["name"], "answers": answers}

        self.last_over = {
            "leaderboard": board, "total": total,
            "breakdowns": breakdowns, "review": review,
            "teamScores": self.team_scores() if self.mode == "team" else None,
            "ratings": ratings,
        }
        self.over_personal = personal
        self.broadcast_personal("game_over", self.last_over, personal)

    def sync_state(self, player):
        """Everything a client needs to catch up after missing events."""
        out = {"ok": True, "phase": self.phase, "index": self.q_index, "you": {"name": player["name"]}}
        if self.phase in ("question", "reveal"):
            out["question"] = self.public_question()
            out["answered"] = player["id"] in self.current_answers
        if self.phase == "reveal" and self.last_reveal:
            ans = self.current_answers.get(player["id"])
            out["reveal"] = dict(self.last_reveal, you={
                "name": player["name"], "answered": ans is not None,
                "correct": bool(ans and ans["correct"]), "points": ans["points"] if ans else 0})
        elif self.phase == "ended" and self.last_over:
            out["over"] = dict(self.last_over, you=self.over_personal(player))
        elif self.phase == "lobby":
            out["lobby"] = self.lobby_state()
        return out

    def rate(self):
        """Ranked Elo, computed here rather than trusted from the browser.
        Signed-in players' ratings come from their account and the result is
        written back to it; guests are rated from what their browser sent."""
        difficulty = (self.settings.get("difficulties") or ["medium"])[0]
        out = {}
        people = [p for p in self.players.values() if not p["bot"]]
        teams = self.team_scores() if self.mode == "team" else None
        for p in people:
            if teams:
                side = self.teams.get(p["id"])
                us = next((t for t in teams if t["team"] == side), None)
                them = next((t for t in teams if t["team"] != side), None)
                rivals = [o for o in self.players.values()
                          if self.teams.get(o["id"]) not in (None, side)]
                if not us or not them or not rivals:
                    continue
                opp_elo = sum(o["elo"] for o in rivals) / len(rivals)
                mine, theirs = us["score"], them["score"]
            else:
                others = [o for o in self.players.values() if o["id"] != p["id"]]
                if not others:
                    continue
                opp_elo, mine, theirs = others[0]["elo"], p["score"], others[0]["score"]
            score = 1.0 if mine > theirs else 0.5 if mine == theirs else 0.0
            expected = 1 / (1 + 10 ** ((opp_elo - p["elo"]) / 400))
            delta = round(32 * (score - expected))
            result = "win" if score == 1 else "tie" if score == 0.5 else "loss"
            out[p["name"]] = {"difficulty": difficulty, "delta": delta,
                              "elo": max(100, p["elo"] + delta), "result": result}
            if p.get("account"):
                persist(ACCOUNTS.record_result, p["account"], difficulty, delta, result)
        return out


SEEN_MAX = 3000


def clean_seen(raw):
    """Question ids a player has already answered, as sent by their browser."""
    if not isinstance(raw, list):
        return []
    return [str(i)[:48] for i in raw[-SEEN_MAX:] if isinstance(i, str)]


def question_kind(q):
    """What makes two questions 'the same kind': the generator template when
    there is one (same problem, different numbers), otherwise the skill."""
    return q.get("tpl") or q["skill"]


def pick_questions(settings, seen=()):
    """Deal a set. Questions in `seen` are skipped until the pool runs out,
    no kind repeats within a set until every kind has been used, and kinds
    seen recently are pushed to the back."""
    if settings.get("similar"):
        return similar_questions(settings["similar"], settings.get("count") or 5)
    # An explicit id list (mistake review) overrides the filters.
    ids = settings.get("ids")
    if ids:
        wanted = set(ids)
        pool = [q for q in QUESTIONS if q["id"] in wanted] + [VARIANTS[i] for i in ids if i in VARIANTS]
        random.shuffle(pool)
        return pool[: max(1, min(int(settings.get("count") or len(pool)), len(pool)))]

    section = settings["section"]
    domains = settings["domains"]
    difficulties = settings["difficulties"]
    skills = settings.get("skills") or []
    pool = [
        q for q in QUESTIONS
        if (section == "mixed" or q["section"] == section)
        and (not domains or q["domain"] in domains)
        and (not difficulties or q["difficulty"] in difficulties)
        and (not skills or q["skill"] in skills)
    ]
    if not pool:
        return []
    count = max(1, min(int(settings.get("count") or 10), len(pool)))
    seen = list(seen)
    seen_ids = set(seen)
    recent = {}
    for i in seen[-80:]:
        q = QUESTIONS_BY_ID.get(i)
        if q:
            recent[question_kind(q)] = recent.get(question_kind(q), 0) + 1

    # One ranking for every slot: something new before anything repeated, then
    # a kind this set hasn't had, then the least-used domain (so the thousand
    # generated grammar drills can't crowd out everything else), then a kind
    # not seen lately.
    picked, used_kinds, used_domains, taken = [], {}, {}, set()
    jitter = {q["id"]: random.random() for q in pool}
    while len(picked) < count:
        options = [q for q in pool if q["id"] not in taken]
        if not options:
            break
        best = min(options, key=lambda q: (
            q["id"] in seen_ids,
            used_kinds.get(question_kind(q), 0),
            used_domains.get(q["domain"], 0),
            recent.get(question_kind(q), 0),
            jitter[q["id"]]))
        picked.append(best)
        taken.add(best["id"])
        used_kinds[question_kind(best)] = used_kinds.get(question_kind(best), 0) + 1
        used_domains[best["domain"]] = used_domains.get(best["domain"], 0) + 1
    random.shuffle(picked)
    return picked


def clean_settings(raw):
    raw = raw or {}
    section = raw.get("section")
    if section not in ("math", "rw", "mixed"):
        section = "mixed"
    domains = raw.get("domains") if isinstance(raw.get("domains"), list) else []
    difficulties = raw.get("difficulties") if isinstance(raw.get("difficulties"), list) else []
    skills = raw.get("skills") if isinstance(raw.get("skills"), list) else []
    ids = raw.get("ids") if isinstance(raw.get("ids"), list) else []
    ids = [str(i) for i in ids][:30]
    try:
        count = max(1, min(int(raw.get("count", 10)), 30))
    except (TypeError, ValueError):
        count = 10
    return {"section": section, "domains": domains, "difficulties": difficulties,
            "skills": skills, "ids": ids, "count": count,
            # Solo practice: no clock and no speed scoring. Ranked play stays timed.
            "practice": bool(raw.get("practice")),
            "similar": str(raw.get("similar") or "")[:48]}


def handle_disconnect(party, player):
    """Called when a player's last SSE stream dies."""
    player["connected"] = False
    if party.phase == "lobby" and party.ranked and any(
            p["queues"] for p in party.players.values() if not p["bot"] and p["id"] != player["id"]):
        # Someone left a ranked lobby before it started: a bot takes the seat.
        was_host = player["id"] == party.host_id
        party.seat_bot(player["id"])
        if was_host:
            party.host_id = party.humans()[0]["id"]
        party.broadcast("lobby_update", party.lobby_state())
        party.maybe_start()
        return
    if party.phase == "lobby":
        party.players.pop(player["id"], None)

    # Bots never leave on their own, so a party with no people left is over.
    if not party.humans():
        if party.timer:
            party.timer.cancel()
        party.phase = "ended"
        PARTIES.pop(party.code, None)
        return

    if player["id"] == party.host_id:
        new_host = party.humans()[0]
        party.host_id = new_host["id"]
        party.broadcast("host_changed", {"hostName": new_host["name"]})
    party.broadcast("lobby_update", party.lobby_state())

    still_connected = party.connected()
    if party.phase == "question":
        if len(party.current_answers) >= len(still_connected):
            party.end_question()
        elif all(p["id"] in party.current_answers for p in party.humans()):
            party.hurry_bots()


def queue_peers(mode, section, difficulty):
    now = time.time()
    return [t for t in MATCH_QUEUE
            if t["mode"] == mode and t["section"] == section
            and t["difficulty"] == difficulty and not t["result"]
            and now - t["polled"] < WAIT_TTL]


def prune_queue():
    now = time.time()
    MATCH_QUEUE[:] = [t for t in MATCH_QUEUE
                      if now - t["polled"] < (QUEUE_TTL if t["result"] else WAIT_TTL)]


def seat_match(mode, section, difficulty, count, entrants, fill_bots=False):
    """Open a ranked party for `entrants` (queue tickets, plus the caller as a
    bare {name, elo} last). Tickets get their result filled in for the owner's
    next poll. With fill_bots, empty seats go to bots rated near the people."""
    needed = TEAM_PLAYERS if mode == "2v2" else 2
    settings = {"section": section, "domains": [], "difficulties": [difficulty], "count": count}
    code = generate_code()
    # Nobody at the table should get a question they've already answered.
    seen = [i for e in entrants for i in e.get("seen", [])][-SEEN_MAX * 2:]
    party = Party(code, settings, pick_questions(settings, seen), mode="team" if mode == "2v2" else "duel")
    party.seen = seen
    party.ranked = True
    seats = []
    for e in entrants:
        pid = party.add_player(e["name"], e["elo"], account=e.get("account"))
        if mode == "2v2":
            party.assign_team(pid)
        seats.append(pid)
        if "ticket" in e:
            e["result"] = {"code": code, "playerId": pid, "yourName": party.players[pid]["name"]}
    party.host_id = seats[0]
    if fill_bots:
        rng = random.Random()
        target = sum(e["elo"] for e in entrants) / len(entrants)
        while len(party.players) < needed:
            bot = bots.make_bot(rng, target, {p["name"] for p in party.players.values()})
            pid = party.add_player(bot["name"], bot["elo"], bot=bot)
            if mode == "2v2":
                party.assign_team(pid)
        party.ready_bots()
    PARTIES[code] = party
    t = threading.Timer(NO_SHOW_SECS, party.replace_no_shows)
    t.daemon = True
    t.start()
    return party, seats


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Idle or trickling connections are dropped instead of holding a thread.
    timeout = 30
    # Don't advertise the server software or Python version.
    server_version = "Lumo"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass  # keep stdout clean

    # ---------- helpers ----------
    def send_cors(self):
        """Echo the origin only when it is explicitly allowed."""
        origin = self.headers.get("Origin")
        if origin and origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")

    def send_security_headers(self, html=False, frame=False):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if frame else "DENY")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if html:
            self.send_header("Content-Security-Policy", DESMOS_CSP if frame else CSP)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_cors()
        self.send_security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_cors()
        self.send_security_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        """The request body, or None after an error response has been sent."""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            # Forces a CORS preflight for cross-site callers; plain HTML forms can't send this.
            self.send_json({"error": "Send JSON."}, 415)
            return None
        length = clean_int(self.headers.get("Content-Length"), -1, 10 ** 9, -1)
        if length < 0 or length > MAX_BODY:
            self.send_json({"error": "Request too large."}, 413)
            self.close_connection = True
            return None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            self.send_json({"error": "Bad JSON."}, 400)
            return None
        if not isinstance(body, dict):
            self.send_json({"error": "Bad JSON."}, 400)
            return None
        return body

    def throttled(self):
        """A per-address token bucket in front of every API call."""
        ip = self.client_ip()
        if not ip:
            return False
        now = time.time()
        with RATE_LOCK:
            if len(RATE) > 20000:
                for k in [k for k, v in RATE.items() if now - v[1] > 60]:
                    RATE.pop(k, None)
            tokens, last = RATE.get(ip, (RATE_BURST, now))
            tokens = min(RATE_BURST, tokens + (now - last) * RATE_PER_SEC)
            if tokens < 1:
                RATE[ip] = (tokens, now)
                return True
            RATE[ip] = (tokens - 1, now)
        return False

    def get_party_player(self, body):
        party = PARTIES.get(str(body.get("code", "")).upper())
        if not party:
            return None, None
        player = party.players.get(body.get("player"))
        return party, player

    # ---------- routes ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") and self.throttled():
            return self.send_json({"error": "Slow down a little."}, 429)
        if parsed.path == "/api/events":
            return self.handle_events(parse_qs(parsed.query))
        self.serve_static(parsed.path)

    def do_POST(self):
        route = urlparse(self.path).path
        if self.throttled():
            log(f"rate-limited {self.client_ip()} {route}")
            return self.send_json({"error": "Slow down a little."}, 429)
        body = self.read_json()
        if body is None:
            return

        # Accounts talk to Supabase over the network, so they run outside the
        # game lock and never stall a live match.
        if route in ACCOUNT_ROUTES:
            return self.api_account(route, body)
        if route == "/api/report":
            return self.api_report(body)
        if route in FRIEND_ROUTES and DB and not STORE_READY.is_set():
            return self.send_json({"error": "Still connecting to the database.", "storageOff": True}, 503)
        if route in STORAGE_ROUTES and not STORE_READY.is_set():
            msg = ("Classes and tutoring need the database, which isn't connected."
                   if not DB else "Still connecting to the database. Try again in a few seconds.")
            return self.send_json({"error": msg, "storageOff": True}, 503)
        ladder = (None, None)
        if route == "/api/queue" and body.get("token") and ACCOUNTS.enabled:
            try:
                ladder = ACCOUNTS.ladder(body.get("token"))
            except accounts.StorageError as err:
                log(f"queue rating lookup failed: {err}")

        with LOCK:
            if route == "/api/create":
                return self.api_create(body)
            if route == "/api/join":
                return self.api_join(body)
            if route == "/api/stats":
                return self.api_stats()
            if route == "/api/bank":
                return self.api_bank()
            if route == "/api/rich":
                return self.api_rich(body)
            if route == "/api/search":
                return self.api_search(body)
            if route == "/api/config":
                key = desmos_api_key()
                return self.send_json({
                    "desmosKey": key,
                    "desmosIsDemoKey": key == DESMOS_DEMO_KEY,
                    # False when Supabase isn't connected: accounts are unavailable.
                    "accounts": ACCOUNTS.enabled,
                })
            if route == "/api/presence":
                return self.api_presence(body)
            if route == "/api/friend_lookup":
                return self.api_friend_lookup(body)
            if route == "/api/friend_respond":
                return self.api_friend_respond(body)
            if route == "/api/invite":
                return self.api_invite(body)
            if route == "/api/class_create":
                return self.api_class_create(body)
            if route == "/api/class_join":
                return self.api_class_join(body)
            if route == "/api/class_list":
                return self.api_class_list(body)
            if route == "/api/class_get":
                return self.api_class_get(body)
            if route == "/api/class_report":
                return self.api_class_report(body)
            if route == "/api/class_assign":
                return self.api_class_assign(body)
            if route == "/api/class_leave":
                return self.api_class_leave(body)
            if route == "/api/tutor_apply":
                return self.api_tutor_apply(body)
            if route == "/api/tutor_status":
                return self.api_tutor_status(body)
            if route == "/api/tutor_withdraw":
                return self.api_tutor_withdraw(body)
            if route == "/api/queue":
                return self.api_queue(body, ladder)
            if route == "/api/queue_status":
                return self.api_queue_status(body)
            if route == "/api/queue_cancel":
                return self.api_queue_cancel(body)

            party, player = self.get_party_player(body)
            if not party or not player:
                return self.send_json({"error": "Party not found."}, 404)

            if route == "/api/sync":
                return self.send_json(party.sync_state(player))
            if route == "/api/start":
                return self.api_start(party, player)
            if route == "/api/ready":
                return self.api_ready(party, player)
            if route == "/api/answer":
                return self.api_answer(party, player, body)
            if route == "/api/next":
                return self.api_next(party, player)
            if route == "/api/play_again":
                return self.api_play_again(party, player)

        self.send_json({"error": "Unknown endpoint."}, 404)

    # ---------- accounts ----------
    def client_ip(self):
        """The caller's address for rate limits, or '' for local development
        (no proxy and a loopback address), which isn't IP-limited."""
        forwarded = self.headers.get("X-Forwarded-For", "")
        if not forwarded and self.client_address[0] in ("127.0.0.1", "::1"):
            return ""
        return forwarded.split(",")[0].strip() or self.client_address[0]

    def api_account(self, route, body):
        if not ACCOUNTS.enabled:
            return self.send_json({"error": "Accounts are offline: the database isn't connected.",
                                   "storageOff": True}, 503)
        try:
            if route == "/api/signup":
                res = ACCOUNTS.signup(body.get("username"), body.get("password"),
                                      body.get("profile"), self.client_ip())
            elif route == "/api/login":
                res = ACCOUNTS.login(body.get("username"), body.get("password"), self.client_ip())
            elif route == "/api/me":
                res = ACCOUNTS.me(body.get("token"))
            elif route == "/api/save":
                res = ACCOUNTS.save(body.get("token"), body.get("profile"), body.get("rev"))
            else:
                res = ACCOUNTS.logout(body.get("token"))
        except accounts.StorageError as err:
            log(f"account storage error on {route}: {err}")
            return self.send_json({"error": "Couldn't reach account storage. Try again in a moment."}, 503)
        event = res.pop("event", None)
        if event:
            log(f"{event} from {self.client_ip() or 'local'}")
        return self.send_json(res, res.pop("status", 200))

    # ---------- question reports ----------
    def api_report(self, body):
        """A player flags a question. Saved straight to lumo_reports (outside
        the game lock) so the player only hears "sent" once it really is."""
        if not DB:
            return self.send_json({"error": "Reports need the database, which isn't connected.",
                                   "storageOff": True}, 503)
        qid = clip(body.get("questionId"), 48)
        q = find_question(qid)
        reason = body.get("reason") if body.get("reason") in REPORT_REASONS else None
        if not q or not reason:
            return self.send_json({"error": "That report is missing something."}, 400)
        reporter = player_id(body) or f"ip:{hashlib.sha256((self.client_ip() or 'local').encode()).hexdigest()[:16]}"
        now = time.time()
        with RATE_LOCK:
            mine = [t for t in REPORTS_SENT.get(reporter, []) if now - t < 3600]
            if len(mine) >= REPORTS_PER_HOUR:
                return self.send_json({"error": "That's a lot of reports in an hour. Try again later."}, 429)
            if (reporter, qid) in REPORTED:
                return self.send_json({"ok": True, "duplicate": True})
            if len(REPORTED) > 50000 or len(REPORTS_SENT) > 20000:
                REPORTED.clear()
                REPORTS_SENT.clear()
            REPORTS_SENT[reporter] = mine + [now]
            REPORTED.add((reporter, qid))
        answer = q["answers"][0] if q.get("type") == "spr" else (q.get("choices") or ["?"])[q.get("answer", 0)]
        row = {"question_id": qid, "reason": reason, "note": clip(body.get("note"), 300),
               "question": q["question"][:500], "answer": str(answer)[:200],
               "difficulty": q["difficulty"], "reporter": reporter, "name": sanitize_name(body.get("name"))}
        try:
            DB.insert("lumo_reports", row)
        except accounts.StorageError as err:
            with RATE_LOCK:
                REPORTED.discard((reporter, qid))
            log(f"report not saved: {err}")
            return self.send_json({"error": "Couldn't save the report. Try again in a moment."}, 503)
        log(f"question report {qid} ({reason})")
        return self.send_json({"ok": True})

    # ---------- bank ----------
    def api_rich(self, body):
        """The pictured parts of questions by id, never the explanation (that would give away the
        answer to a question in play). Saved mistakes keep their own explanation."""
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        found = {}
        for qid in [str(i) for i in ids][:30]:
            q = QUESTIONS_BY_ID.get(qid)
            if q and q.get("rich"):
                found[qid] = rich_for_play(q)
        return self.send_json({"rich": found})

    def api_bank(self):
        """Summary of the question bank for the Question Bank screen."""
        domains = {}
        for q in QUESTIONS:
            d = domains.setdefault(q["domain"], {
                "domain": q["domain"], "section": q["section"],
                "total": 0, "easy": 0, "medium": 0, "hard": 0, "skills": {},
            })
            d["total"] += 1
            d[q["difficulty"]] += 1
            d["skills"][q["skill"]] = d["skills"].get(q["skill"], 0) + 1
        out = []
        for d in domains.values():
            d["skills"] = sorted(
                ({"skill": s, "count": c} for s, c in d["skills"].items()),
                key=lambda s: (-s["count"], s["skill"]),
            )
            out.append(d)
        out.sort(key=lambda d: (d["section"] != "rw", d["domain"]))
        return self.send_json({"domains": out, "total": len(QUESTIONS)})

    def api_search(self, body):
        """Free-text search over question text, domain, and skill."""
        q = str(body.get("q", "")).strip().lower()
        if len(q) < 2:
            return self.send_json({"results": [], "query": q})
        terms = [t for t in q.split() if t]
        hits = []
        for item in QUESTIONS:
            hay = " ".join([
                item["question"], item.get("passage") or "",
                item["domain"], item["skill"], item["difficulty"],
            ]).lower()
            if all(t in hay for t in terms):
                text = item["question"]
                hits.append({
                    "id": item["id"], "domain": item["domain"], "skill": item["skill"],
                    "difficulty": item["difficulty"], "section": item["section"],
                    "question": text[:150] + ("…" if len(text) > 150 else ""),
                })
            if len(hits) >= 40:
                break
        return self.send_json({"results": hits, "query": q})

    # ---------- friends & presence ----------
    def api_presence(self, body):
        """Heartbeat. Registers this player, then reports back on their friends,
        their pending friend requests, and any duel invitations.

        Identity is the browser-generated playerKey (synced with an account when
        signed in). A key is a claim rather than proof; it is enough for a
        friends list and deliberately not enough for anything destructive.
        """
        key = player_id(body)
        if not key:
            return self.send_json({"error": "Missing player key."}, 400)
        now = time.time()

        if not DB:
            # No database: drop rows nobody has touched in a day so memory can't grow forever.
            for stale in [k for k, v in PRESENCE.items() if now - v["lastSeen"] > PRESENCE_SWEEP]:
                PRESENCE_BY_CODE.pop(PRESENCE[stale]["code"], None)
                PRESENCE.pop(stale, None)

        me = PRESENCE.get(key)
        dirty = False
        if not me:
            # Keep the code this browser already had if nobody else holds it.
            want = clip(body.get("friendCode"), FRIEND_CODE_LEN).upper()
            code = (want if friend_code_ok(want) and want not in PRESENCE_BY_CODE
                    else generate_code(PRESENCE_BY_CODE, FRIEND_CODE_LEN))
            me = presence_row(key, code)
            dirty = True
        name = sanitize_name(body.get("name"))
        try:
            elo = max(0, min(int(body.get("elo") or 1200), 9999))
        except (TypeError, ValueError):
            elo = me["elo"]
        dirty = dirty or name != me["name"] or elo != me["elo"]
        me["name"], me["elo"] = name, elo
        me["activity"] = clip(body.get("activity"), 40)
        me["lastSeen"] = now

        wanted = [clip(c, FRIEND_CODE_LEN).upper()
                  for c in (body.get("friends") or [])][:50]
        me["friends"] = set(wanted)
        # A request from someone already on my list is settled.
        kept = [r for r in me["requests"] if r.get("code") not in me["friends"]]
        if len(kept) != len(me["requests"]):
            me["requests"], dirty = kept, True
        if dirty or now - me["savedAt"] > PRESENCE_SAVE_EVERY:
            save_presence(key)

        friends = []
        for code in wanted:
            row = PRESENCE.get(PRESENCE_BY_CODE.get(code, ""))
            if not row:
                friends.append({"code": code, "name": "", "online": False,
                                "activity": "", "elo": None, "unknown": True})
                continue
            friends.append({
                "code": code, "name": row["name"], "elo": row["elo"],
                "online": now - row["lastSeen"] < PRESENCE_TTL,
                "activity": row["activity"],
                "lastSeen": int(row["lastSeen"] * 1000),
                # They haven't added me back yet.
                "requested": any(r.get("code") == me["code"] for r in row["requests"]),
            })

        requests = []
        for r in me["requests"]:
            sender = PRESENCE.get(PRESENCE_BY_CODE.get(r.get("code"), ""))
            requests.append({"code": r.get("code"), "when": int(r.get("when", 0) * 1000),
                             "name": (sender or {}).get("name") or r.get("name") or r.get("code")})

        me["invites"] = [i for i in me["invites"] if now - i["when"] < INVITE_TTL]
        invites, me["invites"] = me["invites"], []
        return self.send_json({"code": me["code"], "friends": friends,
                               "requests": requests, "invites": invites, "version": ASSET_VERSION})

    def api_friend_lookup(self, body):
        """Add a friend by code: finds them and leaves a friend request for them
        to accept, unless they already have this player on their list."""
        code = clip(body.get("code"), FRIEND_CODE_LEN).upper()
        target_id = PRESENCE_BY_CODE.get(code)
        if not target_id:
            return self.send_json({"found": False})
        target = PRESENCE[target_id]
        me = PRESENCE.get(player_id(body))
        if me and me is not target and me["code"] not in target["friends"]:
            if not any(r.get("code") == me["code"] for r in target["requests"]):
                target["requests"] = (target["requests"] + [
                    {"code": me["code"], "name": me["name"], "when": time.time()}
                ])[-MAX_FRIEND_REQUESTS:]
                save_presence(target_id)
        return self.send_json({"found": True, "code": code, "name": target["name"]})

    def api_friend_respond(self, body):
        """Accept or decline a pending friend request. Accepting is recorded on
        the client's friends list; here the request just stops being pending."""
        key = player_id(body)
        me = PRESENCE.get(key)
        code = clip(body.get("from"), FRIEND_CODE_LEN).upper()
        if not me:
            return self.send_json({"error": "Missing player key."}, 400)
        kept = [r for r in me["requests"] if r.get("code") != code]
        if len(kept) == len(me["requests"]):
            return self.send_json({"error": "That request is gone."}, 404)
        me["requests"] = kept
        if body.get("accept"):
            me["friends"].add(code)
        save_presence(key)
        sender = PRESENCE.get(PRESENCE_BY_CODE.get(code, ""))
        return self.send_json({"ok": True, "code": code, "name": (sender or {}).get("name") or code})

    def api_invite(self, body):
        """Push a duel invitation into a friend's next presence poll."""
        key = player_id(body)
        target = clip(body.get("toCode"), FRIEND_CODE_LEN).upper()
        party_code = clip(body.get("partyCode"), 5).upper()
        if party_code not in PARTIES:
            return self.send_json({"error": "That game no longer exists."}, 404)
        me = PRESENCE.get(key)
        row = PRESENCE.get(PRESENCE_BY_CODE.get(target, ""))
        if row:
            if len(row["invites"]) >= 10:
                return self.send_json({"error": "That player has too many pending invites."})
            row["invites"].append({
                "fromName": me["name"] if me else "A player",
                "fromCode": me["code"] if me else "",
                "partyCode": party_code,
                "mode": clip(body.get("mode"), 12, "duel"),
                "when": time.time(),
            })
            return self.send_json({"ok": True})
        return self.send_json({"error": "That friend is not online right now."})

    # ---------- classes ----------
    def class_view(self, cls, key):
        """A class as the caller is allowed to see it."""
        is_teacher = cls["teacherKey"] == key
        students = sorted(cls["students"].values(),
                          key=lambda st: (-st.get("points", 0), st.get("name", "")))
        return {
            "code": cls["code"], "name": cls["name"], "teacherName": cls["teacherName"],
            "isTeacher": is_teacher, "created": cls["created"],
            "assignment": cls.get("assignment"),
            "students": [{
                "name": st.get("name", ""),
                "attempted": st.get("attempted", 0),
                "correct": st.get("correct", 0),
                "points": st.get("points", 0),
                "accuracy": (round(100 * st["correct"] / st["attempted"])
                             if st.get("attempted") else None),
                "weakest": st.get("weakest", ""),
                "assignmentDone": st.get("assignmentDone") == (cls.get("assignment") or {}).get("id"),
                "lastSeen": st.get("lastSeen", 0),
                "isMe": st.get("key") == key,
            } for st in students],
        }

    def api_class_create(self, body):
        key = player_id(body)
        name = clip(body.get("className"), 40)
        if not key:
            return self.send_json({"error": "Missing player key."}, 400)
        if len(name) < 2:
            return self.send_json({"error": "Give the class a name of at least 2 characters."})
        mine = [c for c in CLASSES.values() if c["teacherKey"] == key]
        if len(mine) >= 10:
            return self.send_json({"error": "You already run 10 classes, which is the limit."})
        code = generate_code(CLASSES)
        CLASSES[code] = {
            "code": code, "name": name, "teacherKey": key,
            "teacherName": sanitize_name(body.get("name")),
            "created": int(time.time() * 1000), "assignment": None, "students": {},
        }
        save_class(code)
        return self.send_json({"ok": True, "class": self.class_view(CLASSES[code], key)})

    def api_class_join(self, body):
        key = player_id(body)
        code = clip(body.get("code"), 5).upper()
        cls = CLASSES.get(code)
        if not cls:
            return self.send_json({"error": "No class with that code. Check it with your teacher."})
        if cls["teacherKey"] == key:
            return self.send_json({"error": "You teach this class already."})
        if key not in cls["students"] and len(cls["students"]) >= 60:
            return self.send_json({"error": "That class is full (60 students max)."})
        student = cls["students"].setdefault(key, {"key": key})
        student["name"] = sanitize_name(body.get("name"))
        student["lastSeen"] = int(time.time() * 1000)
        student.setdefault("attempted", 0)
        student.setdefault("correct", 0)
        student.setdefault("points", 0)
        save_class(code)
        return self.send_json({"ok": True, "class": self.class_view(cls, key)})

    def api_class_list(self, body):
        key = player_id(body)
        out = []
        for cls in CLASSES.values():
            if cls["teacherKey"] == key or key in cls["students"]:
                out.append({
                    "code": cls["code"], "name": cls["name"],
                    "teacherName": cls["teacherName"],
                    "isTeacher": cls["teacherKey"] == key,
                    "size": len(cls["students"]),
                    "hasAssignment": bool(cls.get("assignment")),
                })
        out.sort(key=lambda c: (not c["isTeacher"], c["name"]))
        return self.send_json({"classes": out})

    def api_class_get(self, body):
        key = player_id(body)
        cls = CLASSES.get(clip(body.get("code"), 5).upper())
        if not cls:
            return self.send_json({"error": "Class not found."}, 404)
        if cls["teacherKey"] != key and key not in cls["students"]:
            return self.send_json({"error": "You are not in this class."}, 403)
        return self.send_json({"class": self.class_view(cls, key)})

    def api_class_report(self, body):
        """Students push their own totals up after finishing a session."""
        key = player_id(body)
        cls = CLASSES.get(clip(body.get("code"), 5).upper())
        if not cls or key not in cls["students"]:
            return self.send_json({"ok": False})
        stats = body.get("stats") or {}
        student = cls["students"][key]
        student["name"] = sanitize_name(body.get("name"))
        student["lastSeen"] = int(time.time() * 1000)
        for field in ("attempted", "correct", "points"):
            try:
                student[field] = max(0, min(int(stats.get(field) or 0), 10 ** 7))
            except (TypeError, ValueError):
                student[field] = 0
        student["weakest"] = clip(stats.get("weakest"), 48)
        done = clip(stats.get("assignmentDone"), 40)
        if done:
            student["assignmentDone"] = done
        save_class(cls["code"])
        return self.send_json({"ok": True})

    def api_class_assign(self, body):
        key = player_id(body)
        cls = CLASSES.get(clip(body.get("code"), 5).upper())
        if not cls:
            return self.send_json({"error": "Class not found."}, 404)
        if cls["teacherKey"] != key:
            return self.send_json({"error": "Only the teacher can set an assignment."}, 403)
        raw = body.get("assignment")
        if raw is None:
            cls["assignment"] = None
        else:
            settings = clean_settings(raw.get("settings"))
            if not pick_questions(settings):
                return self.send_json({"error": "No questions match those filters."})
            cls["assignment"] = {
                "id": uuid.uuid4().hex[:12],
                "title": clip(raw.get("title"), 60, "Practice set"),
                "settings": settings,
                "set": int(time.time() * 1000),
            }
            for student in cls["students"].values():
                student.pop("assignmentDone", None)
        save_class(cls["code"])
        return self.send_json({"ok": True, "class": self.class_view(cls, key)})

    def api_class_leave(self, body):
        key = player_id(body)
        code = clip(body.get("code"), 5).upper()
        cls = CLASSES.get(code)
        if not cls:
            return self.send_json({"ok": True})
        if cls["teacherKey"] == key:
            CLASSES.pop(code, None)  # the teacher leaving closes the class
        else:
            cls["students"].pop(key, None)
        save_class(code)
        return self.send_json({"ok": True})

    # ---------- tutor applications ----------
    def api_tutor_apply(self, body):
        key = player_id(body)
        if not key:
            return self.send_json({"error": "Missing player key."}, 400)
        name = clip(body.get("applicantName"), 40)
        email = clip(body.get("email"), 80)
        subjects = [clip(x, 40) for x in (body.get("subjects") or [])][:4]
        about = clip(body.get("about"), 800)
        if len(name) < 2:
            return self.send_json({"error": "Enter your full name."})
        if "@" not in email or "." not in email.split("@")[-1] or len(email) < 6:
            return self.send_json({"error": "Enter a valid email address."})
        if not subjects:
            return self.send_json({"error": "Pick at least one subject you can tutor."})
        if len(about) < 40:
            return self.send_json({"error": "Tell us a little more. The minimum is 40 characters."})
        app = {
            "name": name, "email": email,
            "grade": clip(body.get("grade"), 24),
            "score": clip(body.get("score"), 12),
            "subjects": subjects, "availability": clip(body.get("availability"), 40),
            "about": about, "status": "submitted",
            "submitted": int(time.time() * 1000),
            "stats": {
                "attempted": clean_int(body.get("attempted"), 0, 10 ** 7),
                "accuracy": clean_int(body.get("accuracy"), 0, 100),
            },
        }
        TUTORS[key] = app
        save_tutor(key)
        return self.send_json({"ok": True, "application": app})

    def api_tutor_status(self, body):
        key = player_id(body)
        return self.send_json({"application": TUTORS.get(key)})

    def api_tutor_withdraw(self, body):
        key = player_id(body)
        TUTORS.pop(key, None)
        save_tutor(key)
        return self.send_json({"ok": True})

    # ---------- stats & matchmaking ----------
    def api_stats(self):
        online = sum(
            1 for party in PARTIES.values() for p in party.players.values() if p["connected"]
        )
        by_section = {"math": 0, "rw": 0}
        for q in QUESTIONS:
            by_section[q["section"]] = by_section.get(q["section"], 0) + 1
        # People with the app open: anyone whose friends heartbeat arrived recently.
        now = time.time()
        active = sum(1 for p in PRESENCE.values() if now - p["lastSeen"] < PRESENCE_TTL)
        self.send_json({"bank": by_section, "online": online, "active": active, "queued": len(MATCH_QUEUE),
                        # Health: has saved state (and the friends table) loaded from Supabase?
                        "storage": {"ready": STORE_READY.is_set(), "friends": PRESENCE_STORED.is_set()}})

    def api_queue(self, body, ladder):
        """Join the ladder queue. 1v1 fills at two players, 2v2 at four. If no
        one else shows up in time, bots take the empty seats (see bots.py).
        `ladder` is (username, ratings) for a signed-in player, else (None, None)."""
        now = time.time()
        # Keep matched tickets around until their owner polls and collects the result.
        prune_queue()
        section = body.get("section") if body.get("section") in ("math", "rw", "mixed") else "mixed"
        # Each difficulty is its own ladder: players only meet others who picked
        # the same subject and difficulty, closest rating first.
        difficulty = body.get("difficulty") if body.get("difficulty") in DIFFICULTIES else "medium"
        account, ratings = ladder
        # A signed-in player's rating comes from their account, not the browser.
        elo = ratings["elos"][difficulty] if ratings else clean_elo(body.get("elo"))
        name = sanitize_name(body.get("name"))
        seen = clean_seen(body.get("seen"))
        count = clean_int(body.get("count") or 10, 3, 20, 10)
        mode = "2v2" if body.get("mode") == "2v2" else "1v1"
        if len(MATCH_QUEUE) >= MAX_QUEUE or len(PARTIES) >= MAX_PARTIES:
            return self.send_json({"error": "Lumo is at capacity right now. Try again in a minute."}, 503)
        needed = TEAM_PLAYERS if mode == "2v2" else 2

        waiting = queue_peers(mode, section, difficulty)
        waiting.sort(key=lambda t: abs(t["elo"] - elo))
        if len(waiting) >= needed - 1:
            party, seats = seat_match(mode, section, difficulty, count,
                                      waiting[: needed - 1] + [{"name": name, "elo": elo, "account": account,
                                                                "seen": seen}])
            mine = seats[-1]
            return self.send_json({"matched": True, "code": party.code, "playerId": mine,
                                   "yourName": party.players[mine]["name"], "mode": mode})

        ticket = uuid.uuid4().hex
        MATCH_QUEUE.append({"ticket": ticket, "name": name, "section": section, "mode": mode,
                            "difficulty": difficulty, "elo": elo, "count": count, "account": account,
                            "seen": seen,
                            "polled": now, "created": now, "bot_after": bots.bot_wait(),
                            "result": None})
        return self.send_json({"matched": False, "ticket": ticket, "mode": mode,
                               "waiting": len(waiting) + 1, "needed": needed})

    def api_queue_status(self, body):
        ticket = body.get("ticket")
        for t in list(MATCH_QUEUE):
            if t["ticket"] == ticket:
                now = time.time()
                t["polled"] = now
                if not t["result"] and now - t["created"] >= t["bot_after"]:
                    # Nobody else came: seat whoever is waiting on this ladder
                    # (longest-waiting first) and fill the rest with bots.
                    peers = queue_peers(t["mode"], t["section"], t["difficulty"])
                    peers.sort(key=lambda o: o["created"])
                    needed = TEAM_PLAYERS if t["mode"] == "2v2" else 2
                    group = [t] + [o for o in peers if o is not t][: needed - 1]
                    seat_match(t["mode"], t["section"], t["difficulty"], t["count"], group,
                               fill_bots=True)
                if t["result"]:
                    MATCH_QUEUE.remove(t)
                    return self.send_json(dict({"matched": True, "mode": t["mode"]}, **t["result"]))
                peers = len(queue_peers(t["mode"], t["section"], t["difficulty"]))
                needed = TEAM_PLAYERS if t["mode"] == "2v2" else 2
                return self.send_json({"matched": False, "waiting": peers, "needed": needed})
        return self.send_json({"matched": False, "expired": True})

    def api_queue_cancel(self, body):
        ticket = body.get("ticket")
        MATCH_QUEUE[:] = [t for t in MATCH_QUEUE if t["ticket"] != ticket]
        return self.send_json({"ok": True})

    def api_ready(self, party, player):
        if party.phase != "lobby":
            return self.send_json({"error": "Game already started."})
        party.ready.add(player["id"])
        party.broadcast("lobby_update", party.lobby_state())
        party.maybe_start()
        return self.send_json({"ok": True})

    # ---------- API ----------
    def api_create(self, body):
        if len(PARTIES) >= MAX_PARTIES:
            return self.send_json({"error": "Lumo is at capacity right now. Try again in a minute."}, 503)
        settings = clean_settings(body.get("settings"))
        seen = clean_seen(body.get("seen"))
        questions = pick_questions(settings, seen)
        if not questions:
            return self.send_json({"error": "No questions match those filters. Try widening them."})
        code = generate_code()
        party = Party(code, settings, questions)
        party.seen = seen
        pid = party.add_player(body.get("name"), body.get("elo"))
        party.host_id = pid
        PARTIES[code] = party
        self.send_json({"ok": True, "code": code, "playerId": pid,
                        "yourName": party.players[pid]["name"], "state": party.lobby_state()})

    def api_join(self, body):
        code = str(body.get("code", "")).strip().upper()
        party = PARTIES.get(code)
        if not party:
            return self.send_json({"error": "Party not found. Check the code."})
        if party.phase != "lobby":
            return self.send_json({"error": "That game already started. Ask the host for a rematch!"})
        if len(party.connected()) >= MAX_PLAYERS:
            return self.send_json({"error": "This party is full (20 players max)."})
        pid = party.add_player(body.get("name"), body.get("elo"))
        party.broadcast("lobby_update", party.lobby_state())
        self.send_json({"ok": True, "code": code, "playerId": pid,
                        "yourName": party.players[pid]["name"], "state": party.lobby_state()})

    def api_start(self, party, player):
        if player["id"] != party.host_id or party.phase != "lobby":
            return self.send_json({"error": "Only the host can start."})
        party.broadcast("game_started", {})
        party.start_question()
        self.send_json({"ok": True})

    def api_answer(self, party, player, body):
        if party.phase != "question" or player["id"] in party.current_answers:
            return self.send_json({"ok": False})
        q = party.questions[party.q_index]
        response = None
        choice = None
        if q.get("type") == "spr":
            response = str(body.get("response") or "").strip()[:8]
            if not response:
                return self.send_json({"ok": False})
        else:
            try:
                choice = int(body.get("choice"))
            except (TypeError, ValueError):
                return self.send_json({"ok": False})
            if not 0 <= choice <= 3:
                return self.send_json({"ok": False})
        if not party.submit(player, choice, response):
            return self.send_json({"ok": False, "error": "Time's up!"})
        self.send_json({"ok": True})

    def api_next(self, party, player):
        if player["id"] != party.host_id or party.phase != "reveal":
            return self.send_json({"error": "Only the host can advance."})
        if party.q_index >= len(party.questions) - 1:
            party.end_game()
        else:
            party.q_index += 1
            party.start_question()
        self.send_json({"ok": True})

    def api_play_again(self, party, player):
        if player["id"] != party.host_id or party.phase != "ended":
            return self.send_json({"error": "Only the host can restart."})
        party.questions = pick_questions(party.settings, party.seen)
        party.q_index = 0
        party.phase = "lobby"
        for pid in list(party.players):
            p = party.players[pid]
            if not p["connected"]:
                del party.players[pid]
            else:
                p.update(score=0, streak=0, correct=0, answers=[])
        party.broadcast("back_to_lobby", party.lobby_state())
        self.send_json({"ok": True})

    # ---------- SSE ----------
    def handle_events(self, params):
        code = (params.get("code", [""])[0]).upper()
        pid = params.get("player", [""])[0]
        with LOCK:
            party = PARTIES.get(code)
            player = party.players.get(pid) if party else None
            if not player:
                return self.send_json({"error": "Unknown party or player."}, 404)
            q = queue.Queue()
            player["queues"].append(q)
            player["connected"] = True

        self.send_response(200)
        self.send_cors()
        self.send_security_headers()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        with LOCK:
            party.broadcast("lobby_update", party.lobby_state())

        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    event, data = q.get(timeout=10)
                    msg = f"event: {event}\ndata: {data}\n\n".encode()
                    self.wfile.write(msg)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with LOCK:
                if q in player["queues"]:
                    player["queues"].remove(q)
                if not player["queues"] and PARTIES.get(code) is party:
                    handle_disconnect(party, player)

    # ---------- static files ----------
    def serve_static(self, path):
        if path == "/":
            path = "/index.html"
        path = PAGE_ALIASES.get(path, path)
        full = os.path.realpath(os.path.join(PUBLIC_DIR, path.lstrip("/\\")))
        name = os.path.basename(full)
        # Only real files inside public/, never dotfiles, and never anything a
        # symlink or ../ could reach outside it.
        if (os.path.commonpath([full, PUBLIC_ROOT]) != PUBLIC_ROOT or name.startswith(".")
                or not os.path.isfile(full)):
            return self.send_json({"error": "Not found"}, 404)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_security_headers(html=ctype == "text/html", frame=name == DESMOS_FRAME)
        # Pages, styles, and scripts are checked for a newer copy on every load,
        # so nobody keeps running an old design after a deploy. Fonts never change.
        if name.endswith((".html", ".css", ".js", ".json")):
            self.send_header("Cache-Control", "no-cache")
        elif "/fonts/" in full:
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if DB:
        threading.Thread(target=persist_worker, daemon=True).start()
        threading.Thread(target=load_saved_state, daemon=True).start()
        log("storage: Supabase")
    else:
        log("storage: OFF. Set SUPABASE_URL and SUPABASE_SERVICE_KEY to enable accounts, "
            "classes, tutoring, and saved friend codes. Games still work.")
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    log(f"Lumo running on http://localhost:{PORT}")
    server.serve_forever()
