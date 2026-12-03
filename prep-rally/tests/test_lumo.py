#!/usr/bin/env python3
"""End-to-end tests for Lumo.

Run the stack first: a stand-in for Supabase (the server has no local
storage), then the server with fast bots:
    python3 tests/fake_supabase.py &
    SUPABASE_URL=http://127.0.0.1:54321 SUPABASE_SERVICE_KEY=test-secret \
        LUMO_BOT_PACE=0.08 LUMO_BOT_WAIT=20 python3 server.py &
(LUMO_BOT_WAIT=20 keeps bots from taking a seat while a multiplayer test is
still adding its real players on a busy machine.)
then:
    python3 -m playwright install chromium      # once
    python3 tests/test_lumo.py                  # against http://localhost:3000

Each test prints PASS/FAIL and the script exits non-zero if anything fails.
Multiplayer tests use separate browser contexts so the two players don't share
localStorage (same-origin tabs otherwise share one profile).
"""

import json
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright

BASE = os.environ.get("LUMO_URL", "http://localhost:3000")
results = []

# Tests pick questions by what they are (typed answer, fraction answer, skill with enough
# company) and not by fixed ids, so they keep working when the question bank changes.
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")


def load_bank():
    out = []
    for name in ("english.json", "math.json", "questions.json"):
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            out += json.load(f)
    return out


BANK = load_bank()
TYPED = [q for q in BANK if q.get("type") == "spr"]
# an answer that is a fraction and also has decimal forms on file, like 9/7 and 1.286
FRACTION_Q = next(q for q in TYPED if any("/" in a for a in q["answers"]) and any("." in a for a in q["answers"]))
# a negative whole-number answer, to check that the minus sign shows up
NEGATIVE_Q = next(q for q in TYPED if len(q["answers"]) == 1 and re.fullmatch(r"-\d+", q["answers"][0]))
# a plain whole-number answer that is not 5 (one test answers 5 on purpose, to be wrong)
INVITE_Q = next(q for q in TYPED if re.fullmatch(r"\d+", q["answers"][0]) and q["answers"][0] != "5")
# a multiple-choice math question whose skill has at least five others, for "More like this"
SIMILAR_Q = next(q for q in BANK if q["section"] == "math" and q.get("type") != "spr"
                 and sum(1 for x in BANK if x["skill"] == q["skill"]) >= 6)


def has_picture(blocks):
    """True if question blocks (the `rich` form) contain an equation, graph, or table picture."""
    for b in blocks or []:
        if b["t"] in ("fig", "table"):
            return True
        segs = [s for item in b["c"] for s in item] if b["t"] in ("list", "quote") else b["c"]
        if any(not isinstance(s, str) for s in segs):
            return True
    return False


def check(name, condition, detail=""):
    results.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    return bool(condition)


def new_player(browser, name):
    """Fresh context with a pre-seeded profile, so the name modal is skipped."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    # Seed only on the first load. add_init_script runs on every navigation, so
    # overwriting unconditionally would wipe the profile on each reload and make
    # persistence impossible to test.
    page.add_init_script(
        # (top frame only: the sandboxed Desmos frame has no storage)
        "if (window === top && !localStorage.getItem('lumo-profile'))"
        f" localStorage.setItem('lumo-profile', JSON.stringify({{name: {name!r}}}))"
    )
    page.goto(BASE)
    page.wait_for_selector(".sb-item")
    return ctx, page


def wait_js(page, expr, timeout=8000):
    """Poll a JS expression until it's truthy. Playwright's wait_for_function
    compiles its predicate with eval, which the app's CSP (rightly) blocks."""
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        if page.evaluate(expr):
            return True
        page.wait_for_timeout(100)
    raise TimeoutError(f"timed out waiting for {expr}")


def nav(page, item):
    """Reach a destination the way a user does: rail picks the section, the tab
    row inside the page picks the screen. Single-screen sections have no tabs."""
    group = page.evaluate(
        "(n) => (NAV.find((g) => g.items.some((i) => i.name === n)) || {}).name", item)
    assert group, f"no nav section contains {item!r}"
    if page.locator("#v-match.active").count():
        # the test screen is full-window like the real SAT; leave through Exit
        page.once("dialog", lambda d: d.accept())
        page.click("#btn-exit-test")
        page.wait_for_timeout(300)
    page.click(f'.sb-item[data-navgroup="{group}"]')
    page.wait_for_timeout(250)
    tab = page.locator(f'.view.active .subnav-tab[data-navitem="{item}"]')
    if tab.count():
        tab.click()
    page.wait_for_timeout(350)


def answer_current(page, choice=0):
    """Pick a choice and lock it in; returns True if an answer was submitted.
    Typed-answer (grid-in) questions get a deliberately wrong number, since
    untimed practice waits for an answer instead of timing out."""
    if page.locator("#spr:not(.hidden)").count():
        page.fill("#spr-input", choice if isinstance(choice, str) else "-9999")
        page.wait_for_timeout(120)
        page.click("#btn-lock")
        return True
    btn = page.locator(f'#choice-grid .mchoice[data-i="{choice}"]')
    if btn.count() == 0:
        return False
    btn.click()
    page.wait_for_timeout(120)
    lock = page.locator("#btn-lock")
    if lock.is_enabled():
        lock.click()
        return True
    return False


def play_session(page, max_q=30, choice=0):
    """Answer through a whole session until the results screen appears."""
    for _ in range(max_q):
        if page.locator("#v-results.active").count():
            return True
        answer_current(page, choice)
        try:
            page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
        except Exception:
            return page.locator("#v-results.active").count() > 0
        nxt = page.locator("#btn-next")
        if nxt.is_visible():
            nxt.click()
            page.wait_for_timeout(500)
        else:
            page.wait_for_timeout(1200)  # duel auto-advance
    return page.locator("#v-results.active").count() > 0


# --------------------------------------------------------------------------
def test_first_run(browser):
    print("\n1. First run and identity")
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    check("name modal shown on first visit", page.locator("#name-overlay:not(.hidden)").count() == 1)
    check("first visit offers a new account first",
          "Create account" in page.inner_text("#btn-save-name"), page.inner_text("#btn-save-name"))
    page.click('[data-acct-tab="guest"]')
    page.fill("#name-input", "Aneesh")
    page.click("#btn-save-name")
    page.wait_for_timeout(300)
    check("modal closes after saving a name", page.locator("#name-overlay.hidden").count() == 1)
    check("greeting uses the name", "Aneesh" in page.inner_text("#greet-name"))
    check("sidebar identifies the player",
          "Aneesh" in page.get_attribute("#btn-user", "aria-label"))
    check("no page errors on boot", not errors, str(errors))
    ctx.close()


def test_navigation(browser):
    print("\n2. Every sidebar destination")
    ctx, page = new_player(browser, "Aneesh")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    rail = page.eval_on_selector_all(".sb-item", "els => els.map(e => e.dataset.navgroup)")
    items = page.evaluate("NAV.flatMap(g => g.items).map(i => i.name)")
    check("rail renders one button per section",
          rail == page.evaluate("NAV.map(g => g.name)"), f"got {rail}")
    check("rail stays short enough to scan", len(rail) <= 7, f"{len(rail)} rail buttons")
    check("the logo is branding, not a second Home button",
          page.locator("#sb-brand").evaluate("el => el.tagName") != "BUTTON"
          and page.locator('.sb-item[data-navgroup="Home"]').count() == 1)
    check("every destination is reachable from a section",
          all(page.evaluate("(n) => !!NAV.find(g => g.items.some(i => i.name === n))", n)
              for n in items), str(items))
    # The rail must not carry links that go nowhere. Rather than naming
    # screens, assert structurally that nothing routes to a placeholder.
    check("no dead links in nav",
          page.evaluate("NAV.flatMap(g => g.items).every(i => i.view && i.view !== 'soon')"),
          str(items))
    gaps = page.evaluate("""() => {
        const ys = [...document.querySelectorAll('.sb-item')].map(b => Math.round(b.getBoundingClientRect().y));
        return ys.slice(1).map((y, i) => y - ys[i]); }""")
    # sub-pixel layout rounding means gaps land within a pixel of each other
    check("rail spacing is uniform", max(gaps) - min(gaps) <= 2, str(gaps))
    # labels exist for screen readers but must stay invisible until hover
    check("rail shows no text at rest", page.evaluate("""() => {
        const items = document.querySelectorAll('.sb-item');
        const tips = [...document.querySelectorAll('.sb-item .sb-tip')];
        return tips.length === items.length && tips.every(t => getComputedStyle(t).opacity === '0'); }"""))
    for item in items:
        if item in ("Challenge Questions", "Full-Length Tests"):
            continue  # these launch games, covered separately
        nav(page, item)
        active = page.eval_on_selector_all(
            ".view.active", "els => els.map(e => e.id)")
        check(f"{item} opens one view", len(active) == 1, f"active={active}")
    check("no page errors while navigating", not errors, str(errors))
    ctx.close()


def test_question_bank(browser):
    print("\n3. Question Bank")
    ctx, page = new_player(browser, "Aneesh")
    nav(page, "Question Bank")
    page.wait_for_selector(".bank-card")
    total = page.inner_text("#bank-total")
    check("bank reports its size", total.replace(",", "").isdigit() and int(total.replace(",", "")) >= 128, total)
    check("8 domain cards", page.locator(".bank-card").count() == 8)
    check("reading and math split 4/4",
          page.locator("#bank-rw .bank-card").count() == 4 and
          page.locator("#bank-math .bank-card").count() == 4)

    page.click('#bank-diff .seg-btn[data-diff="hard"]')
    page.click('#bank-count .seg-btn[data-count="5"]')
    page.click('[data-bank-domain="Algebra"]')
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("domain practice launches", page.locator("#v-match.active").count() == 1)
    check("respects the 5-question setting", "of 5" in page.inner_text("#match-progress"),
          page.inner_text("#match-progress"))
    check("respects the hard filter", "hard" in page.inner_text("#q-kicker").lower(),
          page.inner_text("#q-kicker"))
    check("labelled as a bank drill", "BANK" in page.inner_text("#match-mode"))
    ctx.close()


def test_solo_and_mistakes(browser):
    print("\n4. Solo session, mistake log, and review")
    ctx, page = new_player(browser, "Aneesh")
    nav(page, "Question Bank")
    page.wait_for_selector(".bank-card")
    page.click('#bank-count .seg-btn[data-count="5"]')
    page.click('[data-bank-domain="Algebra"]')
    page.wait_for_selector("#v-match.active", timeout=8000)

    finished = play_session(page, max_q=8, choice=0)
    check("session reaches the results screen", finished)
    check("results show a score line", len(page.inner_text("#result-sub")) > 0)

    mistakes = page.evaluate("JSON.parse(localStorage.getItem('lumo-profile')).mistakes.length")
    check("missed questions were logged", mistakes > 0, f"{mistakes} logged")

    # Question review on the results screen, and the saved game log
    check("results show a question review", page.locator("#result-review-block:not(.hidden)").count() == 1)
    check("a button under the score jumps to the missed questions",
          page.locator("#btn-jump-review:not(.hidden)").count() == 1
          and f"Review the {mistakes} question" in page.inner_text("#btn-jump-review"),
          page.inner_text("#btn-jump-review"))
    missed_items = page.locator("#result-review .rv-item.miss, #result-review .rv-item.skip").count()
    check("review lists the missed questions", missed_items == mistakes, f"{missed_items} vs {mistakes}")
    check("missed questions open with the explanation",
          page.locator("#result-review .rv-body:not([hidden]) .why").count() == missed_items)
    check("review keeps a question's line breaks (systems of equations stay on separate lines)",
          page.evaluate("getComputedStyle(document.querySelector('#result-review .rv-detail .qt')).whiteSpace") == "pre-line")
    check("your pick and the right answer are marked",
          page.locator("#result-review .rv-choice.right, #result-review .ans-chip.right").count() >= 1)
    page.click('#result-rv-filter [data-f="all"]')
    check("'All' shows every question", page.locator("#result-review .rv-item").count() == 5,
          str(page.locator("#result-review .rv-item").count()))
    first = page.locator("#result-review .rv-head").first
    was = first.get_attribute("aria-expanded")
    first.click()
    check("a review card toggles open and closed", first.get_attribute("aria-expanded") != was)
    logged = page.evaluate("profile.matchLog.length")
    check("the game is saved to the history log", logged == 1, str(logged))
    page.click('#result-review-block [data-nav="Game History"]')
    page.wait_for_selector("#v-history.active", timeout=5000)
    check("Game History lists the game", page.locator("#history-list .hist-row").count() == 1)
    page.click("#history-list .hist-row")
    check("opening a past game shows its questions",
          page.locator("#history-review .rv-item").count() == missed_items
          and page.locator("#history-detail:not(.hidden)").count() == 1)
    page.click("#btn-history-back")
    check("back returns to the game list", page.locator("#history-list .hist-row:visible").count() == 1)

    nav(page, "Saved & Mistakes")
    check("mistake rows render", page.locator(".mistake").count() == mistakes)
    check("weakest domain identified", page.inner_text("#mk-weak") not in ("None yet", ""))

    # Review them, answering correctly using the stored answer keys.
    key = page.evaluate(
        "Object.fromEntries(JSON.parse(localStorage.getItem('lumo-profile'))"
        ".mistakes.map(m => [m.id, m.type === 'spr' ? m.correctAnswer : m.correctIndex]))")
    page.click("#btn-review-all")
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("review session launches", "REVIEW" in page.inner_text("#match-mode"))

    for _ in range(len(key) + 1):
        if page.locator("#v-results.active").count():
            break
        qid = page.evaluate("game.currentQ && game.currentQ.id")
        answer_current(page, key.get(qid, 0))
        try:
            page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
        except Exception:
            break
        nxt = page.locator("#btn-next")
        if nxt.is_visible():
            nxt.click()
            page.wait_for_timeout(500)

    left = page.evaluate("JSON.parse(localStorage.getItem('lumo-profile')).mistakes.length")
    check("correct answers retire mistakes", left == 0, f"{left} left")
    retry = page.evaluate("JSON.parse(localStorage.getItem('lumo-profile')).retryTotal")
    check("retry accuracy is tracked", retry > 0, f"retryTotal={retry}")
    ctx.close()


def test_planner_and_vocab(browser):
    print("\n5. Study Planner and Vocab")
    ctx, page = new_player(browser, "Aneesh")
    nav(page, "Study Planner")
    check("plan has tasks", page.locator("#planner-tasks .task").count() >= 5)
    before = page.inner_text("#planner-lbl")
    page.click("[data-plan-check]")
    page.wait_for_timeout(250)
    check("checking a task updates progress", page.inner_text("#planner-lbl") != before,
          f"{before} -> {page.inner_text('#planner-lbl')}")
    badge = page.locator('.sb-item[data-navgroup="Progress"] .sb-badge')
    check("sidebar badge reflects open tasks", badge.count() == 1 and badge.inner_text() == "4",
          badge.inner_text() if badge.count() else "no badge")
    page.click("#btn-reset-plan")
    page.wait_for_timeout(200)
    check("uncheck all resets progress", "0 /" in page.inner_text("#planner-lbl"))
    page.click("#btn-regen-plan")
    page.wait_for_timeout(250)
    check("rebuild plan works", page.locator("#planner-tasks .task").count() >= 5)

    nav(page, "Vocab")
    page.wait_for_timeout(500)
    first = page.inner_text("#vc-word")
    check("a word is shown", len(first) > 0)
    page.click("#vocab-card")
    page.wait_for_timeout(200)
    check("card flips to the definition", page.locator("#vocab-back:not(.hidden)").count() == 1)
    check("definition is not empty", len(page.inner_text("#vc-def")) > 0)
    page.click("#vc-next")
    page.wait_for_timeout(250)
    check("next shows a different word", page.inner_text("#vc-word") != first)
    page.click("#vc-known")
    page.wait_for_timeout(250)
    known = page.evaluate("JSON.parse(localStorage.getItem('lumo-profile')).vocabKnown.length")
    check("marking known persists", known == 1, f"{known} known")
    ctx.close()


def test_search(browser):
    print("\n6. Search")
    ctx, page = new_player(browser, "Aneesh")
    page.fill("#search-input", "triangle")
    page.press("#search-input", "Enter")
    page.wait_for_selector("#v-search.active", timeout=5000)
    hits = page.locator("#search-results .mistake").count()
    check("search returns results", hits > 0, f"{hits} hits")
    check("summary names the query", "triangle" in page.inner_text("#search-summary"))
    page.click("[data-search-id]")
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("practising a search hit starts a session", "SEARCH" in page.inner_text("#match-mode"))

    page.goto(BASE)
    page.wait_for_selector(".sb-item")
    page.fill("#search-input", "zzzznotathing")
    page.press("#search-input", "Enter")
    page.wait_for_timeout(600)
    check("empty search shows an empty state", page.locator(".empty-note").count() == 1)
    ctx.close()


def test_tools(browser):
    print("\n7. Calculator and highlighter")
    ctx, page = new_player(browser, "Aneesh")

    cases = [("2+3*4", 14), ("2^10", 1024), ("sqrt(49)", 7), ("3(4+1)", 15),
             ("log(1000)", 3), ("abs(-7)", 7), ("10/4", 2.5)]
    ok = page.evaluate(
        """cases => cases.every(([e, want]) => {
             try { return Math.abs(LumoCalc.compile(e).fn(0) - want) < 1e-9; }
             catch { return false; }
           })""", cases)
    check("calculator evaluates expressions correctly", ok)
    graphs = page.evaluate("() => { const c = LumoCalc.compile('y = 2x + 1'); return c.usesX && c.fn(3) === 7; }")
    check("calculator compiles graphable functions", graphs)

    # math question: calculator available, highlighter hidden
    page.evaluate("startPractice({section:'math', count:5}, 'Bank')")
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("calculator offered on math", page.locator("#btn-calc:not(.hidden)").count() == 1)
    page.click("#btn-calc")
    check("calculator panel opens", page.locator("#calc-panel:not(.hidden)").count() == 1)

    # Desmos is fetched on first open; allow time, then accept either the real
    # calculator or the offline fallback — both are valid working states.
    for _ in range(40):
        if page.evaluate("desmos.state") != "loading":
            break
        page.wait_for_timeout(500)
    state = page.evaluate("desmos.state")
    check("calculator resolves to a working state", state in ("ready", "failed"), state)

    if state == "ready":
        check("real Desmos mounted", page.locator("#desmos-mount.ready").count() == 1)
        frame = next((f for f in page.frames if "desmos-frame" in f.url), None)
        check("Desmos runs in its sandboxed frame", frame is not None
              and page.evaluate("typeof window.Desmos") == "undefined")
        check("fallback hidden while Desmos works",
              page.locator("#calc-fallback.hidden").count() == 1)
        frame.locator(".dcg-mq-editable-field").first.click()
        page.keyboard.type("y=2x^2-3")
        page.wait_for_timeout(800)
        typed = frame.locator(".dcg-mq-root-block").first.inner_text()
        check("Desmos accepts an expression", "2x" in typed, typed)
    else:
        page.fill("#calc-input", "2x^2 - 3")
        page.wait_for_timeout(400)
        painted = page.evaluate("""() => {
            const cv = document.getElementById('calc-graph');
            const d = cv.getContext('2d').getImageData(0,0,cv.width,cv.height).data;
            let n = 0; for (let i=0;i<d.length;i+=4) if (d[i]>90 && d[i]<130 && d[i+2]>190) n++;
            return n; }""")
        check("fallback graph is drawn", painted > 200, f"{painted} curve pixels")

    # reading question: highlighter available, calculator hidden
    page.evaluate("teardownGame(); startPractice({section:'rw', domains:['Information and Ideas'], count:5}, 'Bank')")
    page.wait_for_selector("#v-match.active", timeout=8000)
    page.wait_for_timeout(400)
    check("calculator hidden on reading", page.locator("#btn-calc.hidden").count() == 1)
    check("highlighter offered on passages", page.locator("#btn-highlight:not(.hidden)").count() == 1)
    page.click("#btn-highlight")
    page.evaluate("""() => {
        const p = document.getElementById('q-passage');
        const r = document.createRange();
        r.setStart(p.firstChild, 0); r.setEnd(p.firstChild, 30);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        document.dispatchEvent(new MouseEvent('mouseup')); }""")
    page.wait_for_timeout(250)
    check("selection becomes a highlight", page.locator("#q-passage mark").count() == 1)
    ctx.close()


def test_party(browser):
    print("\n8. Multiplayer — party codes")
    host_ctx, host = new_player(browser, "HostPlayer")
    join_ctx, guest = new_player(browser, "GuestPlayer")

    nav(host, "Play")
    host.click("#btn-host-party")
    host.wait_for_selector("#v-lobby.active", timeout=8000)
    code = host.inner_text("#lobby-code").strip()
    check("host gets a 5-letter code", len(code) == 5, code)

    nav(guest, "Play")
    guest.fill("#code-input", code)
    guest.click("#btn-join-party")
    guest.wait_for_selector("#v-lobby.active", timeout=8000)
    guest.wait_for_timeout(600)
    names = host.eval_on_selector_all("#lobby-players .player-card .n", "els => els.map(e => e.innerText)")
    check("both players appear in the lobby", len(names) == 2, str(names))

    host.click("#btn-ready")  # host starts
    host.wait_for_selector("#v-match.active", timeout=8000)
    guest.wait_for_selector("#v-match.active", timeout=8000)
    check("both players enter the match", True)
    check("same question for both",
          host.inner_text("#q-text") == guest.inner_text("#q-text"))

    answer_current(host, 0)
    answer_current(guest, 1)
    host.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("reveal reaches the host", host.locator("#reveal-card:not(.hidden)").count() == 1)
    bars = host.locator("#hth .hth-side").count()
    check("head-to-head shows both players", bars == 2, f"{bars} bars")
    join_ctx.close()
    host_ctx.close()


def test_duel(browser):
    print("\n9. Multiplayer — ranked duel matchmaking")
    a_ctx, a = new_player(browser, "DuelA")
    b_ctx, b = new_player(browser, "DuelB")

    nav(a, "Play")
    a.click("#btn-find-match")
    a.wait_for_selector("#v-queue.active", timeout=5000)
    check("first player enters the queue", a.locator("#v-queue.active").count() == 1)

    nav(b, "Play")
    b.click("#btn-find-match")
    b.wait_for_selector("#v-lobby.active", timeout=8000)
    a.wait_for_selector("#v-lobby.active", timeout=10000)
    check("both players matched into a duel lobby", True)
    check("lobby names the mode", "Duel" in a.inner_text("#lobby-title"), a.inner_text("#lobby-title"))

    a.click("#btn-ready")
    b.click("#btn-ready")
    a.wait_for_selector("#v-match.active", timeout=8000)
    b.wait_for_selector("#v-match.active", timeout=8000)
    check("ready-up starts the duel", True)
    check("duel labelled correctly", "DUEL" in a.inner_text("#match-mode"))
    check("identical question for both", a.inner_text("#q-text") == b.inner_text("#q-text"))

    answer_current(a, 0)
    answer_current(b, 1)
    a.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("duel reveal auto-advances", "in" in a.inner_text("#reveal-note").lower(),
          a.inner_text("#reveal-note"))
    b_ctx.close()
    a_ctx.close()


def test_duel_difficulty(browser):
    print("\n9b. Duels by difficulty and per-difficulty Elo")
    a_ctx, a = new_player(browser, "HardA")
    b_ctx, b = new_player(browser, "EasyB")

    def queue(page, section, difficulty):
        nav(page, "Play")
        page.click(f'#duel-modes [data-sec="{section}"]')
        page.click(f'#duel-diffs [data-diff="{difficulty}"]')
        page.click("#btn-find-match")

    queue(a, "math", "hard")
    a.wait_for_selector("#v-queue.active", timeout=5000)
    check("queue chip names the difficulty", "Hard" in a.inner_text("#queue-mode-chip"), a.inner_text("#queue-mode-chip"))
    queue(b, "math", "easy")
    b.wait_for_selector("#v-queue.active", timeout=5000)
    b.wait_for_timeout(2500)
    check("different difficulties are not paired",
          a.locator("#v-queue.active").count() == 1 and b.locator("#v-queue.active").count() == 1)

    b.click("#btn-queue-cancel")
    b.wait_for_timeout(400)
    queue(b, "math", "hard")
    b.wait_for_selector("#v-lobby.active", timeout=8000)
    a.wait_for_selector("#v-lobby.active", timeout=10000)
    check("same difficulty pairs up", True)
    check("lobby title names the difficulty", "Hard" in a.inner_text("#lobby-title"), a.inner_text("#lobby-title"))
    check("lobby shows both ratings", a.inner_text("#lobby-players").count("ELO") == 2, a.inner_text("#lobby-players"))

    a.click("#btn-ready")
    b.click("#btn-ready")
    a.wait_for_selector("#v-match.active", timeout=8000)
    check("hard duel serves hard questions", "hard" in a.inner_text("#q-kicker").lower(), a.inner_text("#q-kicker"))
    clock = a.inner_text("#match-timer-txt")
    check("a hard question gets a 3-minute clock", clock in ("3:00", "2:59", "2:58"), clock)

    elos = a.evaluate("""() => {
        const before = { ...profile.elos };
        const delta = applyElo('hard', 1400, 1);   // beat a higher-rated player
        return { before, after: { ...profile.elos }, delta };
    }""")
    check("beating a stronger player gains Elo on that ladder only",
          elos["delta"] == 24 and elos["after"]["hard"] == elos["before"]["hard"] + 24
          and elos["after"]["easy"] == elos["before"]["easy"], str(elos))
    b_ctx.close()
    a_ctx.close()


def test_practice_and_grid_in(browser):
    print("\n9c. Untimed practice, typed answers, and Elo")
    ctx, page = new_player(browser, "Gridder")
    page.on("dialog", lambda d: d.accept())
    elo_before = page.evaluate("JSON.stringify(profile.elos)")

    def practice(qid):
        page.evaluate(f"startPractice({{ ids: ['{qid}'], count: 1 }}, 'Test')")
        page.wait_for_selector("#v-match.active", timeout=8000)
        page.wait_for_timeout(400)

    fraction = next(a for a in FRACTION_Q["answers"] if "/" in a)           # e.g. 9/7
    decimal = [a for a in FRACTION_Q["answers"] if "." in a][-1]            # e.g. 1.286, a rounded form on file
    practice(FRACTION_Q["id"])
    check("practice shows no countdown", page.locator("#match-timer.hidden").count() == 1
          and page.locator("#tb-untimed:not(.hidden)").count() == 1)
    check("typed-answer box replaces the choices", page.locator("#spr:not(.hidden)").count() == 1
          and page.locator("#choice-grid.hidden").count() == 1)
    bg = lambda: page.evaluate("getComputedStyle(document.getElementById('v-match')).backgroundColor")
    before = bg()
    page.click("#btn-test-theme")
    page.wait_for_timeout(200)
    check("the test screen has its own light/dark switch", bg() != before, f"{before} -> {bg()}")
    page.click("#btn-test-theme")
    page.wait_for_timeout(200)
    page.fill("#spr-input", f"{fraction}x")
    check("letters are stripped from typed answers", page.input_value("#spr-input") == fraction, page.input_value("#spr-input"))
    page.fill("#spr-input", decimal)
    page.click("#btn-lock")
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("a rounded decimal equal to the fraction is correct", "Correct" in page.inner_text("#reveal-title"), page.inner_text("#reveal-title"))
    check("practice pays full points with no speed factor", page.evaluate("game.myScore") == 750, str(page.evaluate("game.myScore")))
    check("practice hides the score and the answered count",
          page.locator("#tb-score.hidden").count() == 1 and page.locator("#locked-note.hidden").count() == 1)

    page.wait_for_timeout(1200)
    negative = NEGATIVE_Q["answers"][0]                                      # e.g. -9
    practice(NEGATIVE_Q["id"])
    page.fill("#spr-input", negative.lstrip("-"))
    page.click("#btn-lock")
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("a wrong typed answer shows the right one", negative.replace("-", "−") in page.inner_text("#reveal-title"),
          page.inner_text("#reveal-title"))
    page.wait_for_timeout(1500)
    check("practice never changes Elo", page.evaluate("JSON.stringify(profile.elos)") == elo_before)

    # "More like this" deals a set on the same skill
    practice(SIMILAR_Q["id"])
    answer_current(page, 0)
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("practice offers More like this", page.locator("#reveal-more:not(.hidden)").count() == 1)
    page.click("#btn-similar")
    page.wait_for_timeout(1800)
    same = page.evaluate("game.currentQ && game.currentQ.skill")
    check("More like this starts a same-skill set", same == SIMILAR_Q["skill"] and "of 5" in page.inner_text("#match-progress"),
          f"{same} / {page.inner_text('#match-progress')}")
    check("More like this deals other questions, not the same one again", page.evaluate("game.currentQ.id") != SIMILAR_Q["id"],
          page.evaluate("game.currentQ.id"))
    ctx.close()


def pictured(pred):
    """First question in the bank with a `rich` version that passes pred."""
    return next(q for q in BANK if q.get("rich") and pred(q))


def broken_pictures(page):
    return page.evaluate("[...document.querySelectorAll('#v-match img')].filter((i) => i.complete && !i.naturalWidth).length")


def test_pictures(browser):
    print("\n9d. Questions with equations, graphs, tables and underlines")
    ctx, page = new_player(browser, "Pictures")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())

    def practice(qid):
        page.evaluate("(id) => startPractice({ ids: [id], count: 1 }, 'Test')", qid)
        page.wait_for_selector("#v-match.active", timeout=8000)
        wait_js(page, "[...document.querySelectorAll('#v-match img')].every((i) => i.complete)", 10000)

    # a math question whose choices are equations
    math = pictured(lambda q: q["section"] == "math" and q.get("type") != "spr"
                    and all(has_picture(c) for c in q["rich"]["choices"]))
    practice(math["id"])
    check("equations in the question are pictures", page.locator("#q-text img.eq, #q-text img.figimg").count() >= 1)
    check("every choice is drawn as a picture", page.locator("#choice-grid .mchoice .val.rich img").count() >= 4)
    check("no picture is broken", broken_pictures(page) == 0, str(broken_pictures(page)))
    check("the question sent before answering has no explanation",
          page.evaluate("game.currentQ.rich && game.currentQ.rich.explanation === undefined"))
    check("the question screen uses the SAT page's fonts",
          page.evaluate("getComputedStyle(document.getElementById('q-text')).fontFamily").startswith('"Noto Serif"')
          and page.evaluate("document.fonts.check('16px \"Noto Serif\"') && document.fonts.check('700 16px \"DM Sans\"')"))
    answer_current(page, (math["answer"] + 1) % 4)          # a wrong answer, so it lands in Saved & Mistakes
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    wait_js(page, "[...document.querySelectorAll('#reveal-ex img')].every((i) => i.complete)", 10000)
    check("the explanation shows its equations as pictures", page.locator("#reveal-ex.rich img").count() >= 1)
    check("no picture is broken after the reveal", broken_pictures(page) == 0, str(broken_pictures(page)))
    saved = page.evaluate("(id) => profile.mistakes.find((m) => m.id === id)", math["id"])
    check("a missed pictured question is saved to Mistakes with its picture data",
          bool(saved) and saved.get("hasRich") is True and bool(saved.get("richEx")), str(saved)[:120])

    nav(page, "Saved & Mistakes")
    wait_js(page, "document.querySelectorAll('#mistake-list .mistake .rich').length >= 1", 8000)
    wait_js(page, "[...document.querySelectorAll('#mistake-list img')].every((i) => i.complete)", 10000)
    check("Saved Mistakes draws the equations", page.locator("#mistake-list .mistake img").count() >= 1)
    check("no picture is broken in Saved Mistakes",
          page.evaluate("[...document.querySelectorAll('#mistake-list img')].filter((i) => i.complete && !i.naturalWidth).length") == 0)

    # a Reading question built around a graph, and one that points to underlined words
    graph = pictured(lambda q: q["section"] == "rw" and any(b["t"] == "fig" for b in q["rich"].get("passage") or []))
    practice(graph["id"])
    check("a graph is drawn beside its passage", page.locator("#q-passage img.figimg").count() == 1)
    underlined = pictured(lambda q: q["section"] == "rw" and "underlined" in q["question"].lower())
    practice(underlined["id"])
    check("underlined words are underlined", page.locator("#q-passage u").count() >= 1)
    table = pictured(lambda q: q["section"] == "rw" and any(b["t"] == "table" for b in q["rich"].get("passage") or []))
    practice(table["id"])
    check("a data table is drawn as a table", page.locator("#q-passage table.rtab tr").count() >= 2)

    # the server never gives away an explanation before the question is answered
    leaked = page.evaluate("""async () => {
        const res = await api('rich', {ids: [%s]});
        return Object.values(res.rich || {}).some((r) => 'explanation' in r);
    }""" % json.dumps(math["id"]))
    check("/api/rich never sends an explanation", leaked is False, str(leaked))
    check("no page errors with pictured questions", not errors, str(errors))
    ctx.close()


def test_responsive(browser):
    print("\n10. Mobile layout")
    ctx = browser.new_context(viewport={"width": 375, "height": 812},
                              user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)")
    page = ctx.new_page()
    page.add_init_script("if (window === top) localStorage.setItem('lumo-profile', JSON.stringify({name:'Aneesh'}))")
    page.goto(BASE)
    page.wait_for_selector(".sb-item")

    # nav should sit at the top, above the content
    box = page.locator(".sidebar").bounding_box()
    check("nav is a top bar, not a side rail", box["y"] < 60 and box["width"] > 300,
          f"y={box['y']} w={box['width']}")
    check("nav is compact", box["height"] < 130, f"height={box['height']}")
    check("group headings hidden for minimalism",
          page.locator(".sb-label:visible").count() == 0)
    check("no announcement banner", page.locator("#announce-bar").count() == 0)

    for item in ["Question Bank", "Saved & Mistakes", "Study Planner", "Vocab", "Play", "Home"]:
        nav(page, item)
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
        check(f"{item} has no horizontal scroll", not overflow)
    ctx.close()


def test_update_notice(browser):
    print("\n26. Stale tabs after a deploy")
    ctx, page = new_player(browser, "Fresh")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.evaluate("pingPresence()")
    page.wait_for_timeout(800)
    first = page.evaluate("loadedVersion")
    check("the tab records the version it loaded", len(first) == 12, first)
    page.evaluate("noticeUpdate(loadedVersion)")
    check("no notice while the version is unchanged", page.locator("#update-pop:not(.hidden)").count() == 0)
    page.evaluate("game.phase = 'question'; noticeUpdate('000000000000')")
    check("no notice in the middle of a game", page.locator("#update-pop:not(.hidden)").count() == 0)
    page.evaluate("game.phase = 'idle'; pingPresence()")
    page.wait_for_timeout(800)
    check("a new version shows a reload notice once the game is over",
          page.locator("#update-pop:not(.hidden)").count() == 1)
    page.click("#update-dismiss")
    page.evaluate("pingPresence()")
    page.wait_for_timeout(600)
    check("dismissing keeps it closed", page.locator("#update-pop:not(.hidden)").count() == 0)
    import urllib.request as _u
    for path in ("/style.css", "/app.js", "/"):
        with _u.urlopen(BASE + path) as r:
            check(f"{path} is revalidated on every load", r.headers.get("Cache-Control") == "no-cache",
                  str(r.headers.get("Cache-Control")))
    check("no page errors around the update notice", not errors, str(errors))
    ctx.close()


def test_test_date_and_reference(browser):
    print("\n27. SAT date picker and reference sheet")
    ctx, page = new_player(browser, "Dates")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.click("#btn-switch-date")
    page.wait_for_selector("#date-overlay:not(.hidden)")
    opts = page.eval_on_selector_all("#date-options input", "els => els.map(e => e.value)")
    info = page.evaluate("({ all: SAT_DATES, today: isoDay(new Date()), limit: sixMonthsOut() })")
    check("the picker offers only official SAT dates", opts and all(o in info["all"] for o in opts), str(opts))
    check("no date in the past or more than six months out",
          all(info["today"] <= o <= info["limit"] for o in opts), f"{opts} window {info['today']}..{info['limit']}")
    check("every official date in the window is offered",
          opts == [d for d in info["all"] if info["today"] <= d <= info["limit"]], str(opts))
    pick = opts[-1]
    page.check(f'#date-options input[value="{pick}"]')
    page.click("#btn-date-save")
    page.wait_for_timeout(200)
    check("saving a date updates the profile and closes the picker",
          page.evaluate("profile.testDate") == pick and page.locator("#date-overlay.hidden").count() == 1)
    page.evaluate("profile.testDate = '2020-01-01'")
    rolled = page.evaluate("currentTestDate()")
    check("a date that has passed rolls to the next official date", rolled == min(o for o in info["all"] if o >= info["today"]), rolled)
    page.evaluate("profile.testDate = '2027-01-15'")
    check("a date that isn't an official SAT date is never used", page.evaluate("currentTestDate()") != "2027-01-15")

    page.evaluate("startPractice({ section: 'math', count: 3 }, 'Ref')")
    page.wait_for_selector("#v-match.active")
    page.click("#btn-ref")
    page.wait_for_selector("#ref-panel:not(.hidden)")
    names = page.eval_on_selector_all("#ref-panel .ref-name", "els => els.map(e => e.innerText)")
    formulas = page.inner_text("#ref-panel")
    check("the reference sheet has all 11 figures", len(names) == 11 and page.locator("#ref-panel figure svg").count() == 11, str(names))
    check("every figure has its formula",
          all(f in formulas for f in ("πr²", "2πr", "½bh", "c² = a² + b²", "x√3", "s√2", "πr²h", "⁴⁄₃πr³", "⅓πr²h")))
    check("the three notes are there",
          all(n in formulas for n in ("360 degrees", "2π radians", "180 degrees")))
    check("no page errors in the date picker or reference sheet", not errors, str(errors))
    ctx.close()


def test_theme(browser):
    print("\n17. Light and dark")
    ctx, page = new_player(browser, "Aneesh")

    def bg():
        return page.evaluate("getComputedStyle(document.body).backgroundColor")

    light_bg = bg()
    check("starts light when the OS is light", page.evaluate("!!document.documentElement.dataset.theme") is False
          or page.evaluate("document.documentElement.dataset.theme") == "light", light_bg)
    page.click("#btn-theme")
    page.wait_for_timeout(200)
    dark_bg = bg()
    check("the toggle switches to dark",
          page.evaluate("document.documentElement.dataset.theme") == "dark" and dark_bg != light_bg,
          f"{light_bg} -> {dark_bg}")
    check("the choice is remembered",
          page.evaluate("localStorage.getItem('lumo-theme')") == "dark")
    # Anything readable must stay readable: the rail tooltip and the match timer
    # both paint white text on --ink, which inverts in dark mode.
    tip = page.evaluate("""() => {
        const t = document.querySelector('.sb-tip');
        const cs = getComputedStyle(t);
        return [cs.color, cs.backgroundColor]; }""")
    check("rail tooltip is not white on white", tip[0] != tip[1], str(tip))
    page.reload()
    page.wait_for_selector(".sb-item")
    check("dark survives a reload",
          page.evaluate("document.documentElement.dataset.theme") == "dark")
    page.click("#btn-theme")
    page.wait_for_timeout(200)
    check("the toggle switches back to light",
          page.evaluate("document.documentElement.dataset.theme") == "light" and bg() == light_bg)
    ctx.close()


def test_masterclass(browser):
    print("\n11. Masterclass lessons")
    ctx, page = new_player(browser, "Aneesh")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    nav(page, "Reading & Writing")
    page.wait_for_selector(".mc-card", timeout=8000)
    rw_cards = page.locator(".mc-card").count()
    check("Reading & Writing lists its lessons", rw_cards == 11, f"{rw_cards} cards")
    check("grouped by domain", page.locator(".mc-group").count() == 4,
          f"{page.locator('.mc-group').count()} groups")
    check("progress starts at zero", "0%" in page.inner_text("#mc-ring-num"))

    nav(page, "Math & Desmos")
    page.wait_for_selector(".mc-card", timeout=8000)
    math_cards = page.locator(".mc-card").count()
    check("Math & Desmos lists its lessons", math_cards == 16, f"{math_cards} cards")
    domains = page.eval_on_selector_all(".mc-domain", "els => els.map(e => e.innerText)")
    check("Desmos gets its own group, sorted last",
          domains and domains[-1] == "Desmos", str(domains))

    # open a lesson and work its example
    page.click(".mc-card")
    page.wait_for_selector("#v-lesson.active", timeout=8000)
    check("lesson reader opens", len(page.inner_text("#lesson-title")) > 0)
    check("lesson has a method block", page.locator(".lb-steps, .lb-desmos").count() >= 1)
    check("lesson has a worked example", page.locator(".lb-example").count() == 1)
    check("walkthrough hidden before answering", page.locator("#lb-walk.hidden").count() == 1)

    answer = page.evaluate(
        "currentLesson.blocks.find(b => b.type === 'example').answer")
    page.click(f'.lb-choice[data-ex-choice="{answer}"]')
    page.wait_for_timeout(300)
    check("answering reveals the walkthrough", page.locator("#lb-walk:not(.hidden)").count() == 1)
    check("correct choice is marked right", page.locator(".lb-choice.correct").count() == 1)
    check("choices lock after answering",
          page.eval_on_selector_all(".lb-choice", "els => els.every(e => e.disabled)"))

    page.click("#lesson-complete")
    page.wait_for_timeout(250)
    done = page.evaluate("JSON.parse(localStorage.getItem('lumo-profile')).lessonsDone.length")
    check("marking complete persists", done == 1, f"{done} done")

    page.click("#lesson-back")
    page.wait_for_selector("#v-masterclass.active", timeout=5000)
    check("back returns to the right masterclass",
          "Math" in page.inner_text("#mc-title"), page.inner_text("#mc-title"))
    check("progress ring updates", page.inner_text("#mc-ring-num") != "0%",
          page.inner_text("#mc-ring-num"))
    check("completed card is ticked", page.locator(".mc-card.done").count() == 1)

    # drilling a lesson launches a real session from the bank
    page.click(".mc-card.done")
    page.wait_for_selector("#v-lesson.active", timeout=5000)
    page.click("#lesson-drill")
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("drill this skill starts a session", page.locator("#v-match.active").count() == 1)
    check("no page errors in the masterclass", not errors, str(errors))
    ctx.close()


def test_coach(browser):
    print("\n12. Ask Lumo")
    ctx, page = new_player(browser, "Aneesh")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    nav(page, "Ask Lumo")
    page.wait_for_timeout(500)
    check("greeting card renders", page.locator(".coach-card").count() >= 1)
    check("suggested chips offered", page.locator(".coach-chip").count() >= 3)

    def ask(q):
        page.fill("#coach-input", q)
        page.click("#coach-send")
        page.wait_for_timeout(700)
        return page.locator(".coach-card").last.inner_text()

    a = ask("How do transitions work?")
    check("finds the transitions lesson", "Transitions" in a, a[:80])
    check("offers to open the lesson and drill it",
          "Read the full lesson" in a and "Drill" in a, a[:120])

    a = ask("what does ambivalent mean")
    check("answers a vocab word from the deck", "mixed or conflicting" in a.lower(), a[:80])

    a = ask("explain quadratic vertex")
    check("prefers the concept lesson over the Desmos one",
          "Quadratics" in a and "Desmos move" not in a, a[:80])

    a = ask("how do i use desmos")
    check("still routes calculator questions to Desmos", "Desmos" in a, a[:80])

    a = ask("qwertyzxcvbnm")
    check("says so when it has nothing", "don't have anything solid" in a, a[:80])

    a = ask("what should I study next")
    check("study advice is grounded in real data",
          "Not enough data" in a or "worst first" in a, a[:80])

    # an action button actually does something
    page.locator(".coach-card").last.locator("[data-act]").first.click()
    page.wait_for_timeout(900)
    check("answer actions are wired",
          page.locator("#v-match.active, #v-analytics.active, #v-mistakes.active").count() == 1)
    check("no page errors in the coach", not errors, str(errors))
    ctx.close()


def test_tutor(browser):
    print("\n13. Apply As A Tutor")
    ctx, page = new_player(browser, "Aneesh")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    nav(page, "Apply As A Tutor")
    page.wait_for_timeout(500)
    check("eligibility checklist renders", page.locator(".elig").count() == 3)
    check("form is shown before applying",
          page.locator("#tutor-form-wrap:not(.hidden)").count() == 1)
    check("nickname pre-fills the name", page.input_value("#tf-name") == "Aneesh")

    def submit():
        page.evaluate("document.getElementById('tutor-form')"
                      ".dispatchEvent(new Event('submit', {cancelable:true, bubbles:true}))")
        page.wait_for_timeout(350)
        return page.inner_text("#tf-error")

    page.fill("#tf-email", "nope")
    check("rejects a malformed email", "valid email" in submit())
    page.fill("#tf-email", "aneesh@example.com")
    check("requires a subject", "at least one subject" in submit())
    page.check('#tf-subjects input[value="Math"]')
    page.fill("#tf-about", "too short")
    check("requires a real answer", "more character" in submit())

    page.fill("#tf-about", "I have worked through most of the bank and I like breaking a hard "
                           "question down into the smallest step that still makes sense.")
    check("accepts a complete application", submit() == "")
    page.wait_for_timeout(600)
    check("status card replaces the form",
          page.locator("#tutor-status-card:not(.hidden)").count() == 1)
    check("status names the review state", "review" in page.inner_text("#ts-title").lower())
    check("submitted details are shown back", page.locator(".ts-cell").count() >= 5)

    # the application survives a reload, because it lives on the server
    page.reload()
    page.wait_for_selector(".sb-item")
    nav(page, "Apply As A Tutor")
    page.wait_for_timeout(600)
    check("application persists across a reload",
          page.locator("#tutor-status-card:not(.hidden)").count() == 1)

    page.on("dialog", lambda d: d.accept())
    page.click("#btn-tutor-withdraw")
    page.wait_for_timeout(700)
    check("withdrawing brings the form back",
          page.locator("#tutor-form-wrap:not(.hidden)").count() == 1)
    check("no page errors in the tutor flow", not errors, str(errors))
    ctx.close()


def test_classes(browser):
    print("\n14. My Classes")
    t_ctx, teacher = new_player(browser, "MsRivera")
    s_ctx, student = new_player(browser, "Sam")
    errors = []
    teacher.on("pageerror", lambda e: errors.append(str(e)))
    student.on("pageerror", lambda e: errors.append(str(e)))

    nav(teacher, "My Classes")
    teacher.wait_for_timeout(400)
    check("empty state before any class", teacher.locator(".empty-note").count() == 1)
    teacher.fill("#class-new-name", "Period 3 SAT Prep")
    teacher.click("#btn-class-create")
    teacher.wait_for_selector("#class-detail:not(.hidden)", timeout=8000)
    code = teacher.inner_text("#cd-code").strip()
    check("teacher gets a 5-letter class code", len(code) == 5, code)
    check("teacher tools are shown",
          teacher.locator("#cd-teacher-tools:not(.hidden)").count() == 1)
    check("domain dropdown is populated",
          teacher.eval_on_selector("#cd-assign-domain", "el => el.options.length") == 9)

    # student joins
    nav(student, "My Classes")
    student.wait_for_timeout(400)
    student.fill("#class-join-code", code)
    student.click("#btn-class-join")
    student.wait_for_selector("#class-detail:not(.hidden)", timeout=8000)
    check("student joins with the code", "Period 3" in student.inner_text("#cd-name"))
    check("student does not see teacher tools",
          student.locator("#cd-teacher-tools.hidden").count() == 1)

    # teacher sees the roster fill in
    teacher.click("#class-back")
    teacher.wait_for_timeout(300)
    teacher.click("[data-class]")
    teacher.wait_for_selector("#class-detail:not(.hidden)", timeout=8000)
    names = teacher.eval_on_selector_all("#cd-roster .roster-row:not(.head) .rn",
                                         "els => els.map(e => e.innerText)")
    check("roster shows the student", any("Sam" in n for n in names), str(names))

    # teacher sets an assignment
    teacher.fill("#cd-assign-name", "Algebra warm-up")
    teacher.select_option("#cd-assign-domain", "Algebra")
    teacher.select_option("#cd-assign-count", "5")
    teacher.click("#cd-assign-save")
    teacher.wait_for_timeout(700)
    check("assignment is set", "Algebra warm-up" in teacher.inner_text("#cd-assign-title"))

    # student sees it and plays it
    student.click("#class-back")
    student.wait_for_timeout(300)
    student.click("[data-class]")
    student.wait_for_selector("#class-detail:not(.hidden)", timeout=8000)
    check("student sees the assignment",
          "Algebra warm-up" in student.inner_text("#cd-assign-title"))
    student.click("#cd-assign-start")
    student.wait_for_selector("#v-match.active", timeout=8000)
    check("assignment launches the right set",
          "of 5" in student.inner_text("#match-progress"), student.inner_text("#match-progress"))
    play_session(student, max_q=8, choice=0)
    student.wait_for_timeout(900)

    # teacher refreshes and sees the work reported
    teacher.click("#class-back")
    teacher.wait_for_timeout(300)
    teacher.click("[data-class]")
    teacher.wait_for_selector("#class-detail:not(.hidden)", timeout=8000)
    row = teacher.inner_text("#cd-roster .roster-row:not(.head)")
    check("student progress reaches the teacher", "Done" in row, row.replace("\n", " "))
    attempted = teacher.eval_on_selector_all(
        "#cd-roster .roster-row:not(.head) .rv", "els => els[0].innerText")
    check("answered count is reported", attempted not in ("", "0"), f"attempted={attempted}")

    check("no page errors in classes", not errors, str(errors))
    s_ctx.close()
    t_ctx.close()


def test_friends(browser):
    print("\n15. Friends and invites")
    a_ctx, a = new_player(browser, "FriendA")
    b_ctx, b = new_player(browser, "FriendB")
    errors = []
    a.on("pageerror", lambda e: errors.append(str(e)))
    b.on("pageerror", lambda e: errors.append(str(e)))

    nav(a, "Play")
    nav(b, "Play")
    a.wait_for_timeout(1200)
    b.wait_for_timeout(1200)
    a_code = a.inner_text("#my-friend-code").strip()
    b_code = b.inner_text("#my-friend-code").strip()
    check("each player gets a 6-character friend code",
          len(a_code) == 6 and len(b_code) == 6 and a_code != b_code, f"{a_code} / {b_code}")
    check("friends list starts empty", a.locator("#friends-list .empty-note").count() == 1)

    b.fill("#friend-code-input", a_code)
    b.click("#btn-add-friend")
    b.wait_for_timeout(1200)
    check("adding by code works", b.locator("#friends-list .friend").count() == 1)
    check("friend shows as online", "Online" in b.inner_text("#friends-list .friend .s")
          or "Play" in b.inner_text("#friends-list .friend .s"),
          b.inner_text("#friends-list .friend .s"))
    check("status never says 'Never seen online'",
          "Never seen" not in b.inner_text("#friends-list"), b.inner_text("#friends-list"))

    # A gets a friend request to accept
    a.evaluate("pingPresence()")
    a.wait_for_timeout(900)
    check("friend request reaches the other player",
          a.locator("#friend-requests [data-accept]").count() == 1, a.inner_text("#friend-requests"))
    check("request names who sent it", "FriendB" in a.inner_text("#friend-requests"),
          a.inner_text("#friend-requests"))
    check("Play shows a badge for the request",
          a.locator('.sb-item[data-navgroup="Play"] .sb-badge').count() == 1)
    b.evaluate("pingPresence()")
    b.wait_for_timeout(700)
    check("sender sees 'Request sent'", "Request sent" in b.inner_text("#friends-list .friend .s"),
          b.inner_text("#friends-list .friend .s"))
    a.click("#friend-requests [data-accept]")
    a.wait_for_timeout(900)
    check("accepting adds them to your friends", a.locator("#friends-list .friend").count() == 1
          and "FriendB" in a.inner_text("#friends-list"), a.inner_text("#friends-list"))
    check("accepting clears the request and badge",
          a.locator("#friend-requests .friend").count() == 0
          and a.locator('.sb-item[data-navgroup="Play"] .sb-badge').count() == 0)
    a.evaluate("pingPresence()")
    a.wait_for_timeout(700)
    check("an accepted request doesn't come back", a.locator("#friend-requests .friend").count() == 0)
    b.evaluate("pingPresence()")
    b.wait_for_timeout(700)
    check("'Request sent' clears once accepted", "Request sent" not in b.inner_text("#friends-list"),
          b.inner_text("#friends-list"))

    # B challenges A; A picks the invite up on its next presence poll
    b.click("[data-challenge]")
    b.wait_for_selector("#v-lobby.active", timeout=8000)
    check("challenger lands in a lobby", b.locator("#v-lobby.active").count() == 1)
    a.evaluate("pingPresence()")
    a.wait_for_timeout(900)
    check("invite reaches the friend", a.locator("#invite-pop:not(.hidden)").count() == 1)
    check("invite names the challenger", "FriendB" in a.inner_text("#invite-title"),
          a.inner_text("#invite-title"))
    a.click("#invite-accept")
    a.wait_for_selector("#v-lobby.active", timeout=8000)
    b.wait_for_timeout(700)
    players = b.eval_on_selector_all("#lobby-players .player-card .n", "els => els.map(e => e.innerText)")
    check("both players are in the same lobby", len(players) == 2, str(players))

    # removing a friend
    b.evaluate("teardownGame()")
    nav(b, "Play")
    b.wait_for_timeout(600)
    b.click("[data-unfriend]")
    b.wait_for_timeout(400)
    check("removing a friend empties the list",
          b.locator("#friends-list .empty-note").count() == 1)

    # declining: C adds A, A declines
    c_ctx, c = new_player(browser, "FriendC")
    c.on("pageerror", lambda e: errors.append(str(e)))
    nav(c, "Play")
    c.wait_for_timeout(1200)
    c.fill("#friend-code-input", a_code)
    c.click("#btn-add-friend")
    c.wait_for_timeout(900)
    a.evaluate("teardownGame()")
    nav(a, "Play")
    a.evaluate("pingPresence()")
    a.wait_for_timeout(900)
    check("second request arrives", "FriendC" in a.inner_text("#friend-requests"),
          a.inner_text("#friend-requests"))
    a.click("#friend-requests [data-decline]")
    a.wait_for_timeout(600)
    a.evaluate("pingPresence()")
    a.wait_for_timeout(700)
    check("declining removes the request for good", a.locator("#friend-requests .friend").count() == 0)
    check("declining doesn't add them", "FriendC" not in a.inner_text("#friends-list"))
    c_ctx.close()
    check("no page errors in friends", not errors, str(errors))
    b_ctx.close()
    a_ctx.close()


def test_2v2(browser):
    print("\n16. 2v2 team duel")
    ctxs, pages = [], []
    for i in range(4):
        c, p = new_player(browser, f"Team{i + 1}")
        ctxs.append(c)
        pages.append(p)
    errors = []
    for p in pages:
        p.on("pageerror", lambda e: errors.append(str(e)))

    for p in pages:
        nav(p, "Play")
    pages[0].click("#btn-find-2v2")
    pages[0].wait_for_selector("#v-queue.active", timeout=8000)
    check("2v2 queue is labelled", "2v2" in pages[0].inner_text("#queue-kind"),
          pages[0].inner_text("#queue-kind"))
    pages[0].wait_for_timeout(1800)
    check("queue reports how many are still needed",
          "of 4" in pages[0].inner_text("#queue-waiting"),
          pages[0].inner_text("#queue-waiting"))

    for p in pages[1:]:
        p.click("#btn-find-2v2")
        p.wait_for_timeout(400)
    for p in pages:
        p.wait_for_selector("#v-lobby.active", timeout=15000)
    check("four players form a 2v2 lobby", True)
    check("lobby names the mode", "2v2" in pages[0].inner_text("#lobby-title"),
          pages[0].inner_text("#lobby-title"))
    check("two teams are shown", pages[0].locator(".team-block").count() == 2)
    roles = pages[0].eval_on_selector_all(".team-block .player-card .s",
                                          "els => els.map(e => e.innerText)")
    check("each team gets a Reading and a Math specialist",
          sorted(roles) == ["Math specialist", "Math specialist",
                            "Reading specialist", "Reading specialist"], str(roles))

    for p in pages:
        p.click("#btn-ready")
    for p in pages:
        p.wait_for_selector("#v-match.active", timeout=12000)
    check("all four ready-ups start the match", True)
    texts = [p.inner_text("#q-text") for p in pages]
    check("same question for all four", len(set(texts)) == 1)

    for i, p in enumerate(pages):
        answer_current(p, i % 4)
    pages[0].wait_for_selector("#reveal-card:not(.hidden)", timeout=10000)
    check("reveal reaches the team match",
          pages[0].locator("#reveal-card:not(.hidden)").count() == 1)
    check("2v2 auto-advances like a duel",
          "in" in pages[0].inner_text("#reveal-note").lower(),
          pages[0].inner_text("#reveal-note"))
    check("no page errors in 2v2", not errors, str(errors))
    for c in ctxs:
        c.close()


def test_bot_duel(browser):
    print("\n17. Bots fill an empty ranked queue (signed in, so the result is saved)")
    ctx, page = new_player(browser, "BotBait")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    import random as _r
    page.click("#btn-user")
    page.fill("#acct-username", f"ranked{_r.randint(10000, 99999)}")
    page.fill("#acct-password", "ranked-player-77")
    page.click("#btn-save-name")
    page.wait_for_selector("#btn-user.signed-in", timeout=8000)
    before = page.evaluate("profile.elos.easy")
    nav(page, "Play")
    page.click('#duel-modes [data-sec="rw"]')
    page.click('#duel-diffs [data-diff="easy"]')
    page.click("#btn-find-match")
    page.wait_for_selector("#v-queue.active", timeout=5000)
    page.wait_for_timeout(4000)
    check("no bot shows up right away", page.locator("#v-queue.active").count() == 1)
    page.wait_for_selector("#v-lobby.active", timeout=40000)
    check("a bot takes the seat when nobody else queues", True)
    check("the bot is labeled as a bot", page.locator("#lobby-players .bot-tag").count() == 1,
          page.inner_text("#lobby-players"))
    check("the lobby says why there's a bot", "bot" in page.inner_text("#lobby-sub").lower(),
          page.inner_text("#lobby-sub"))
    card = page.inner_text("#lobby-players")
    check("the bot is rated near the player", "ELO" in card, card)
    page.click("#btn-ready")
    page.wait_for_selector("#v-match.active", timeout=10000)
    check("the bot readies up on its own", True)
    answer_current(page, 0)
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=15000)
    check("the bot answers so the question reveals", True)
    # Duels auto-advance, so wait for each fresh question rather than clicking
    # through the reveal.
    for _ in range(12):
        page.wait_for_selector("#v-results.active, #choice-grid .mchoice:not([disabled]), #spr:not(.hidden)",
                               timeout=20000)
        if page.locator("#v-results.active").count():
            break
        answer_current(page, 1)
        page.wait_for_selector("#reveal-card:not(.hidden)", timeout=15000)
        page.wait_for_selector("#v-results.active, #reveal-card.hidden", state="attached", timeout=15000)
    finished = page.locator("#v-results.active").count() == 1
    check("a full match against a bot finishes", finished)
    check("results label the bot", page.locator("#result-rows .bot-tag").count() == 1)
    rv = page.locator("#result-review .rv-item").count()
    page.click('#result-rv-filter [data-f="all"]')
    check("a duel's review covers all 10 questions", page.locator("#result-review .rv-item").count() == 10,
          f"{rv} shown first, {page.locator('#result-review .rv-item').count()} in All")
    check("the duel is in the game log", page.evaluate("profile.matchLog[0].kind").startswith("Ranked duel"),
          page.evaluate("profile.matchLog[0].kind"))
    after = page.evaluate("profile.elos.easy")
    check("a bot match is ranked", after != before, f"{before} -> {after}")
    page.wait_for_timeout(1500)  # the server writes the result in the background
    saved = page.evaluate("accountCall('me', {token: accountToken()}).then((r) => r.profile.elos.easy)")
    check("the server saved the ranked result to the account", saved == after, f"server {saved}, page {after}")
    check("no page errors in a bot match", not errors, str(errors))
    ctx.close()


def test_accounts(browser):
    print("\n18. Accounts and saved progress")
    import random as _r
    user = f"tester{_r.randint(10000, 99999)}"
    pw = "correct-horse-9"

    # A guest with some progress makes an account; the progress comes along.
    a_ctx, a = new_player(browser, "Guesty")
    errors = []
    a.on("pageerror", lambda e: errors.append(str(e)))
    a.evaluate("profile.attempted = 7; profile.correct = 5; profile.elos.hard = 1333; saveProfile()")
    a.click("#btn-user")
    a.wait_for_selector("#name-overlay:not(.hidden)")
    check("guests can close the account window", a.locator("#btn-acct-close:not(.hidden)").count() == 1)
    a.fill("#acct-username", user)
    a.fill("#acct-password", "short")
    a.click("#btn-save-name")
    check("short passwords are refused", "8 characters" in a.inner_text("#acct-error"), a.inner_text("#acct-error"))
    a.fill("#acct-password", "password123")
    a.click("#btn-save-name")
    wait_js(a, "document.querySelector('#acct-error').textContent.includes('easy to guess')", 8000)
    check("common passwords are refused", True)
    a.fill("#acct-password", pw)
    a.click("#btn-save-name")
    a.wait_for_selector("#name-overlay.hidden", state="attached", timeout=8000)
    check("signing up closes the window", True)
    check("signed-in dot shows on the rail", a.locator("#btn-user.signed-in").count() == 1)
    check("the rail says who is signed in", user in a.get_attribute("#btn-user", "aria-label"),
          a.get_attribute("#btn-user", "aria-label"))

    check("guest ratings don't carry into an account", a.evaluate("profile.elos.hard") == 1200,
          str(a.evaluate("profile.elos")))
    # A change after signup reaches the server, but a hand-edited rating doesn't.
    a.evaluate("profile.attempted = 9; profile.elos.hard = 3000; profile.wins = 99; saveProfile()")
    wait_js(a, "!JSON.parse(localStorage.getItem('lumo-account')).dirty", 8000)
    check("progress saves to the account", True)

    # The same account on a fresh device gets that progress.
    b_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    b = b_ctx.new_page()
    b.goto(BASE)
    b.wait_for_selector("#name-overlay:not(.hidden)")
    b.click('[data-acct-tab="login"]')
    check("sign in hides the nickname field", b.locator("#acct-nick-row.hidden").count() == 1)
    b.fill("#acct-username", user.upper())
    b.fill("#acct-password", "wrong-password")
    b.click("#btn-save-name")
    b.wait_for_selector("#acct-error:not(.hidden)", timeout=8000)
    check("a wrong password is refused", "Wrong" in b.inner_text("#acct-error"), b.inner_text("#acct-error"))
    b.fill("#acct-password", pw)
    b.click("#btn-save-name")
    b.wait_for_selector("#name-overlay.hidden", state="attached", timeout=8000)
    got = b.evaluate("[profile.name, profile.attempted, profile.elos.hard]")
    check("progress follows the account to another device", got[:2] == ["Guesty", 9], str(got))
    check("the server ignores ratings edited in the browser", got[2] == 1200
          and b.evaluate("profile.wins") == 0, str(got))
    check("usernames aren't case sensitive", True)

    # Device B saves; device A is now stale, and its next save must not win.
    b.evaluate("profile.attempted = 20; saveProfile()")
    wait_js(b, "!JSON.parse(localStorage.getItem('lumo-account')).dirty", 8000)
    a.evaluate("profile.attempted = 10; saveProfile()")
    wait_js(a, "profile.attempted === 20", 8000)
    check("a stale device takes the newer progress instead of overwriting it", True)

    # Reload keeps the session.
    b.reload()
    b.wait_for_selector(".sb-item")
    b.wait_for_timeout(800)
    check("sessions survive a reload", b.locator("#btn-user.signed-in").count() == 1
          and b.evaluate("profile.attempted") == 20)

    # Signing out leaves nothing behind.
    b.click("#btn-user")
    b.wait_for_selector("#acct-signed:not(.hidden)")
    check("the account window shows the sync state", "saved" in b.inner_text("#acct-sync").lower(),
          b.inner_text("#acct-sync"))
    with b.expect_navigation():
        b.click("#btn-signout")
    b.wait_for_selector("#name-overlay:not(.hidden)", timeout=8000)
    check("signing out clears this device", b.evaluate("profile.attempted") == 0
          and b.locator("#btn-user.signed-in").count() == 0)
    check("no page errors with accounts", not errors, str(errors))
    b_ctx.close()
    a_ctx.close()


def test_security(browser):
    print("\n19. Security headers and input handling")
    import json as _j
    import urllib.request as _u
    import urllib.error as _e

    def post(path, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else _j.dumps(body).encode()
        req = _u.Request(BASE + path, data=data, headers={"Content-Type": ctype}, method="POST")
        try:
            with _u.urlopen(req) as r:
                return r.status, dict(r.headers), _j.loads(r.read() or b"null")
        except _e.HTTPError as err:
            return err.code, dict(err.headers), None

    def get(path):
        try:
            with _u.urlopen(BASE + path) as r:
                return r.status, dict(r.headers), r.read()
        except _e.HTTPError as err:
            return err.code, dict(err.headers), b""

    status, h, _ = get("/")
    csp = h.get("Content-Security-Policy", "")
    check("the page sends a Content Security Policy", "script-src 'self'" in csp and "'unsafe-eval'" not in csp, csp)
    check("inline scripts are not allowed", "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0])
    check("the page can't be framed", h.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in csp)
    check("MIME sniffing is off", h.get("X-Content-Type-Options") == "nosniff")
    check("no server version is advertised", "Python" not in h.get("Server", ""), h.get("Server"))
    html = get("/")[2].decode()
    srcs = re.findall(r'<script[^>]*src="([^"]+)"', html)
    check("the app page loads no third-party scripts", srcs and all("//" not in u for u in srcs), str(srcs))
    check("the CSP no longer allows the old CDN", "jsdelivr" not in csp, csp)

    # Legal pages, icons, and house style on the static pages
    for path in ("/privacy", "/terms", "/privacy.html", "/terms.html"):
        status, headers, body = get(path)
        page = body.decode()
        check(f"{path} is served with the CSP", status == 200 and "script-src 'self'" in headers.get("Content-Security-Policy", ""),
              str(status))
        check(f"{path} has no em dashes", "\u2014" not in page and "&mdash;" not in page)
    check("privacy policy names what is stored and where",
          all(w in get("/privacy")[2].decode() for w in ("Supabase", "Render", "Vercel", "Desmos", "under 13")))
    check("terms carry the College Board trademark notice", "College Board" in get("/terms")[2].decode())
    check("Home links both legal pages", 'href="privacy.html"' in html and 'href="terms.html"' in html)
    for path, ctype in (("/favicon.ico", "image/"), ("/favicon.svg", "image/svg+xml"), ("/apple-touch-icon.png", "image/png")):
        status, headers, _ = get(path)
        check(f"{path} is served", status == 200 and headers.get("Content-Type", "").startswith(ctype),
              f"{status} {headers.get('Content-Type')}")
    check("no data-URI favicon left", 'rel="icon" href="data:' not in html)
    check("the page has no inline scripts", "<script>" not in html)

    check("path traversal is refused", get("/../server.py")[0] == 404 and get("/%2e%2e/server.py")[0] == 404)
    check("source files outside public/ aren't served", get("/accounts.py")[0] == 404)
    check("non-JSON posts are refused", post("/api/config", b"{}", "text/plain")[0] == 415)
    try:
        big = post("/api/config", b"{" + b" " * 700000 + b"}")[0]
    except (_e.URLError, ConnectionError, OSError):
        big = 413  # refused and hung up before the upload finished
    check("oversized bodies are refused", big == 413, str(big))
    check("malformed JSON is refused", post("/api/config", b"{nope")[0] == 400)
    check("API responses aren't cached", post("/api/config", {})[1].get("Cache-Control") == "no-store")

    st, _, res = post("/api/class_list", {"playerKey": "short"})
    check("weak player keys are rejected", res == {"classes": []}, str(res))
    st, _, res = post("/api/create", {"name": "<img src=x onerror=alert(1)>", "settings": {"count": 3}})
    check("markup is stripped from names", res and "<" not in res.get("yourName", "<"), str(res and res.get("yourName")))
    st, _, res = post("/api/tutor_apply", {"playerKey": "k" * 32, "attempted": "lots"})
    check("junk numbers don't crash the server", st == 200)
    st, _, res = post("/api/me", {"token": "not-a-real-token"})
    check("a made-up session token is signed out", res and res.get("signedOut") is True, str(res))

    ctx = browser.new_context()
    page = ctx.new_page()
    violations = []
    page.on("console", lambda m: "Content Security Policy" in m.text and violations.append(m.text))
    page.on("pageerror", lambda e: violations.append(str(e)[:200]))
    page.add_init_script("if (window === top) localStorage.setItem('lumo-profile', JSON.stringify({name:'Sec'}))")
    page.goto(BASE)
    page.wait_for_selector(".sb-item")
    page.evaluate("startPractice({section:'math', count:3}, 'Drill')")
    page.wait_for_selector("#v-match.active", timeout=8000)
    page.click("#btn-calc")
    wait_js(page, "desmos.state !== 'loading'", 15000)
    check("Desmos loads inside its sandboxed frame", page.evaluate("desmos.state") == "ready",
          page.evaluate("desmos.state"))
    frame = next((f for f in page.frames if "desmos-frame" in f.url), None)
    blocked = frame and frame.evaluate(
        "(() => { try { parent.localStorage.length; return false; } catch (e) { return true; } })()")
    check("the Desmos frame can't reach the app's storage", blocked is True)
    check("Desmos and the app run under the CSP", not violations, str(violations[:2]))
    ctx.close()


def test_invite_join(browser):
    print("\n21. Joining by invite: grading, score, and labels")
    a_ctx, a = new_player(browser, "Hosty")
    b_ctx, b = new_player(browser, "Guesto")
    code = a.evaluate("""async (qid) => {
        const res = await api('create', {name: profile.name, settings: {ids: [qid], count: 1}});
        ME.code = res.code; ME.playerId = res.playerId; game.myName = res.yourName;
        game.mode = 'party'; game.isHost = true; game.phase = 'lobby';
        await connectEvents(); renderLobby(res.state); switchView('v-lobby'); return res.code; }""", INVITE_Q["id"])
    # Leftovers from an earlier solo game are exactly what broke this before.
    b.evaluate("(c) => { game.myName = ''; game.mode = 'solo'; pendingInvite = {partyCode: c, fromName: 'Hosty'};"
               " $('invite-accept').click(); }", code)
    b.wait_for_selector("#v-lobby.active", timeout=8000)
    a.wait_for_timeout(800)
    a.evaluate("api('start')")
    b.wait_for_selector("#spr:not(.hidden)", timeout=8000)
    check("an invited player's game isn't labelled solo", "SOLO" not in b.inner_text("#match-mode").upper(),
          b.inner_text("#match-mode"))
    b.fill("#spr-input", INVITE_Q["answers"][0])
    b.click("#btn-lock")
    answer_current(a, "5")
    b.wait_for_selector("#reveal-card:not(.hidden)", timeout=10000)
    check("the right typed answer is marked correct", b.locator("#spr-input.correct").count() == 1
          and "Not quite" not in b.inner_text("#reveal-card"), b.inner_text("#reveal-card")[:80])
    check("the joiner knows their own name", b.evaluate("game.myName") == "Guesto", b.evaluate("game.myName"))
    hth = b.inner_text("#hth")
    lines = [x.strip() for x in hth.split("\n") if x.strip()]
    check("the score header shows the joiner's own points",
          len(lines) >= 2 and lines[0] == "Guesto" and lines[1] != "0 pts", " | ".join(lines))
    a_ctx.close()
    b_ctx.close()


def test_mark_reviewed(browser):
    print("\n22. Mark mistakes reviewed and put them back in rotation")
    ctx, page = new_player(browser, "Reviewer")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.evaluate("startPractice({section:'rw', count:3}, 'Drill')")
    page.wait_for_selector("#v-match.active", timeout=8000)
    for _ in range(3):
        answer_current(page, 3)
        page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
        if page.locator("#btn-next").is_visible():
            page.click("#btn-next")
            page.wait_for_timeout(400)
    page.evaluate("profile.mistakes.length || (profile.mistakes = profile.seen.map((id) => ({id, question: 'Q', choices: ['a','b','c','d'], domain: 'Craft and Structure', skill: 'Words in context', difficulty: 'easy', mine: 0, correctIndex: 1, explanation: 'E', when: Date.now()})))")
    nav(page, "Saved & Mistakes")
    before = page.locator("#mistake-list .mistake").count()
    check("missed questions are listed", before >= 1, str(before))
    first = page.get_attribute("#mistake-list [data-reviewed-id]", "data-reviewed-id")
    check("each mistake offers Mark reviewed", page.locator("#mistake-list [data-reviewed-id]").count() == before)
    page.click("#mistake-list [data-reviewed-id]")
    page.wait_for_timeout(300)
    check("marking reviewed takes it off the list", page.locator("#mistake-list .mistake").count() == before - 1)
    check("a reviewed question goes back into rotation",
          page.evaluate("(id) => !profile.seen.includes(id) && !profile.mistakes.some((m) => m.id === id)", first))
    if before > 1:
        page.once("dialog", lambda d: d.accept())
        page.click("#btn-clear-mistakes")
        page.wait_for_timeout(300)
        check("Mark all reviewed empties the list and the seen history for them",
              page.evaluate("profile.mistakes.length") == 0 and page.locator("#mistake-list .mistake").count() == 0)
    check("no page errors when marking reviewed", not errors, str(errors))
    ctx.close()


def test_shortcuts_and_report(browser):
    print("\n23. Keyboard shortcuts and reporting a question")
    ctx, page = new_player(browser, "Keys")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.evaluate("startPractice({section:'rw', count:3}, 'Drill')")
    page.wait_for_selector("#v-match.active", timeout=8000)
    check("the shortcut tip is shown", "1" in page.inner_text("#kbd-tip") and "Enter" in page.inner_text("#kbd-tip"))
    page.locator("body").focus()
    page.keyboard.press("3")
    check("pressing 3 picks choice C", page.locator('#choice-grid .mchoice.sel[data-i="2"]').count() == 1)
    page.keyboard.press("b")
    check("pressing B picks choice B", page.locator('#choice-grid .mchoice.sel[data-i="1"]').count() == 1)
    page.keyboard.press("Enter")
    page.wait_for_selector("#reveal-card:not(.hidden)", timeout=8000)
    check("Enter submits the answer", True)
    check("the tip switches to next-question", "next question" in page.inner_text("#kbd-tip"))
    page.keyboard.press("Enter")
    page.wait_for_timeout(900)
    check("Enter moves to the next question", page.locator("#reveal-card.hidden").count() == 1
          and "2" in page.inner_text("#q-num"), page.inner_text("#q-num"))

    # Keys typed into a text box must not answer the question.
    page.click("#btn-report")
    page.wait_for_selector("#report-overlay:not(.hidden)")
    page.fill("#report-note", "1234 abcd")
    page.keyboard.press("2")
    check("typing in the report box doesn't pick answers", page.locator("#choice-grid .mchoice.sel").count() == 0)
    page.click('#report-form input[value="unclear"]')
    page.click("#btn-report-send")
    page.wait_for_selector("#report-overlay.hidden", state="attached", timeout=8000)
    check("a report sends and the dialog closes", True)
    check("the Report button shows it was reported", page.locator("#btn-report[disabled]").count() == 1
          and "Reported" in page.inner_text("#btn-report"))
    qid = page.evaluate("game.currentQ.id")
    res = page.evaluate("(id) => api('report', {questionId: id, reason: 'bogus', playerKey: profile.playerKey})", qid)
    check("a report with a made-up reason is refused", "error" in res, str(res))
    res = page.evaluate("api('report', {questionId: 'no-such-question', reason: 'other', playerKey: profile.playerKey})")
    check("a report for a question that doesn't exist is refused", "error" in res, str(res))
    page.keyboard.press("Escape")
    check("no page errors with shortcuts and reports", not errors, str(errors))
    ctx.close()


def test_resync(browser):
    print("\n24. Catching up after a dropped connection, and a lost game")
    a_ctx, a = new_player(browser, "Hoster")
    b_ctx, b = new_player(browser, "Dropper")
    errors = []
    b.on("pageerror", lambda e: errors.append(str(e)))
    code = a.evaluate("""async () => {
        const res = await api('create', {name: profile.name, settings: {section: 'rw', count: 3}});
        ME.code = res.code; ME.playerId = res.playerId; game.myName = res.yourName;
        game.mode = 'party'; game.isHost = true; game.phase = 'lobby';
        await connectEvents(); renderLobby(res.state); switchView('v-lobby'); return res.code; }""")
    b.evaluate("""async (c) => {
        const res = await api('join', {code: c, name: profile.name});
        ME.code = res.code; ME.playerId = res.playerId; game.myName = res.yourName;
        game.mode = 'party'; game.isHost = false; game.phase = 'lobby';
        await connectEvents(); renderLobby(res.state); switchView('v-lobby'); }""", code)
    b.wait_for_timeout(600)
    # B's stream silently dies; the host starts and the first question goes out without B.
    b.evaluate("eventSource.close()")
    a.evaluate("api('start')")
    a.wait_for_selector("#v-match.active", timeout=8000)
    b.wait_for_timeout(800)
    check("a player with a dead stream missed the question", b.locator("#v-match.active").count() == 0)
    b.evaluate("syncGame()")
    b.wait_for_selector("#v-match.active", timeout=8000)
    check("syncing catches them up to the current question",
          b.inner_text("#q-text") == a.inner_text("#q-text"))
    check("syncing reconnects the event stream", b.evaluate("!!eventSource && eventSource.readyState !== 2"))
    # The game disappears (what a server restart does): the page says so and leaves.
    b.evaluate("ME.code = 'ZZZZZ'; syncGame()")
    b.wait_for_selector("#notice-overlay:not(.hidden)", timeout=8000)
    check("a lost game is explained", "ended" in b.inner_text("#notice-title").lower(), b.inner_text("#notice-title"))
    check("and the player lands back on Play", b.locator("#v-play.active").count() == 1 and b.evaluate("game.phase") == "idle")
    b.click("#btn-notice-ok")
    check("no page errors while resyncing", not errors, str(errors))
    a_ctx.close()
    b_ctx.close()


def main():
    print(f"Lumo end-to-end tests against {BASE}")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for fn in (test_first_run, test_navigation, test_question_bank,
                   test_solo_and_mistakes, test_planner_and_vocab, test_search,
                   test_tools, test_party, test_duel, test_duel_difficulty, test_practice_and_grid_in, test_pictures, test_responsive,
                   test_masterclass, test_coach, test_tutor, test_classes,
                   test_friends, test_invite_join, test_mark_reviewed, test_shortcuts_and_report, test_resync, test_2v2, test_bot_duel, test_accounts, test_security, test_theme,
                   test_update_notice, test_test_date_and_reference):
            try:
                fn(browser)
            except Exception as exc:  # a crash in one group shouldn't hide the rest
                results.append((f"{fn.__name__} crashed", False, str(exc)[:300]))
                print(f"  [FAIL] {fn.__name__} crashed — {str(exc)[:300]}")
        browser.close()

    passed = sum(1 for _, ok, _ in results if ok)
    failed = [(n, d) for n, ok, d in results if not ok]
    print(f"\n{'=' * 60}\n{passed}/{len(results)} checks passed")
    if failed:
        print("\nFailures:")
        for name, detail in failed:
            print(f"  - {name}" + (f": {detail}" if detail else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
