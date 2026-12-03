/* Lumo: SAT prep app. Frontend for the "Lumo SAT Prep" design, wired to the
   Python SSE game server (solo rush, code parties, 1v1 duel matchmaking). */

const $ = (id) => document.getElementById(id);
const LETTERS = ['A', 'B', 'C', 'D'];
const SECTION_LABEL = { math: 'Math', rw: 'Reading & Writing', mixed: 'Mixed' };
const DIFF_LABEL = { easy: 'Easy', medium: 'Medium', hard: 'Hard' };

/* ================= Profile (localStorage) ================= */
const DEFAULT_PROFILE = {
  name: '', elo: 1200, wins: 0, losses: 0, points: 0,
  // One rating per duel difficulty; `elo` above is the best of the three.
  elos: { easy: 1200, medium: 1200, hard: 1200 },
  attempted: 0, correct: 0, errors: 0, bestStreak: 0, dayStreak: 1,
  solved: { math: 0, rw: 0 }, sessions: [], testDate: '',
  lastPlayed: 0,
  mistakes: [],        // [{id, question, passage, choices, domain, skill, difficulty, mine, correctIndex, explanation, when}]
  domainStats: {},     // { [domain]: {correct, total} }
  plan: null,          // { week, tasks: [{id, label, domain, section, count, done}] }
  vocabKnown: [],
  retryCorrect: 0, retryTotal: 0,
  // Social identity. playerKey is this browser's handle for classes, the friends
  // list, and tutor applications. There are no passwords, so it identifies a
  // browser rather than a person: enough for a roster, not for anything risky.
  playerKey: '', friendCode: '',
  friends: [],         // [{code, name}] added by friend code
  classes: [],         // [{code, name, isTeacher}] cached for the sidebar
  lessonsDone: [],     // ids from lessons.json
  seen: [],            // ids of answered questions, newest last (so sets avoid repeats)
  matchLog: [],        // past games, newest first, each with every question and your answer
};
// Fill in anything an older or partial profile is missing. DEFAULT_PROFILE is
// cloned so its arrays are never shared with (and mutated through) a profile.
function normalizeProfile(raw) {
  const p = { ...JSON.parse(JSON.stringify(DEFAULT_PROFILE)), ...(raw || {}) };
  p.solved = { ...DEFAULT_PROFILE.solved, ...(p.solved || {}) };
  // Profiles from before per-difficulty ratings start every ladder at their old rating.
  p.elos = { easy: p.elo, medium: p.elo, hard: p.elo, ...(p.elos || {}) };
  ['mistakes', 'vocabKnown', 'friends', 'classes', 'lessonsDone', 'sessions', 'seen', 'matchLog'].forEach((k) => {
    if (!Array.isArray(p[k])) p[k] = [];
  });
  if (!p.domainStats || typeof p.domainStats !== 'object') p.domainStats = {};
  return p;
}
let profile = normalizeProfile(JSON.parse(localStorage.getItem('lumo-profile') || '{}'));
function saveProfile() {
  localStorage.setItem('lumo-profile', JSON.stringify(profile));
  // Signed-in players also save to their account (account.js).
  if (typeof queueCloudSave === 'function') queueCloudSave();
}
// Swap in another profile (an account's, after signing in) without replacing
// the object every module already holds a reference to.
function replaceProfile(raw) {
  const next = normalizeProfile(raw);
  if (!next.playerKey) next.playerKey = profile.playerKey;
  Object.keys(profile).forEach((k) => { delete profile[k]; });
  Object.assign(profile, next);
  localStorage.setItem('lumo-profile', JSON.stringify(profile));
}
// Mint the social identity once and persist it immediately. Without the save,
// every reload would hand out a new key and the browser would silently lose its
// classes, friend code, and tutor application.
if (!profile.playerKey) {
  profile.playerKey = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now())
    .replace(/-/g, '');
  localStorage.setItem('lumo-profile', JSON.stringify(profile));
}

// The signed-in username, or '' for a guest. account.js owns the session.
function accountUsername() {
  try { return (JSON.parse(localStorage.getItem('lumo-account') || 'null') || {}).username || ''; }
  catch (e) { return ''; }
}
function identityLabel() {
  const n = profile.name || 'guest';
  return accountUsername()
    ? `Signed in as ${n} (@${accountUsername()}). Open your account`
    : `Playing as ${n}, not signed in. Sign in or change your nickname`;
}
// Refresh every place the player's name shows outside the current screen.
function updateIdentityUI() {
  if ($('sb-username')) $('sb-username').textContent = profile.name || 'Sign in';
  if ($('btn-user')) {
    $('btn-user').setAttribute('aria-label', identityLabel());
    $('btn-user').classList.toggle('signed-in', !!accountUsername());
  }
  if ($('greet-name')) $('greet-name').textContent = profile.name || 'friend';
}

const DOMAIN_SECTION = {
  'Algebra': 'math', 'Advanced Math': 'math',
  'Problem-Solving and Data Analysis': 'math', 'Geometry and Trigonometry': 'math',
  'Information and Ideas': 'rw', 'Craft and Structure': 'rw',
  'Expression of Ideas': 'rw', 'Standard English Conventions': 'rw',
};
// Domains sorted worst-accuracy-first; unattempted domains count as neutral.
function weakestDomains(n) {
  const all = Object.keys(DOMAIN_SECTION).map((d) => {
    const s = profile.domainStats[d] || { correct: 0, total: 0 };
    const missed = s.total - s.correct;
    const acc = s.total ? s.correct / s.total : 0.5;
    return { domain: d, acc, total: s.total, missed };
  });
  all.sort((a, b) => (a.missed !== b.missed ? b.missed - a.missed : a.acc - b.acc));
  return all.slice(0, n);
}

/* ================= Nav / views ================= */
// Sidebar badge: how many of this week's plan tasks are still open.
function plannerBadge() {
  if (!profile.plan || profile.plan.week !== weekKey()) return '';
  const open = profile.plan.tasks.filter((t) => !t.done).length;
  return open ? String(open) : '';
}

const ICONS = {
  home: 'M3 10.5 12 3l9 7.5V21H3z',
  tutor: 'M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M4 21c0-3.3 3.6-6 8-6s8 2.7 8 6',
  ai: 'M12 3l1.9 4.8L18.7 9.7l-4.8 1.9L12 16.4l-1.9-4.8L5.3 9.7l4.8-1.9z',
  planner: 'M4 6h16v15H4zM4 10.5h16M8.5 3v4M15.5 3v4',
  reading: 'M4 5h6a2 2 0 0 1 2 2v13a2 2 0 0 0-2-2H4zM20 5h-6a2 2 0 0 0-2 2v13a2 2 0 0 1 2-2h6z',
  math: 'M6 5h12l-7 7 7 7H6',
  bank: 'M6 3h12v18l-6-4-6 4z',
  rush: 'M13 2 5 14h6l-1 8 8-12h-6z',
  target: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6',
  tests: 'M6 3h8l4 4v14H6zM14 3v4h4M9 13h6M9 17h4',
  vocab: 'M4 5h16v11H9l-5 4z',
  saved: 'M12 4l2.4 5 5.6.8-4 3.9.9 5.5-4.9-2.6-4.9 2.6.9-5.5-4-3.9 5.6-.8z',
  analytics: 'M5 20V10M12 20V4M19 20v-7',
  classes: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7M2 20c0-3 3.1-5 7-5s7 2 7 5M17 20c0-2.6-1-4-2.5-5 3 .2 5.5 1.9 5.5 5',
  play: 'M9 6.5v11l9-5.5z',
  spark: 'M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M18.4 5.6l-2.8 2.8M8.4 15.6l-2.8 2.8',
  chat: 'M4 5h16v11H9l-5 4z M8 9h8M8 12.5h5',
  gear: 'M12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M12 3v2.2M12 18.8V21M4.9 7.5l1.9 1.1M17.2 15.4l1.9 1.1M4.9 16.5l1.9-1.1M17.2 8.6l1.9-1.1',
};
// Six rail destinations, not fourteen. Each one is a section: the rail picks the
// section, a tab row inside the page picks the screen within it. Nothing was
// dropped: Vocab, Analytics and the rest moved one level down.
const NAV = [
  { name: 'Home', icon: 'home', items: [
    { name: 'Home', view: 'v-home' },
  ]},
  { name: 'Practice', icon: 'target', items: [
    { name: 'Question Bank', view: 'v-bank' },
    { name: 'Question Rush', view: 'v-rush' },
    { name: 'Vocab', view: 'v-vocab' },
    { name: 'Challenge Questions', view: 'challenge' },
    { name: 'Full-Length Tests', view: 'test' },
  ]},
  { name: 'Play', icon: 'play', items: [
    { name: 'Play', view: 'v-play' },
  ]},
  { name: 'Learn', icon: 'reading', items: [
    { name: 'Reading & Writing', view: 'v-masterclass', mcSection: 'rw' },
    { name: 'Math & Desmos', view: 'v-masterclass', mcSection: 'math' },
    { name: 'Ask Lumo', view: 'v-coach' },
  ]},
  { name: 'Progress', icon: 'analytics', items: [
    { name: 'Study Planner', view: 'v-planner', badge: plannerBadge },
    { name: 'Saved & Mistakes', view: 'v-mistakes' },
    { name: 'Game History', view: 'v-history' },
    { name: 'Analytics', view: 'v-analytics' },
  ]},
  { name: 'Classes', icon: 'classes', items: [
    { name: 'My Classes', view: 'v-classes' },
    { name: 'Apply As A Tutor', view: 'v-tutor' },
  ]},
];

const navItems = () => NAV.flatMap((g) => g.items.map((i) => ({ item: i, group: g })));
const findNav = (name) => navItems().find((n) => n.item.name === name)
  || navItems().find((n) => n.group.name === name);
// Badges are strings ('' when there is nothing to show), so coerce before adding.
const groupBadge = (g) => g.items.reduce((n, i) => {
  const b = typeof i.badge === 'function' ? i.badge() : i.badge;
  return n + (Number(b) || 0);
}, 0);

// Feature modules register their render function here so navTo does not need to
// know about every screen. Filled in by masterclass.js, coach.js, classroom.js.
const RENDERERS = {};


function icon(k, size = 18, sw = 1.7) {
  return `<svg class="ic" style="width:${size}px;height:${size}px;stroke-width:${sw}" viewBox="0 0 24 24"><path d="${ICONS[k]}"/></svg>`;
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// The mascot's outline in the sidebar.
const LUMO_BLOB = 'M50 4C78 4 96 22 96 50C96 78 78 96 50 96C22 96 4 78 4 50C4 22 22 4 50 4Z';

function buildSidebar() {
  const sb = $('sidebar');
  let html = `
    <span class="sb-brand" id="sb-brand" role="img" aria-label="Lumo">
      <svg class="lumo-svg" viewBox="0 0 100 100" aria-hidden="true">
        <path id="lumo-blob" class="lumo-blob" d="${LUMO_BLOB}"/>
        <ellipse class="eye" cx="36" cy="53" rx="8.5" ry="10.5"/>
        <ellipse class="eye" cx="66" cy="53" rx="8.5" ry="10.5"/>
        <circle class="spark" cx="13" cy="13" r="10"/>
      </svg>
    </span>
    <nav class="sb-nav" id="sb-nav">`;

  NAV.forEach((group) => {
    const badge = groupBadge(group);
    html += `<button class="sb-item" data-navgroup="${esc(group.name)}" aria-label="${esc(group.name)}">
      ${icon(group.icon, 21)}
      ${badge ? `<span class="sb-badge">${esc(badge)}</span>` : ''}
      <span class="sb-tip">${esc(group.name)}</span>
    </button>`;
  });

  html += `</nav>
    <div class="sb-foot">
      <button class="sb-user ${accountUsername() ? 'signed-in' : ''}" id="btn-user" aria-label="${esc(identityLabel())}">
        <span class="lumo round lilac"></span>
        <span class="sb-tip" id="sb-username">${esc(profile.name || 'Sign in')}</span>
      </button>
      <button class="sb-theme" id="btn-theme" aria-label="Switch between light and dark">
        <svg class="ic moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/></svg>
        <svg class="ic sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M19.1 4.9l-1.8 1.8M6.7 17.3l-1.8 1.8"/></svg>
        <span class="sb-tip" id="theme-tip">Dark mode</span>
      </button>
    </div>`;

  sb.innerHTML = html;
  sb.querySelectorAll('[data-navgroup]').forEach((b) => {
    b.onclick = () => navTo(b.dataset.navgroup);
  });
  $('btn-user').onclick = () => promptName();
  $('btn-theme').onclick = toggleTheme;
  syncThemeLabel();
}

/* ================= Theme =================
   No stored choice means follow the OS. Picking one pins it for this browser. */
function systemPrefersDark() {
  return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
}

function isDark() {
  const set = document.documentElement.dataset.theme;
  return set ? set === 'dark' : systemPrefersDark();
}

function syncThemeLabel() {
  const tip = $('theme-tip');
  if (tip) tip.textContent = isDark() ? 'Light mode' : 'Dark mode';
  // the test screen hides the rail, so it carries its own switch
  const label = $('test-theme-label');
  if (label) label.textContent = isDark() ? 'Light' : 'Dark';
}

function toggleTheme() {
  const next = isDark() ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('lumo-theme', next); } catch (e) { /* private mode */ }
  syncThemeLabel();
}

// Follow the OS while the viewer has not chosen for themselves.
if (window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  const onChange = () => { if (!document.documentElement.dataset.theme) syncThemeLabel(); };
  if (mq.addEventListener) mq.addEventListener('change', onChange);
}

// A short fade when a page opens. Only page-style views; the match screen stays
// still so questions never jump while you are reading them. It's a CSS animation
// whose resting style is the visible one, so if it never runs (a background tab
// can throttle it) the content is simply there.
function animateView(id) {
  const view = $(id);
  if (!view) return;
  view.classList.remove('animate-in');
  void view.offsetWidth;   // reflow, so the animation restarts on every visit
  view.classList.add('animate-in');
}

// Keeps the Study Planner count in the sidebar in sync as tasks get checked off.
function refreshPlannerBadge() {
  const group = NAV.find((g) => g.items.some((i) => i.name === 'Study Planner'));
  const item = document.querySelector(`.sb-item[data-navgroup="${group.name}"]`);
  if (!item) return;
  const count = groupBadge(group);
  let badge = item.querySelector('.sb-badge');
  if (count) {
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'sb-badge';
      item.appendChild(badge);
    }
    badge.textContent = count;
  } else if (badge) {
    badge.remove();
  }
  const tabCount = document.querySelector('.subnav-tab[data-navitem="Study Planner"] .subnav-count');
  if (!tabCount) return;
  const left = plannerBadge();
  if (left) tabCount.textContent = left; else tabCount.remove();
}

// The rail picks a section; this row picks the screen inside it, and sits with
// the page title it belongs to. Sections with one screen get no row.
function renderSubnav(group, activeItem) {
  const view = $(activeItem.view);
  const page = view && view.querySelector('.page');
  if (!page) return;
  const existing = page.querySelector('.subnav');
  if (group.items.length < 2) { if (existing) existing.remove(); return; }
  const nav = existing || document.createElement('nav');
  nav.className = 'subnav';
  nav.setAttribute('aria-label', `${group.name} sections`);
  nav.innerHTML = group.items.map((it) => {
    const badge = typeof it.badge === 'function' ? it.badge() : it.badge;
    const on = it.name === activeItem.name;
    return `<button class="subnav-tab${on ? ' active' : ''}" data-navitem="${esc(it.name)}"${on ? ' aria-current="page"' : ''}>
      ${esc(it.name)}${badge ? `<span class="subnav-count">${esc(badge)}</span>` : ''}
    </button>`;
  }).join('');
  nav.querySelectorAll('[data-navitem]').forEach((b) => {
    b.onclick = () => navTo(b.dataset.navitem);
  });
  if (!existing) {
    const head = page.querySelector('.play-head') || page.querySelector('.title-row');
    if (head) head.after(nav); else page.prepend(nav);
  }
}

let activeNav = 'Home';
function navTo(name) {
  const found = findNav(name);
  if (!found) return;
  const { item, group } = found;
  if (leaveGuard()) return;
  activeNav = item.name;
  let activeBtn = null;
  document.querySelectorAll('.sb-item').forEach((b) => {
    const on = b.dataset.navgroup === group.name;
    b.classList.toggle('active', on);
    if (on) activeBtn = b;
  });
  // On narrow screens the rail becomes a horizontally scrolling top bar, so the
  // item you just picked can sit off-screen. Bring it into view.
  if (activeBtn && activeBtn.scrollIntoView) {
    activeBtn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  if (item.view === 'challenge') {
    // Challenge Questions = a hard-only mixed drill straight from the bank.
    startPractice({ section: 'mixed', difficulties: ['hard'], count: 10 }, 'Challenge');
    return;
  }
  if (item.view === 'test') {
    // Practice test: a longer mixed set that reports an estimated 400-1600 score.
    startPractice({ section: 'mixed', count: 20 }, 'Practice test');
    return;
  }
  switchView(item.view);
  renderSubnav(group, item);
  if (item.view === 'v-home') renderHome();
  if (item.view === 'v-rush') renderRush();
  if (item.view === 'v-play') renderPlay();
  if (item.view === 'v-analytics') renderAnalytics();
  if (item.view === 'v-bank') renderBank();
  if (item.view === 'v-mistakes') renderMistakes();
  if (item.view === 'v-history') renderHistory();
  if (item.view === 'v-planner') renderPlanner();
  if (item.view === 'v-vocab') renderVocab();
  if (RENDERERS[item.view]) RENDERERS[item.view](item);
}

function switchView(id) {
  document.querySelectorAll('.view').forEach((v) => v.classList.remove('active'));
  $(id).classList.add('active');
  document.body.classList.toggle('testing', id === 'v-match');
  if (id !== 'v-match') { openCalc(false); openRef(false); closeTrack(); }
  document.querySelector('.main').scrollTop = 0;
  animateView(id);
}

// Warn when navigating away from an active game.
function leaveGuard() {
  if (game.phase === 'question' || game.phase === 'reveal') {
    if (!confirm('Leave the current game? Your progress in this match will be lost.')) return true;
    teardownGame();
  } else if (game.phase === 'queue') {
    cancelQueue(true);
  } else if (game.phase === 'lobby') {
    teardownGame();
  }
  return false;
}

// A message that needs reading, with an OK button (a toast vanishes too fast).
function notice(title, body) {
  $('notice-title').textContent = title;
  $('notice-body').textContent = body;
  $('notice-overlay').classList.remove('hidden');
  $('btn-notice-ok').focus();
}
$('btn-notice-ok').onclick = () => $('notice-overlay').classList.add('hidden');

function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add('hidden'), 3200);
}

/* ================= Networking ================= */
// Empty means "same origin", which is how it runs locally and on a single host.
// When the frontend is served from somewhere else (a static host such as
// Vercel), public/config.js points this at the game server.
const API_BASE = (window.LUMO_API_BASE || '').replace(/\/+$/, '');

const ME = { code: null, playerId: null };
async function api(action, extra = {}) {
  const res = await fetch(`${API_BASE}/api/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code: ME.code, player: ME.playerId, ...extra }),
  });
  return res.json();
}

let eventSource = null;
// Resolves once the stream is actually open. Starting a game before the server
// has registered this listener would drop the first question broadcast.
function connectEvents() {
  if (eventSource) eventSource.close();
  eventSource = new EventSource(`${API_BASE}/api/events?code=${ME.code}&player=${ME.playerId}`);
  const on = (name, fn) => eventSource.addEventListener(name, (e) => fn(JSON.parse(e.data)));
  on('lobby_update', onLobbyUpdate);
  on('host_changed', ({ hostName }) => {
    if (hostName === game.myName) { game.isHost = true; toast('You are the host now'); }
    else toast(`${hostName} is the host now`);
  });
  on('question', onQuestion);
  on('answer_progress', ({ answered, total }) => {
    // only meaningful with other players; solo practice just reveals
    if (game.answered && game.mode !== 'solo') $('locked-note').textContent = `Locked in. ${answered} of ${total} answered`;
  });
  on('reveal', onReveal);
  on('game_over', onGameOver);
  on('back_to_lobby', (lobby) => { game.phase = 'lobby'; renderLobby(lobby); switchView('v-lobby'); });
  // A dropped stream (network blip, or the server restarting for an update)
  // used to freeze the game. Now it asks the server where things stand.
  eventSource.onerror = () => {
    scheduleSync(eventSource && eventSource.readyState === EventSource.CLOSED ? 300 : 3000);
  };

  return new Promise((resolve) => {
    let settled = false;
    const done = () => { if (!settled) { settled = true; resolve(); } };
    eventSource.addEventListener('open', done);
    setTimeout(done, 2000); // fallback so a stalled stream never blocks the UI
  });
}

/* ================= Keeping in sync =================
   /api/sync returns the game's current phase with the question, reveal, or
   results in it, so a player who missed events catches up instead of
   waiting forever. If the game no longer exists, say so and go back. */
let syncTimer = null;
let syncing = false;
function scheduleSync(delay) {
  clearTimeout(syncTimer);
  syncTimer = setTimeout(syncGame, delay);
}
async function syncGame() {
  if (syncing || !ME.code || !['lobby', 'question', 'reveal'].includes(game.phase)) return;
  syncing = true;
  let st = null;
  try { st = await api('sync'); } catch (e) { st = null; }
  syncing = false;
  if (!ME.code) return;
  if (!st) return scheduleSync(5000);            // offline: keep trying
  if (st.error) return gameLost();
  if (st.you && st.you.name) game.myName = st.you.name;
  const shownIndex = game.currentQ ? game.currentQ.index : -1;
  if ((st.phase === 'question' || st.phase === 'reveal') && st.question
      && (st.question.index !== shownIndex || game.phase === 'lobby')) {
    onQuestion(st.question);
  }
  if (st.phase === 'reveal' && st.reveal && game.phase !== 'reveal') onReveal(st.reveal);
  if (st.phase === 'ended' && st.over) onGameOver(st.over);
  if (eventSource && eventSource.readyState === EventSource.CLOSED && ['lobby', 'question', 'reveal'].includes(game.phase)) {
    connectEvents();
  }
}
function gameLost() {
  teardownGame();
  navTo('Play');
  notice('That game ended',
    'The Lumo server restarted (usually for an update), so the game in progress was lost. '
    + 'Everything you answered before that is saved. Start a new game whenever you\u2019re ready.');
}
// A quiet check every 15 seconds while in a game catches a stream that died
// without telling anyone.
setInterval(() => {
  if (['lobby', 'question', 'reveal'].includes(game.phase) && !document.hidden) syncGame();
}, 15000);

/* ================= Game state ================= */
const game = {
  phase: 'idle', // idle | queue | lobby | question | reveal | over
  mode: 'solo',  // solo | party | duel
  isHost: false,
  section: 'mixed',
  currentQ: null,
  selected: null,
  answered: false,
  results: [],     // per-question true/false for the track
  total: 0,
  myScore: 0,
  startedAt: 0,
  timerInterval: null,
  clockOffset: 0,
  queueTicket: null,
  myName: '',
  queueTimers: [],
  opponent: null,
  lastBoard: [],
};

function teardownGame() {
  if (eventSource) { eventSource.close(); eventSource = null; }
  clearInterval(game.timerInterval);
  game.queueTimers.forEach(clearInterval);
  game.queueTimers = [];
  game.phase = 'idle';
  ME.code = null; ME.playerId = null;
}

/* ================= Solo / party entry ================= */
// One entry point for every single-player drill: rush, bank domain, challenge,
// planner task, and mistake review all come through here.
async function startPractice(settings, label) {
  if (!profile.name) return promptName(() => startPractice(settings, label));
  const s = {
    section: settings.section || 'mixed',
    domains: settings.domains || [],
    difficulties: settings.difficulties || [],
    ids: settings.ids || [],
    similar: settings.similar || '',
    count: settings.count || 10,
    practice: true,          // untimed, no speed scoring, never rated
  };
  game.ranked = false;
  const res = await api('create', { name: profile.name, elo: myElo(), settings: s, seen: profile.seen });
  if (res.error) return toast(res.error);
  ME.code = res.code; ME.playerId = res.playerId;
  game.myName = res.yourName || profile.name;
  game.mode = 'solo';
  game.isHost = true;
  game.section = s.section;
  game.label = label || null;
  game.reviewing = !!(s.ids && s.ids.length);
  await connectEvents();
  await api('start');
}

function startSolo(section) {
  return startPractice({ section, count: 10 });
}

async function hostParty() {
  if (!profile.name) return promptName(hostParty);
  const res = await api('create', {
    name: profile.name, seen: profile.seen,
    settings: { section: 'mixed', domains: [], difficulties: [], count: 10 },
  });
  if (res.error) return toast(res.error);
  ME.code = res.code; ME.playerId = res.playerId;
  game.myName = res.yourName || profile.name;
  game.mode = 'party'; game.isHost = true; game.section = 'mixed'; game.phase = 'lobby'; game.ranked = false;
  await connectEvents();
  renderLobby(res.state);
  switchView('v-lobby');
}

async function joinParty() {
  const code = $('code-input').value.trim().toUpperCase();
  if (code.length !== 5) return toast('Party codes are 5 letters.');
  if (!profile.name) return promptName(joinParty);
  const res = await api('join', { code, name: profile.name, elo: myElo() });
  if (res.error) return toast(res.error);
  ME.code = res.code; ME.playerId = res.playerId;
  game.myName = res.yourName || profile.name;
  game.mode = 'party'; game.isHost = false; game.phase = 'lobby'; game.ranked = false;
  await connectEvents();
  renderLobby(res.state);
  switchView('v-lobby');
}

/* ================= Matchmaking ================= */
let duelSection = 'mixed';
let duelDifficulty = 'medium';
const myElo = (d = duelDifficulty) => profile.elos[d] || 1200;

// Standard Elo against the opponent's rating on the same difficulty ladder.
// score: 1 win, 0.5 tie, 0 loss. Returns the change applied.
function applyElo(difficulty, oppElo, score) {
  const d = DIFF_LABEL[difficulty] ? difficulty : 'medium';
  const mine = myElo(d);
  const expected = 1 / (1 + Math.pow(10, ((oppElo || 1200) - mine) / 400));
  const delta = Math.round(32 * (score - expected));
  profile.elos[d] = Math.max(100, mine + delta);
  profile.elo = Math.max(...Object.values(profile.elos));
  return delta;
}
// Ranked results come from the server, which also saves them to the player's
// account. The local calculation is only a fallback for an older server.
function takeRating(data, fallback) {
  const r = data.ratings && data.ratings[game.myName];
  if (!r || !DIFF_LABEL[r.difficulty]) return fallback();
  profile.elos[r.difficulty] = r.elo;
  profile.elo = Math.max(...Object.values(profile.elos));
  return r.delta;
}
async function findMatch(mode) {
  const queueMode = mode === '2v2' ? '2v2' : '1v1';
  if (!profile.name) return promptName(() => findMatch(queueMode));
  game.phase = 'queue';
  game.mode = queueMode === '2v2' ? 'team' : 'duel';
  game.queueMode = queueMode;
  game.section = duelSection;
  game.difficulty = duelDifficulty;
  game.ranked = true;      // only the ranked queue moves Elo
  $('queue-kind').textContent = queueMode === '2v2' ? '2v2 Team duel' : '1v1 Duel';
  $('queue-mode-chip').textContent = `${SECTION_LABEL[duelSection]} · ${DIFF_LABEL[duelDifficulty]} · 10 questions`;
  $('queue-title').textContent = queueMode === '2v2'
    ? 'Building two teams…' : 'Searching for an opponent…';
  $('queue-sub').textContent = queueMode === '2v2'
    ? 'A 2v2 starts once four players are waiting'
    : `Matching you with someone near ${myElo().toLocaleString()} ${DIFF_LABEL[duelDifficulty]} ELO`;
  switchView('v-queue');
  const started = Date.now();
  const tick = setInterval(() => {
    const s = Math.floor((Date.now() - started) / 1000);
    $('queue-elapsed').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} elapsed`;
  }, 500);
  game.queueTimers.push(tick);

  const res = await api('queue', {
    name: profile.name, section: duelSection, count: 10, mode: queueMode,
    difficulty: duelDifficulty, elo: myElo(),
    token: typeof accountToken === 'function' ? accountToken() : '',
    seen: profile.seen,
  });
  if (res.matched) return enterDuel(res);
  game.queueTicket = res.ticket;
  showQueueWaiting(res.waiting, res.needed);
  const poll = setInterval(async () => {
    if (game.phase !== 'queue') return clearInterval(poll);
    const st = await api('queue_status', { ticket: game.queueTicket });
    if (st.matched) { clearInterval(poll); enterDuel(st); }
    else if (st.expired) { clearInterval(poll); cancelQueue(); toast('The queue timed out. Try again.'); }
    else showQueueWaiting(st.waiting, st.needed);
  }, 1500);
  game.queueTimers.push(poll);
}

// 2v2 needs four players, so say how many are still missing.
function showQueueWaiting(waiting, needed) {
  const chip = $('queue-waiting');
  if (!chip) return;
  if (!needed || needed <= 2) { chip.classList.add('hidden'); return; }
  const have = Math.max(1, waiting || 1);
  chip.textContent = `${have} of ${needed} players ready`;
  chip.classList.remove('hidden');
}

async function enterDuel(res) {
  game.queueTimers.forEach(clearInterval);
  game.queueTimers = [];
  ME.code = res.code; ME.playerId = res.playerId;
  game.myName = res.yourName || profile.name;
  game.phase = 'lobby';
  switchView('v-lobby');
  await connectEvents();  // server pushes lobby_update on connect
}

function cancelQueue(silent) {
  game.queueTimers.forEach(clearInterval);
  game.queueTimers = [];
  if (game.queueTicket) api('queue_cancel', { ticket: game.queueTicket });
  game.queueTicket = null;
  game.phase = 'idle';
  if (!silent) { navTo('Play'); }
}

/* ================= Lobby ================= */
// When nobody else is in the queue, the server fills seats with bots. They
// play like people near your rating, but they're always labeled.
const botTag = (p) => (p.bot ? ' <span class="bot-tag" title="Practice bot: fills in when no one else is in the queue">Bot</span>' : '');

function onLobbyUpdate(lobby) {
  if (game.phase === 'lobby') renderLobby(lobby);
}

function renderLobby(lobby) {
  const isTeam = lobby.mode === 'team';
  const isDuel = lobby.mode === 'duel' || isTeam;
  game.mode = lobby.mode === 'party' ? game.mode : lobby.mode;
  const diffs = (lobby.settings && lobby.settings.difficulties) || [];
  if (isDuel) game.difficulty = diffs.length === 1 ? diffs[0] : (game.difficulty || 'medium');
  $('lobby-eyebrow').textContent = isDuel ? 'MATCH FOUND' : 'PARTY LOBBY';
  $('lobby-title').textContent = isTeam
    ? `2v2 Team duel · ${SECTION_LABEL[lobby.settings.section]} · ${lobby.questionCount} questions`
    : isDuel
      ? `1v1 Duel · ${SECTION_LABEL[lobby.settings.section]} · ${DIFF_LABEL[game.difficulty] || 'Medium'} · ${lobby.questionCount} questions`
      : `Party · ${SECTION_LABEL[lobby.settings.section]} · ${lobby.questionCount} questions`;
  $('lobby-sub').textContent = isTeam
    ? 'Two teams of two · answer inside your own section for a 25% specialist bonus'
    : isDuel
      ? 'Same questions for both players · speed and streaks decide it · Ranked'
      : `${lobby.players.length} player${lobby.players.length === 1 ? '' : 's'} in. Up to 20 can join.`;
  if (isDuel && lobby.players.some((p) => p.bot)) {
    $('lobby-sub').textContent = `No one else was searching, so ${isTeam ? 'bots near your rating fill the open seats' : 'a bot near your rating took the seat'} · still ranked`;
  }
  $('lobby-code-wrap').classList.toggle('hidden', isDuel);
  if (!isDuel) $('lobby-code').textContent = lobby.code;

  const mine = lobby.players.find((p) => p.name === game.myName);
  const others = lobby.players.filter((p) => p.name !== game.myName);
  game.opponent = others[0] ? others[0].name : null;

  const cardFor = (p, them) => `
    <div class="player-card">
      <span class="lumo round ${them ? 'pink' : 'lilac'}"></span>
      <span class="n">${esc(p.name)}${botTag(p)}</span>
      <span class="s">${p.isHost ? 'Host · ' : ''}${isDuel ? `${(p.elo || 1200).toLocaleString()} ELO · ` : ''}${p.connected ? 'connected' : 'disconnected'}</span>
      <span class="ready-pill ${p.ready || (!isDuel && p.isHost) ? 'yes' : 'no'}">
        <span class="${p.ready || (!isDuel && p.isHost) ? 'dot-g' : 'dot-a'}"></span>
        ${p.ready ? 'Ready' : (isDuel ? 'Getting ready…' : (p.isHost ? 'Host' : 'Joined'))}
      </span>
    </div>`;

  let html = '';
  if (isTeam) {
    const side = (t) => lobby.players.filter((p) => p.team === t);
    const teamBlock = (t) => `
      <div class="team-block team-${t.toLowerCase()}">
        <span class="team-tag">Team ${t}</span>
        ${side(t).map((p) => `
          <div class="player-card compact ${p.name === game.myName ? 'me' : ''}">
            <span class="lumo round ${t === 'A' ? 'lilac' : 'pink'}"></span>
            <span class="n">${esc(p.name)}${botTag(p)}${p.name === game.myName ? ' <span class="you-tag">you</span>' : ''}</span>
            <span class="s">${p.role === 'math' ? 'Math specialist' : 'Reading specialist'}</span>
            <span class="ready-pill ${p.ready ? 'yes' : 'no'}">
              <span class="${p.ready ? 'dot-g' : 'dot-a'}"></span>${p.ready ? 'Ready' : 'Getting ready…'}
            </span>
          </div>`).join('')}
      </div>`;
    html = teamBlock('A')
      + `<div class="vs-block"><span class="vs">VS</span><span class="in">${
          lobby.players.every((p) => p.ready) ? 'starting…' : 'waiting for ready'}</span></div>`
      + teamBlock('B');
  } else if (isDuel && mine && others.length === 1) {
    html = cardFor(mine, false)
      + `<div class="vs-block"><span class="vs">VS</span><span class="in">${others[0].ready && mine.ready ? 'starting…' : 'waiting for ready'}</span></div>`
      + cardFor(others[0], true);
  } else {
    html = lobby.players.map((p) => cardFor(p, p.name !== game.myName)).join('');
  }
  $('lobby-players').innerHTML = html;

  const btn = $('btn-ready');
  if (isDuel) {
    btn.textContent = mine && mine.ready ? 'Ready. Waiting…' : 'Ready up';
    btn.disabled = !!(mine && mine.ready);
    btn.classList.remove('hidden');
  } else if (game.isHost) {
    btn.textContent = 'Start game';
    btn.disabled = false;
    btn.classList.remove('hidden');
  } else {
    btn.textContent = 'Waiting for the host…';
    btn.disabled = true;
  }
}

$('btn-ready').onclick = async () => {
  // Duels and 2v2 start once every player has readied up. Only a party's host
  // starts a match by hand; sending 'start' here let a 2v2 host skip ready-up.
  if (game.mode === 'duel' || game.mode === 'team') await api('ready');
  else await api('start');
};
$('btn-leave-lobby').onclick = () => { teardownGame(); navTo('Play'); };

/* ================= Match ================= */
function onQuestion(q) {
  game.phase = 'question';
  game.currentQ = q;
  game.selected = null;
  game.answered = false;
  game.total = q.total;
  game.clockOffset = q.serverNow - Date.now();
  if (q.index === 0) {
    game.startedAt = Date.now(); game.results = []; game.myScore = 0; game.lastBoard = [];
    game.marked = new Set();
  }
  game.crossed = new Set();

  const modeLbl = game.mode === 'duel' ? '1V1 DUEL'
    : game.mode === 'party' ? 'PARTY'
    : (game.label ? game.label.toUpperCase() : 'SOLO RUSH');
  $('match-mode').textContent = `${modeLbl} · ${q.domain.toUpperCase()}`;
  $('match-progress').textContent = `Question ${q.index + 1} of ${q.total}`;
  $('tb-section').textContent = q.section === 'math' ? 'Math' : 'Reading and Writing';
  $('tb-name').textContent = game.myName || 'You';
  $('q-num').textContent = q.index + 1;
  $('q-kicker').textContent = `${q.domain} · ${q.difficulty}`;
  const passage = $('q-passage');
  passage.classList.remove('rich');
  if (q.passage) {
    passage.textContent = q.passage;
    if (q.rich && q.rich.passage) window.Rich.render(passage, q.rich.passage);
    passage.classList.remove('hidden');
  } else passage.classList.add('hidden');
  $('tb-body').classList.toggle('split', !!q.passage);
  // Figures are SVGs drawn by tools/gen_figures.py and served with the question.
  // Reading questions show theirs under the passage; math shows it above the stem.
  const fig = $('q-figure');
  fig.innerHTML = q.figure || '';
  fig.classList.toggle('hidden', !q.figure);
  if (q.passage) $('tb-passage-pane').appendChild(fig);
  else $('q-text').before(fig);
  $('q-text').classList.remove('rich');
  $('q-text').textContent = q.question;
  if (q.rich && q.rich.question) window.Rich.render($('q-text'), q.rich.question);
  setMarked(game.marked.has(q.index));

  const spr = q.type === 'spr';
  game.response = '';
  $('spr').classList.toggle('hidden', !spr);
  $('choice-grid').classList.toggle('hidden', spr);
  $('btn-abc').classList.toggle('hidden', spr);
  const input = $('spr-input');
  input.value = '';
  input.disabled = false;
  input.className = '';
  $('spr-preview').textContent = '';
  const grid = $('choice-grid');
  grid.className = `choice-grid${game.crossOut ? ' xo-on' : ''}${spr ? ' hidden' : ''}`;
  grid.innerHTML = q.choices.map((c, i) => `
    <div class="mrow" data-row="${i}">
      <button class="mchoice" data-i="${i}">
        <span class="key">${LETTERS[i]}</span>
        <span class="val">${esc(c)}</span>
      </button>
      <button class="xo" data-x="${i}" aria-label="Cross out choice ${LETTERS[i]}">${LETTERS[i]}</button>
    </div>`).join('');
  if (q.rich && q.rich.choices) {
    grid.querySelectorAll('.val').forEach((v, i) => { if (q.rich.choices[i]) window.Rich.render(v, q.rich.choices[i]); });
  }
  grid.querySelectorAll('.mchoice').forEach((b) => {
    b.onclick = () => {
      if (game.answered) return;
      const i = parseInt(b.dataset.i, 10);
      if (game.crossed.has(i)) toggleCross(i);    // picking a crossed-out choice brings it back
      game.selected = i;
      grid.querySelectorAll('.mchoice').forEach((x) => x.classList.toggle('sel', x === b));
      $('btn-lock').disabled = false;
    };
  });
  grid.querySelectorAll('.xo').forEach((b) => {
    b.onclick = () => { if (!game.answered) toggleCross(parseInt(b.dataset.x, 10)); };
  });

  $('btn-lock').disabled = true;
  $('btn-lock').classList.remove('hidden');
  setKbdTip(spr ? 'spr' : 'mcq');
  const reported = game.reported && game.reported.has(q.id);
  $('btn-report').disabled = !!reported;
  $('btn-report').lastChild.textContent = reported ? ' Reported' : ' Report';
  if (spr) setTimeout(() => $('spr-input').focus(), 50);
  $('locked-note').classList.add('hidden');
  $('match-actions').classList.remove('hidden');
  $('reveal-actions').classList.add('hidden');
  $('reveal-note').textContent = '';
  $('reveal-card').classList.add('hidden');
  document.querySelector('#v-match .tb-q-pane').scrollTop = 0;
  $('tb-passage-pane').scrollTop = 0;
  closeTrack();
  $('speed-note').textContent = q.untimed
    ? `Practice is untimed: a correct answer earns the full ${q.basePoints} pts however long you take.`
    : `Base ${q.basePoints} pts. Answer fast for up to 2×; streaks add up to +500.`;
  $('tip-text').textContent = game.mode === 'duel'
    ? 'Hints are off in ranked duels. Lumo explains every question at the reveal.'
    : 'Lumo will explain the answer as soon as the question closes.';

  // Highlighting resets per question. The calculator and reference sheet stay
  // where the student put them across math questions and close on reading.
  setHighlightMode(false);
  if (q.section !== 'math') { openCalc(false); openRef(false); }
  $('btn-calc').classList.toggle('hidden', q.section !== 'math');
  $('btn-ref').classList.toggle('hidden', q.section !== 'math');
  $('btn-highlight').classList.toggle('hidden', !q.passage);

  renderTrack(q.index);
  renderBars();
  startTimer(q.endsAt, q.durationMs);
  switchView('v-match');
}

// Grid-in: keep only characters a typed SAT answer can contain.
$('spr-input').addEventListener('input', () => {
  const input = $('spr-input');
  const clean = input.value.replace(/−/g, '-').replace(/[^0-9./-]/g, '').slice(0, 7);
  if (clean !== input.value) input.value = clean;
  game.response = clean;
  $('spr-preview').textContent = clean ? clean.replace(/-/g, '−') : '';
  $('btn-lock').disabled = !clean || game.answered;
});
$('spr-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !$('btn-lock').disabled) $('btn-lock').click();
});

$('btn-lock').onclick = async () => {
  const spr = game.currentQ && game.currentQ.type === 'spr';
  if (game.answered || (spr ? !game.response : game.selected === null)) return;
  game.answered = true;
  $('btn-lock').disabled = true;
  if (spr) {
    $('spr-input').disabled = true;
    $('locked-note').textContent = `Locked in ${game.response.replace(/-/g, '−')}. Waiting…`;
  } else {
    document.querySelectorAll('#choice-grid .mchoice').forEach((b) => (b.disabled = true));
    $('locked-note').textContent = `Locked in ${LETTERS[game.selected]}. Waiting…`;
  }
  // Solo practice has no one to wait for: Submit goes straight to the answer.
  $('locked-note').classList.toggle('hidden', game.mode === 'solo');
  await api('answer', spr ? { response: game.response } : { choice: game.selected });
};

function startTimer(endsAt, durationMs) {
  clearInterval(game.timerInterval);
  // Practice is untimed: no countdown, no draining bar, nothing to hurry for.
  const untimed = !endsAt;
  $('tb-untimed').classList.toggle('hidden', !untimed);
  $('match-timer').classList.toggle('hidden', untimed);
  $('btn-hide-timer').classList.toggle('hidden', untimed);
  if (untimed) { $('speed-fill').style.width = '0%'; return; }
  const tick = () => {
    const remaining = Math.max(0, endsAt - (Date.now() + game.clockOffset));
    const secs = Math.ceil(remaining / 1000);
    $('match-timer-txt').textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`;
    $('match-timer').classList.toggle('low', secs <= 10);
    $('speed-fill').style.width = `${(remaining / durationMs) * 100}%`;
    if (remaining <= 0) {
      clearInterval(game.timerInterval);
      // The server reveals right at 0; if nothing arrives, go and ask.
      scheduleSync(4000);
    }
  };
  tick();
  game.timerInterval = setInterval(tick, 200);
}

function renderBars() {
  const hth = $('hth');
  const board = game.lastBoard;
  const meRow = board.find((p) => p.name === game.myName) || { score: game.myScore };
  $('tb-score').textContent = `${(meRow.score || 0).toLocaleString()} pts`;
  // points only matter against other players
  $('tb-score').classList.toggle('hidden', game.mode === 'solo');
  // Before the first reveal there is no leaderboard yet, so show the opponent
  // at zero rather than hiding their bar for a whole question.
  const oppRow = game.opponent
    ? (board.find((p) => p.name === game.opponent) || { name: game.opponent, score: 0 })
    : null;
  const max = Math.max(meRow.score || 0, oppRow ? oppRow.score : 0, 1);
  const others = board.filter((p) => p.name !== game.myName && (!oppRow || p.name !== oppRow.name)).length;

  let html = `
    <div class="hth-side">
      <div class="r"><span class="ava lumo round lilac"></span><span class="n">${esc(game.myName || 'You')}</span><span class="grow"></span><span class="pts tabnum">${meRow.score || 0} pts</span></div>
      <div class="hth-track"><div class="hth-fill" style="width:${Math.round(((meRow.score || 0) / max) * 100)}%"></div></div>
    </div>`;
  if (oppRow) {
    html += `
    <div class="hth-side them">
      <div class="r"><span class="ava lumo round pink"></span><span class="n">${esc(oppRow.name)}${others ? ` <span class="muted" style="font-weight:500;font-size:12px">+${others} more</span>` : ''}</span><span class="grow"></span><span class="pts tabnum">${oppRow.score} pts</span></div>
      <div class="hth-track"><div class="hth-fill" style="width:${Math.round((oppRow.score / max) * 100)}%"></div></div>
    </div>`;
  }
  hth.className = `hth${oppRow ? '' : ' solo'}`;
  hth.innerHTML = html;
}

function renderTrack(currentIndex) {
  const cells = [];
  for (let i = 0; i < game.total; i++) {
    let cls = '';
    if (i < game.results.length) cls = game.results[i] ? 'me' : 'them';
    else if (i === currentIndex && game.phase === 'question') cls = 'now';
    if (game.marked && game.marked.has(i)) cls += ' flag';
    cells.push(`<div class="q ${cls}">${i + 1}</div>`);
  }
  $('qtrack').innerHTML = cells.join('');
}


/* ================= Test-screen controls ================= */
game.marked = new Set();
game.crossed = new Set();
game.crossOut = false;

function setMarked(on) {
  $('btn-mark').setAttribute('aria-pressed', String(on));
}
$('btn-similar').onclick = () => {
  const q = game.currentQ;
  if (!q) return;
  startPractice({ similar: q.id, count: 5 }, 'More like this');
};

$('btn-mark').onclick = () => {
  const q = game.currentQ;
  if (!q) return;
  if (game.marked.has(q.index)) game.marked.delete(q.index);
  else game.marked.add(q.index);
  setMarked(game.marked.has(q.index));
  renderTrack(game.phase === 'question' ? q.index : -1);
};

// Answer eliminator: the ABC button shows a cross-out control beside each choice.
$('btn-abc').onclick = () => {
  game.crossOut = !game.crossOut;
  $('btn-abc').setAttribute('aria-pressed', String(game.crossOut));
  $('choice-grid').classList.toggle('xo-on', game.crossOut);
};
function toggleCross(i) {
  const row = document.querySelector(`#choice-grid .mrow[data-row="${i}"]`);
  if (!row) return;
  const out = !game.crossed.has(i);
  if (out) game.crossed.add(i); else game.crossed.delete(i);
  row.classList.toggle('out', out);
  const xo = row.querySelector('.xo');
  xo.textContent = out ? 'Undo' : LETTERS[i];
  xo.setAttribute('aria-label', `${out ? 'Restore' : 'Cross out'} choice ${LETTERS[i]}`);
  // crossing out the selected answer clears the selection, as on the real test
  if (out && game.selected === i) {
    game.selected = null;
    row.querySelector('.mchoice').classList.remove('sel');
    $('btn-lock').disabled = true;
  }
}

$('btn-hide-timer').onclick = () => {
  const hide = !$('match-timer').classList.contains('hide-time');
  $('match-timer').classList.toggle('hide-time', hide);
  $('btn-hide-timer').textContent = hide ? 'Show' : 'Hide';
  $('btn-hide-timer').setAttribute('aria-pressed', String(hide));
};

function closeTrack() {
  $('tb-pop').classList.add('hidden');
  $('match-progress').setAttribute('aria-expanded', 'false');
}
$('match-progress').onclick = () => {
  const open = $('tb-pop').classList.contains('hidden');
  $('tb-pop').classList.toggle('hidden', !open);
  $('match-progress').setAttribute('aria-expanded', String(open));
};
$('btn-pop-close').onclick = closeTrack;
document.addEventListener('click', (e) => {
  if ($('tb-pop').classList.contains('hidden')) return;
  if (!e.target.closest('#tb-pop, #match-progress')) closeTrack();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeTrack(); });

$('btn-exit-test').onclick = () => navTo('Home');
$('btn-test-theme').onclick = toggleTheme;

/* ---- floating panels: calculator and reference sheet ----
   Drag the header to move, drag the corner to resize, arrow keys on the header
   nudge it. Position and size are remembered per panel. On phones the panels
   are a fixed bottom sheet (CSS), so none of this applies there. */
const phoneLayout = () => window.matchMedia('(max-width: 900px)').matches;

function makeFloating(panel, minW, minH) {
  const key = `lumo.float.${panel.id}`;
  const grip = panel.querySelector('.float-grip');
  const corner = panel.querySelector('.float-resize');

  const place = (x, y, w, h) => {
    w = Math.min(Math.max(w, minW), innerWidth - 16);
    h = Math.min(Math.max(h, minH), innerHeight - 16);
    x = Math.min(Math.max(x, 8), innerWidth - w - 8);
    y = Math.min(Math.max(y, 8), innerHeight - h - 8);
    Object.assign(panel.style, {
      left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px`, right: 'auto', bottom: 'auto',
    });
  };
  const save = () => {
    const r = panel.getBoundingClientRect();
    try { localStorage.setItem(key, JSON.stringify({ x: r.left, y: r.top, w: r.width, h: r.height })); } catch {}
  };
  // Called after the panel is shown: reapply the saved spot, kept on screen.
  const restore = () => {
    if (phoneLayout()) {
      ['left', 'top', 'width', 'height', 'right', 'bottom'].forEach((k) => (panel.style[k] = ''));
      return;
    }
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(key) || 'null'); } catch {}
    const r = panel.getBoundingClientRect();
    if (saved) place(saved.x, saved.y, saved.w, saved.h);
    else place(r.left, r.top, r.width, r.height);
  };

  const drag = (e, mode) => {
    if (phoneLayout() || e.button > 0) return;
    if (mode === 'move' && e.target.closest('button')) return;
    e.preventDefault();
    const el = e.currentTarget;
    const start = { x: e.clientX, y: e.clientY, r: panel.getBoundingClientRect() };
    panel.classList.add(mode === 'move' ? 'dragging' : 'resizing');
    el.setPointerCapture(e.pointerId);
    const onMove = (ev) => {
      const dx = ev.clientX - start.x, dy = ev.clientY - start.y;
      const { left, top, width, height } = start.r;
      if (mode === 'move') place(left + dx, top + dy, width, height);
      else place(left, top, width + dx, height + dy);
    };
    const onUp = () => {
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', onUp);
      el.removeEventListener('pointercancel', onUp);
      panel.classList.remove('dragging', 'resizing');
      save();
    };
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerup', onUp);
    el.addEventListener('pointercancel', onUp);
  };
  grip.addEventListener('pointerdown', (e) => drag(e, 'move'));
  corner.addEventListener('pointerdown', (e) => drag(e, 'size'));
  grip.addEventListener('keydown', (e) => {
    const step = e.shiftKey ? 48 : 16;
    const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (!d || phoneLayout()) return;
    e.preventDefault();
    const r = panel.getBoundingClientRect();
    place(r.left + d[0], r.top + d[1], r.width, r.height);
    save();
  });
  window.addEventListener('resize', () => { if (!panel.classList.contains('hidden')) restore(); });
  return { restore };
}

const calcFloat = makeFloating($('calc-panel'), 320, 360);
const refFloat = makeFloating($('ref-panel'), 260, 220);

function openRef(open) {
  $('ref-panel').classList.toggle('hidden', !open);
  $('btn-ref').classList.toggle('on', open);
  if (open) refFloat.restore();
}
$('btn-ref').onclick = () => openRef($('ref-panel').classList.contains('hidden'));
$('btn-ref-close').onclick = () => openRef(false);

/* ================= Question tools: highlighter + calculator ================= */
let highlightOn = false;

function setHighlightMode(on) {
  highlightOn = on;
  $('btn-highlight').classList.toggle('on', on);
  $('q-passage').classList.toggle('marking', on);
  $('q-text').classList.toggle('marking', on);
  if (on) toast('Select text in the question to highlight it.');
}

// Wraps the current selection in <mark>, or unwraps if it is already highlighted.
function applyHighlight() {
  if (!highlightOn) return;
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) return;
  const range = sel.getRangeAt(0);
  const host = range.commonAncestorContainer.parentElement;
  if (!host || !host.closest('#q-passage, #q-text')) return;

  const existing = host.closest('mark');
  if (existing) {                        // click inside a highlight removes it
    existing.replaceWith(...existing.childNodes);   // keep any equation pictures inside it
    sel.removeAllRanges();
    return;
  }
  try {
    const mark = document.createElement('mark');
    mark.appendChild(range.extractContents());
    range.insertNode(mark);
    sel.removeAllRanges();
  } catch {
    toast('That selection spans too much to highlight. Try a smaller piece.');
  }
}

document.addEventListener('mouseup', applyHighlight);
$('btn-highlight').onclick = () => setHighlightMode(!highlightOn);

/* ---- calculator ---- */
const calc = { range: 10, expr: '' };

// Desmos is loaded on first use (it is a ~4MB script, so not at page load).
// If it cannot load (offline, blocked, no network), the built-in calculator
// takes over so the tool always works.
const desmos = { state: 'idle', calc: null, key: null };

// The API key comes from the server (DESMOS_API_KEY env var or
// data/desmos_key.txt), so it is never hardcoded in the client source.
async function desmosScriptUrl() {
  if (!desmos.key) {
    try {
      const cfg = await api('config');
      desmos.key = cfg.desmosKey;
      if (cfg.desmosIsDemoKey) {
        console.info('Lumo: using the Desmos demo key. Set DESMOS_API_KEY or data/desmos_key.txt to use your own.');
      }
    } catch {
      return null;
    }
  }
  return desmos.key ? 'ok' : null;
}

function useFallbackCalc(reason) {
  desmos.state = 'failed';
  $('calc-title').textContent = 'Calculator';
  $('desmos-mount').classList.remove('ready');
  $('calc-fallback').classList.remove('hidden');
  $('calc-note').textContent = reason;
  $('calc-note').classList.remove('hidden');
  drawGraph();
}

// Desmos runs in a sandboxed frame (desmos-frame.html): it needs eval, which
// this page's Content Security Policy forbids, and the sandbox keeps it away
// from the app and the player's sign-in.
async function loadDesmos() {
  if (desmos.state === 'loading' || desmos.state === 'ready') return;
  desmos.state = 'loading';
  $('calc-note').textContent = 'Loading Desmos…';
  $('calc-note').classList.remove('hidden');

  const url = await desmosScriptUrl();
  if (!url) return useFallbackCalc('Could not reach the server for the Desmos key; using the built-in calculator.');

  const frame = document.createElement('iframe');
  frame.className = 'desmos-frame';
  frame.title = 'Desmos graphing calculator';
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.src = `desmos-frame.html#key=${encodeURIComponent(desmos.key)}`;
  const timer = setTimeout(() => {
    if (desmos.state !== 'ready') useFallbackCalc('Desmos took too long to load, so this is the built-in calculator.');
  }, 12000);
  window.addEventListener('message', function onMsg(e) {
    if (e.source !== frame.contentWindow || !e.data || !e.data.lumoDesmos) return;
    window.removeEventListener('message', onMsg);
    clearTimeout(timer);
    if (e.data.lumoDesmos !== 'ready') return useFallbackCalc('No connection to Desmos, so this is the built-in calculator.');
    desmos.state = 'ready';
    $('calc-title').textContent = 'Desmos';
    $('desmos-mount').classList.add('ready');
    $('calc-fallback').classList.add('hidden');
    $('calc-note').classList.add('hidden');
  });
  $('desmos-mount').appendChild(frame);
}

function openCalc(open) {
  $('calc-panel').classList.toggle('hidden', !open);
  $('btn-calc').classList.toggle('on', open);
  if (!open) return;
  calcFloat.restore();
  if (desmos.state === 'idle') loadDesmos();
  else if (desmos.state === 'failed') { $('calc-input').focus(); drawGraph(); }
}
$('btn-calc').onclick = () => openCalc($('calc-panel').classList.contains('hidden'));
$('btn-calc-close').onclick = () => openCalc(false);

function runCalc() {
  const raw = $('calc-input').value.trim();
  calc.expr = raw;
  const out = $('calc-out');
  if (!raw) {
    out.textContent = 'Type an expression. Use x to graph it.';
    out.className = 'calc-out';
    drawGraph();
    return;
  }
  try {
    const { fn, usesX } = LumoCalc.compile(raw);
    if (usesX) {
      out.textContent = `y = ${raw.replace(/^\s*y\s*=/i, '').trim()}  ·  graphed below`;
      out.className = 'calc-out';
    } else {
      const v = fn(0);
      out.textContent = Number.isFinite(v)
        ? String(Math.round(v * 1e10) / 1e10)
        : 'undefined';
      out.className = 'calc-out val';
    }
  } catch (e) {
    out.textContent = e.message;
    out.className = 'calc-out err';
  }
  drawGraph();
}
$('calc-input').addEventListener('input', runCalc);

function drawGraph() {
  const cv = $('calc-graph');
  const ctx = cv.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth || 300, h = 200;
  if (cv.width !== w * dpr) { cv.width = w * dpr; cv.height = h * dpr; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const R = calc.range;
  const sx = (x) => ((x + R) / (2 * R)) * w;
  const sy = (y) => h - ((y + R) / (2 * R)) * h;

  // grid
  ctx.strokeStyle = '#EEF2F6';
  ctx.lineWidth = 1;
  const step = R <= 5 ? 1 : R <= 20 ? 5 : 10;
  for (let g = -R; g <= R; g += step) {
    ctx.beginPath(); ctx.moveTo(sx(g), 0); ctx.lineTo(sx(g), h); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, sy(g)); ctx.lineTo(w, sy(g)); ctx.stroke();
  }
  // axes
  ctx.strokeStyle = '#CBD5E1';
  ctx.lineWidth = 1.2;
  ctx.beginPath(); ctx.moveTo(0, sy(0)); ctx.lineTo(w, sy(0)); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(sx(0), 0); ctx.lineTo(sx(0), h); ctx.stroke();

  $('calc-range').textContent = `x: −${R} to ${R}`;
  if (!calc.expr) return;

  let f;
  try {
    const c = LumoCalc.compile(calc.expr);
    if (!c.usesX) return;
    f = c.fn;
  } catch { return; }

  ctx.strokeStyle = '#6D28D9';
  ctx.lineWidth = 2;
  ctx.beginPath();
  let drawing = false;
  for (let px = 0; px <= w; px++) {
    const x = (px / w) * 2 * R - R;
    let y;
    try { y = f(x); } catch { y = NaN; }
    if (!Number.isFinite(y) || Math.abs(y) > R * 6) { drawing = false; continue; }
    const py = sy(y);
    if (!drawing) { ctx.moveTo(px, py); drawing = true; }
    else ctx.lineTo(px, py);
  }
  ctx.stroke();
}

$('calc-zoom-in').onclick = () => { calc.range = Math.max(1, calc.range / 2); drawGraph(); };
$('calc-zoom-out').onclick = () => { calc.range = Math.min(1000, calc.range * 2); drawGraph(); };
window.addEventListener('resize', () => { if (!$('calc-panel').classList.contains('hidden')) drawGraph(); });

/* ================= Reveal ================= */
function onReveal(data) {
  clearTimeout(syncTimer);
  game.phase = 'reveal';
  // The server says who we are; trust that over whatever name we joined with.
  if (data.you && data.you.name) game.myName = data.you.name;
  clearInterval(game.timerInterval);
  const q = game.currentQ;
  const spr = data.type === 'spr';
  const answered = game.answered && (spr ? !!game.response : game.selected !== null);
  const mine = answered ? (spr ? game.response : game.selected) : null;
  const own = data.you || data.perPlayer[game.myName];
  const correct = spr ? !!(own && own.correct) : mine === data.correctIndex;
  const rightLabel = spr ? String(data.correctAnswer).replace(/-/g, '−') : LETTERS[data.correctIndex];
  if (spr) {
    $('spr-input').disabled = true;
    $('spr-input').classList.add(correct ? 'correct' : 'wrong');
  }

  document.querySelectorAll('#choice-grid .mchoice').forEach((b) => {
    const i = parseInt(b.dataset.i, 10);
    b.disabled = true;
    if (i === data.correctIndex) b.classList.add('correct');
    else if (i === mine) b.classList.add('wrong');
  });

  $('match-actions').classList.add('hidden');
  $('reveal-actions').classList.remove('hidden');
  document.querySelectorAll('#choice-grid .xo').forEach((b) => (b.disabled = true));
  const card = $('reveal-card');
  card.classList.remove('hidden');
  const title = $('reveal-title');
  if (mine === null) { title.innerHTML = `${icon('planner', 16, 2)} Time's up. No answer`; title.className = 't bad'; }
  else if (correct) { title.textContent = 'Correct'; title.className = 't good'; }
  else { title.textContent = `Not quite. The answer was ${rightLabel}`; title.className = 't bad'; }
  $('reveal-ex').classList.remove('rich');
  $('reveal-ex').textContent = data.explanation;
  if (data.explanationRich) window.Rich.render($('reveal-ex'), data.explanationRich);
  // Practice only: spin up a short set built from this question's skill.
  $('reveal-more').classList.toggle('hidden', game.mode !== 'solo' || !q.id);
  const players = data.leaderboard.length;
  $('reveal-counts').innerHTML = spr
    ? (players > 1 ? `<span class="count-pill correct">${data.correctCount} of ${players} got it</span>` : '')
    : data.counts
      .map((n, i) => `<span class="count-pill ${i === data.correctIndex ? 'correct' : ''}">${LETTERS[i]}: ${n}</span>`)
      .join('');

  game.results.push(correct);
  game.lastBoard = data.leaderboard;
  const meRow = data.leaderboard.find((p) => p.name === game.myName);
  if (meRow) game.myScore = meRow.score;
  renderBars();
  renderTrack(-1);

  // ---- stats, mistake log, domain mastery ----
  profile.attempted += 1;
  // Remember it so later sets (duels included) serve something new.
  if (q.id) {
    profile.seen = profile.seen.filter((id) => id !== q.id).concat(q.id).slice(-3000);
  }
  if (correct) { profile.correct += 1; profile.solved[q.section] = (profile.solved[q.section] || 0) + 1; }
  else profile.errors += 1;
  if (meRow) profile.bestStreak = Math.max(profile.bestStreak, meRow.streak || 0);

  const ds = profile.domainStats[q.domain] || { correct: 0, total: 0 };
  ds.total += 1;
  if (correct) ds.correct += 1;
  profile.domainStats[q.domain] = ds;

  if (game.reviewing) {
    profile.retryTotal += 1;
    if (correct) profile.retryCorrect += 1;
  }

  if (q.id) {
    const idx = profile.mistakes.findIndex((m) => m.id === q.id);
    if (correct) {
      // Answering it right retires it from the review list.
      if (idx !== -1) profile.mistakes.splice(idx, 1);
    } else {
      const entry = {
        id: q.id, question: q.question, passage: q.passage || null, choices: q.choices,
        type: spr ? 'spr' : 'mcq', correctAnswer: spr ? data.correctAnswer : null,
        domain: q.domain, skill: q.skill, difficulty: q.difficulty, hasRich: !!q.rich, richEx: data.explanationRich || null,
        mine, correctIndex: data.correctIndex, explanation: data.explanation, when: Date.now(),
      };
      if (idx !== -1) profile.mistakes[idx] = entry;
      else profile.mistakes.unshift(entry);
      profile.mistakes = profile.mistakes.slice(0, 60);
    }
  }
  saveProfile();

  const nextBtn = $('btn-next');
  const note = $('reveal-note');
  if (game.mode === 'duel') {
    nextBtn.classList.add('hidden');
    let secs = data.autoAdvanceSecs || 7;
    note.textContent = data.isLast ? `Results in ${secs}s…` : `Next question in ${secs}s…`;
    const iv = setInterval(() => {
      secs -= 1;
      if (secs <= 0 || game.phase !== 'reveal') return clearInterval(iv);
      note.textContent = data.isLast ? `Results in ${secs}s…` : `Next question in ${secs}s…`;
    }, 1000);
  } else if (game.isHost) {
    nextBtn.textContent = data.isLast ? 'See results' : 'Next question';
    nextBtn.classList.remove('hidden');
    note.textContent = '';
  } else {
    nextBtn.classList.add('hidden');
    note.textContent = 'Waiting for the host…';
  }
  setKbdTip(nextBtn.classList.contains('hidden') ? '' : 'next');
}

$('btn-next').onclick = () => api('next');

/* ================= Keyboard shortcuts =================
   On the question screen: 1-4 (or A-D) pick an answer, Enter submits, and
   Enter again moves on when there's a Next button. Nothing fires while the
   player is typing somewhere or a dialog is open. */
const KEY_CHOICE = { 1: 0, 2: 1, 3: 2, 4: 3, a: 0, b: 1, c: 2, d: 3 };
function setKbdTip(kind) {
  const tip = $('kbd-tip');
  if (!tip) return;
  tip.innerHTML = {
    mcq: 'Tip: press <kbd>1</kbd><kbd>2</kbd><kbd>3</kbd><kbd>4</kbd> to pick an answer, then <kbd>Enter</kbd> to submit',
    spr: 'Tip: press <kbd>Enter</kbd> to submit your answer',
    next: 'Tip: press <kbd>Enter</kbd> for the next question',
  }[kind] || '';
}
document.addEventListener('keydown', (e) => {
  if (!$('v-match').classList.contains('active') || e.metaKey || e.ctrlKey || e.altKey) return;
  if (document.querySelector('.overlay:not(.hidden)')) return;
  const t = e.target;
  if (t.closest && t.closest('input, textarea, select, [contenteditable="true"], .float-panel, .tb-pop')) return;
  const q = game.currentQ;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (key in KEY_CHOICE && game.phase === 'question' && !game.answered && q && q.type !== 'spr') {
    const btn = document.querySelector(`#choice-grid .mchoice[data-i="${KEY_CHOICE[key]}"]`);
    if (btn) { e.preventDefault(); btn.click(); btn.focus(); }
    return;
  }
  if (key !== 'Enter') return;
  // Leave Enter alone on other focused controls (Mark for Review, tools, and so on).
  if (t !== document.body && !(t.closest && t.closest('#choice-grid, #btn-lock, #btn-next, .tb-body'))) return;
  if (t.closest && t.closest('.tb-body') && t.tagName === 'BUTTON' && !t.closest('#choice-grid')) return;
  if (game.phase === 'question' && !$('btn-lock').disabled && !$('btn-lock').classList.contains('hidden')) {
    e.preventDefault();
    $('btn-lock').click();
  } else if (game.phase === 'reveal' && !$('btn-next').classList.contains('hidden')) {
    e.preventDefault();
    $('btn-next').click();
  }
});

/* ================= Report a question ================= */
function openReport() {
  const q = game.currentQ;
  if (!q || !q.id) return;
  $('report-form').reset();
  $('report-error').classList.add('hidden');
  $('btn-report-send').disabled = false;
  $('report-overlay').classList.remove('hidden');
  const first = document.querySelector('#report-form input[name="report-reason"]');
  if (first) first.focus();
}
function closeReport() {
  $('report-overlay').classList.add('hidden');
  $('btn-report').focus();
}
$('btn-report').onclick = openReport;
$('btn-report-cancel').onclick = closeReport;
$('report-overlay').addEventListener('keydown', (e) => { if (e.key === 'Escape') closeReport(); });
$('report-overlay').addEventListener('click', (e) => { if (e.target === $('report-overlay')) closeReport(); });
$('report-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const q = game.currentQ;
  if (!q || !q.id) return closeReport();
  const reason = (document.querySelector('#report-form input[name="report-reason"]:checked') || {}).value;
  $('btn-report-send').disabled = true;
  let res;
  try {
    res = await api('report', {
      questionId: q.id, reason, note: $('report-note').value.trim(),
      playerKey: profile.playerKey, name: profile.name,
    });
  } catch (err) {
    res = { error: 'Can\u2019t reach the server. Try again in a moment.' };
  }
  $('btn-report-send').disabled = false;
  if (!res.ok) {
    $('report-error').textContent = res.error || 'That didn\u2019t send. Try again.';
    $('report-error').classList.remove('hidden');
    return;
  }
  (game.reported = game.reported || new Set()).add(q.id);
  $('btn-report').disabled = true;
  $('btn-report').lastChild.textContent = ' Reported';
  closeReport();
  toast('Thanks! Your report was sent.');
});

/* ================= Game over ================= */
function onGameOver(data) {
  game.phase = 'over';
  if (data.you && data.you.name) game.myName = data.you.name;
  const board = data.leaderboard;
  const meRow = board.find((p) => p.name === game.myName) || { score: 0, correct: 0 };
  const myRank = board.indexOf(board.find((p) => p.name === game.myName)) + 1;
  const secs = Math.round((Date.now() - game.startedAt) / 1000);

  // profile updates
  profile.points += meRow.score || 0;
  profile.lastPlayed = Date.now();
  profile.sessions.unshift({
    qs: data.total, correct: meRow.correct || 0, secs, when: Date.now(),
    section: game.section, bestStreak: profile.bestStreak,
  });
  profile.sessions = profile.sessions.slice(0, 12);

  let sub = `${meRow.correct || 0}/${data.total} correct · ${fmtDur(secs)}`;
  if (game.mode === 'team' && data.teamScores) {
    const mineRow = board.find((p) => p.name === game.myName);
    const myTeam = mineRow && mineRow.team;
    const us = data.teamScores.find((t) => t.team === myTeam);
    const them = data.teamScores.find((t) => t.team !== myTeam);
    const won = us && them && us.score > them.score;
    const tie = us && them && us.score === them.score;
    const rivals = board.filter((p) => p.team && p.team !== myTeam);
    const rivalElo = rivals.length ? rivals.reduce((t, p) => t + (p.elo || 1200), 0) / rivals.length : 1200;
    const delta = game.ranked
      ? takeRating(data, () => applyElo(game.difficulty, rivalElo, won ? 1 : tie ? 0.5 : 0)) : 0;
    if (won) profile.wins += 1; else if (!tie) profile.losses += 1;
    $('result-hero').textContent = won ? 'Team victory' : tie ? 'Team tie' : 'Team defeat';
    sub = `Team ${myTeam} ${us ? us.score.toLocaleString() : 0}, Team ${them ? them.team : ''} ${them ? them.score.toLocaleString() : 0}`
      + ` · you scored ${(meRow.score || 0).toLocaleString()} · ${delta >= 0 ? '+' : ''}${delta} ELO`;
  } else if (game.mode === 'duel' && game.opponent && game.ranked) {
    const opp = board.find((p) => p.name === game.opponent) || { score: 0 };
    const won = (meRow.score || 0) > opp.score;
    const tie = (meRow.score || 0) === opp.score;
    const delta = takeRating(data, () => applyElo(game.difficulty, opp.elo, won ? 1 : tie ? 0.5 : 0));
    if (won) profile.wins += 1; else if (!tie) profile.losses += 1;
    $('result-hero').textContent = won ? 'Victory' : tie ? 'Tie game' : 'Defeat';
    sub += ` · ${delta >= 0 ? '+' : ''}${delta} ${DIFF_LABEL[game.difficulty] || ''} ELO → ${myElo(game.difficulty).toLocaleString()}`;
  } else if (game.label === 'Practice test') {
    const acc = data.total ? (meRow.correct || 0) / data.total : 0;
    const est = Math.round((400 + acc * 1200) / 10) * 10;
    $('result-hero').textContent = `Estimated score ${est.toLocaleString()}`;
    sub += ' · rough estimate from 20 questions, not an official score';
  } else {
    $('result-hero').textContent = game.mode === 'solo' ? 'Session complete'
      : myRank === 1 ? 'You win' : `You placed ${ordinal(myRank)}`;
  }
  const logged = logGame(data, meRow, $('result-hero').textContent, sub);
  saveProfile();
  $('result-sub').textContent = sub;
  // Push fresh totals to any class this player is a student in.
  if (typeof reportToClasses === 'function') {
    const done = (typeof activeAssignment !== 'undefined' && activeAssignment
      && game.label === 'Assignment') ? activeAssignment.id : '';
    reportToClasses(done);
    if (done) activeAssignment = null;
  }

  $('result-rows').innerHTML = board.map((p, i) => `
    <div class="result-row ${p.name === game.myName ? 'me' : ''}">
      <span class="rank">${i + 1}</span>
      <span class="grow">${esc(p.name)}${botTag(p)} <span class="detail">· ${p.correct}/${data.total} correct</span></span>
      <span class="sc tabnum">${p.score}</span>
    </div>`).join('');

  const myBd = data.breakdowns[game.myName] || {};
  const rows = Object.entries(myBd);
  $('result-bd').innerHTML = rows.length ? rows.map(([domain, r]) => {
    const pct = Math.round((r.correct / r.total) * 100);
    return `<div class="bd-row">
      <span class="lbl">${esc(domain)}</span>
      <span class="track"><span class="fill" style="width:${pct}%;background:var(--purple)"></span></span>
      <span class="val">${r.correct}/${r.total}</span>
    </div>`;
  }).join('') : '<span class="muted" style="font-size:13px">No answers recorded.</span>';

  $('result-review-block').classList.toggle('hidden', !logged);
  if (logged) renderReview('result', logged);
  // Right under the score: a way straight to the questions you missed.
  const jump = $('btn-jump-review');
  const missedCount = logged ? logged.answers.filter((a) => !a || !a.correct).length : 0;
  jump.classList.toggle('hidden', !logged);
  jump.textContent = missedCount
    ? `Review the ${missedCount} question${missedCount === 1 ? '' : 's'} you missed`
    : `Go over all ${logged ? logged.questions.length : 0} questions`;
  $('btn-play-again').classList.toggle('hidden', !(game.mode === 'party' && game.isHost) && game.mode !== 'solo');
  switchView('v-results');
  bindNavButtons();
}

/* ================= Question review & game history =================
   Game over carries every question with its answer and your own answer.
   The results screen shows it, and it's kept in profile.matchLog (saved to the
   account like the rest of the profile) so players can go back through it. */
const LOG_MAX = 15;            // games kept
const LOG_BYTES = 150000;      // and never more than this much of the profile

function gameKindLabel() {
  if (game.mode === 'duel') return game.ranked ? `Ranked duel · ${DIFF_LABEL[game.difficulty] || ''}`.replace(/ · $/, '') : 'Duel';
  if (game.mode === 'team') return '2v2';
  if (game.mode === 'party') return 'Party';
  return game.label || 'Practice';
}

function logGame(data, meRow, hero, sub) {
  const questions = data.review || [];
  const answers = (data.you && data.you.answers) || [];
  // One-question retries aren't worth a history entry.
  if (questions.length < 3 || answers.length !== questions.length) return null;
  const entry = {
    id: `g${Date.now().toString(36)}`, when: Date.now(), kind: gameKindLabel(),
    hero, sub, score: meRow.score || 0, correct: meRow.correct || 0, total: data.total,
    questions, answers,
  };
  // A reconnect can deliver the same results twice; keep one copy.
  const prev = profile.matchLog[0];
  const same = prev && Date.now() - prev.when < 600000
    && prev.questions.map((q) => q.id).join() === questions.map((q) => q.id).join();
  profile.matchLog = [entry, ...profile.matchLog.slice(same ? 1 : 0)].slice(0, LOG_MAX);
  while (profile.matchLog.length > 1 && JSON.stringify(profile.matchLog).length > LOG_BYTES) {
    profile.matchLog.pop();
  }
  return entry;
}

function answeredAt(a) {
  return !!a && (a.choice !== null && a.choice !== undefined
    || (a.response !== null && a.response !== undefined && a.response !== ''));
}
function reviewState(a) {
  if (!answeredAt(a)) return 'skip';
  return a.correct ? 'ok' : 'miss';
}
function prettyNum(v) { return String(v).replace(/-/g, '\u2212'); }

const RV_MARK = {
  ok: '<svg class="ic" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  miss: '<svg class="ic" viewBox="0 0 24 24"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></svg>',
  skip: '<svg class="ic" viewBox="0 0 24 24"><path d="M6.5 12h11"/></svg>',
};
const RV_LABEL = { ok: 'Correct', miss: 'Missed', skip: 'No answer' };

function reviewCard(q, a, i, open) {
  const st = reviewState(a);
  const spr = q.type === 'spr';
  // Figures render as images, which can never run anything.
  const fig = typeof q.figure === 'string' && q.figure.startsWith('<svg')
    ? `<img class="rv-fig" alt="Figure for question ${i + 1}" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(q.figure)}">` : '';
  const mineIdx = a && a.choice !== null && a.choice !== undefined ? a.choice : -1;
  const body = spr ? `
      <div class="answers">
        <span class="ans-chip ${st === 'ok' ? 'right' : 'mine'}">You: ${answeredAt(a) ? esc(prettyNum(a.response)) : 'no answer'}</span>
        ${st === 'ok' ? '' : `<span class="ans-chip right">Correct: ${esc(prettyNum(q.correctAnswer))}</span>`}
      </div>` : `
      <div class="rv-choices">
        ${(q.choices || []).map((c, ci) => {
          const cls = ci === q.correctIndex ? 'right' : ci === mineIdx ? 'mine' : '';
          const note = ci === q.correctIndex ? (ci === mineIdx ? 'Your answer · correct' : 'Correct answer')
            : ci === mineIdx ? 'Your answer' : '';
          return `<div class="rv-choice ${cls}"><span class="key">${LETTERS[ci]}</span><span class="val" data-rich="choice:${ci}" data-qid="${esc(q.id)}">${esc(c)}</span>${note ? `<span class="rv-pick">${note}</span>` : ''}</div>`;
        }).join('')}
      </div>`;
  const short = q.question.length > 110 ? `${q.question.slice(0, 110)}…` : q.question;
  return `<div class="rv-item ${st}">
    <button class="rv-head" aria-expanded="${open}" data-rv="${i}">
      <span class="rv-mark">${RV_MARK[st]}</span>
      <span class="rv-title"><span class="rv-num">Question ${i + 1} · ${esc(q.domain)} · ${esc(q.difficulty)}</span><span class="rv-q">${esc(short)}</span></span>
      <span class="rv-tag">${RV_LABEL[st]}${a && a.points ? ` · +${a.points}` : ''}</span>
      <svg class="ic rv-chev" viewBox="0 0 24 24"><path d="M7 10l5 5 5-5"/></svg>
    </button>
    <div class="rv-body rv-detail"${open ? '' : ' hidden'}>
      <div class="top"><span class="kicker">${esc(q.domain)} · ${esc(q.difficulty)}</span><span class="tag-subject">${esc(q.skill)}</span></div>
      ${q.passage ? `<div class="rv-passage" data-rich="passage" data-qid="${esc(q.id)}">${esc(q.passage)}</div>` : ''}
      ${fig}
      <div class="qt" data-rich="question" data-qid="${esc(q.id)}">${esc(q.question)}</div>
      ${body}
      <div class="why" data-rich="explanation" data-qid="${esc(q.id)}">${esc(q.explanation)}</div>
      <div class="acts"><button class="btn-soft" data-rv-similar="${esc(q.id)}">Practice similar</button></div>
    </div>
  </div>`;
}

// prefix is 'result' or 'history': the ids of that screen's filter and list.
function renderReview(prefix, entry, filter) {
  const qs = entry.questions;
  const states = qs.map((q, i) => reviewState(entry.answers[i]));
  const missed = states.filter((st) => st !== 'ok').length;
  if (!filter) filter = missed ? 'missed' : 'all';
  const seg = $(`${prefix}-rv-filter`);
  seg.innerHTML = `<button class="seg-btn ${filter === 'missed' ? 'active' : ''}" data-f="missed">Missed (${missed})</button>`
    + `<button class="seg-btn ${filter === 'all' ? 'active' : ''}" data-f="all">All (${qs.length})</button>`;
  seg.querySelectorAll('[data-f]').forEach((b) => { b.onclick = () => renderReview(prefix, entry, b.dataset.f); });

  const list = $(`${prefix}-review`);
  const shown = qs.map((q, i) => i).filter((i) => filter === 'all' || states[i] !== 'ok');
  list.innerHTML = shown.length
    ? shown.map((i) => reviewCard(qs[i], entry.answers[i], i, states[i] !== 'ok')).join('')
    : '<div class="empty-note small">You got every question right. Nothing to go over!</div>';
  window.Rich.hydrate(list, (id) => (qs.find((q) => q.id === id) || {}).rich);
  list.querySelectorAll('.rv-head').forEach((b) => {
    b.onclick = () => {
      const open = b.getAttribute('aria-expanded') !== 'true';
      b.setAttribute('aria-expanded', String(open));
      b.nextElementSibling.hidden = !open;
    };
  });
  list.querySelectorAll('[data-rv-similar]').forEach((b) => {
    b.onclick = () => {
      if (prefix === 'result') teardownGame();
      startPractice({ similar: b.dataset.rvSimilar, count: 5 }, 'More like this');
    };
  });
}

function renderHistory() {
  $('history-detail').classList.add('hidden');
  const list = $('history-list');
  list.classList.remove('hidden');
  const log = profile.matchLog;
  if (!log.length) {
    list.innerHTML = `<div class="empty-note">
      <span class="lumo"><span class="dot"></span></span>
      <span class="t">No games yet</span>
      <span class="d">Every duel, 2v2, party, and practice set you finish shows up here, with each question, your answer, and the explanation.</span>
      <button class="btn btn-primary" style="font-size:13px;padding:9px 18px" data-nav="Play">Play a duel</button>
    </div>`;
    bindNavButtons();
    return;
  }
  list.innerHTML = log.map((g) => {
    const missed = g.questions.length - g.answers.filter((a) => a && a.correct).length;
    return `<button class="hist-row" data-game="${esc(g.id)}">
      <span class="hist-main">
        <span class="hist-kind">${esc(g.kind)} · ${esc(timeAgo(g.when))}</span>
        <span class="hist-hero">${esc(g.hero)}</span>
      </span>
      <span class="hist-stats">
        <span class="hist-score tabnum">${g.correct}/${g.total}</span>
        <span class="hist-miss">${missed ? `${missed} to review` : 'All correct'}</span>
      </span>
      <svg class="ic hist-go" viewBox="0 0 24 24"><path d="M10 7l5 5-5 5"/></svg>
    </button>`;
  }).join('');
  list.querySelectorAll('[data-game]').forEach((b) => { b.onclick = () => openHistoryGame(b.dataset.game); });
}

function openHistoryGame(id) {
  const g = profile.matchLog.find((x) => x.id === id);
  if (!g) return renderHistory();
  $('history-list').classList.add('hidden');
  $('history-detail').classList.remove('hidden');
  $('hist-kind').textContent = `${g.kind} · ${new Date(g.when).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`;
  $('hist-hero').textContent = g.hero;
  $('hist-sub').textContent = g.sub;
  renderReview('history', g);
  window.scrollTo(0, 0);
}
$('btn-history-back').onclick = renderHistory;

$('btn-jump-review').onclick = () => {
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  $('result-review-block').scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'start' });
  const first = document.querySelector('#result-review .rv-head');
  if (first) first.focus({ preventScroll: true });
};

$('btn-play-again').onclick = async () => {
  if (game.mode === 'solo') {
    const section = game.section;
    teardownGame();
    startSolo(section);
  } else {
    await api('play_again');
  }
};
$('btn-back-play').onclick = () => { teardownGame(); navTo('Play'); };

/* ================= Home ================= */
function renderHome() {
  const h = new Date().getHours();
  $('greet-word').textContent = h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  $('greet-name').textContent = profile.name || 'friend';
  $('stat-streak').textContent = profile.dayStreak;
  $('stat-points').textContent = profile.points.toLocaleString();
  $('an-attempted').textContent = profile.attempted.toLocaleString();
  $('an-accuracy').textContent = profile.attempted ? `${Math.round((profile.correct / profile.attempted) * 100)}%` : 'None yet';
  $('an-sessions').textContent = profile.sessions.length;
  $('an-errors').textContent = profile.errors;

  api('bank').then((res) => {
    if (res && res.total) {
      $('home-bank-line').textContent = `${res.total.toLocaleString()} questions across all 8 SAT domains.`;
    }
  }).catch(() => {});

  const today = new Date();
  $('plan-sub').textContent = `Today · ${today.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' })}`;

  // Home shows the first few tasks of the same weekly plan the Planner owns, so
  // checking one off here is the same action as checking it off there.
  if (!profile.plan || profile.plan.week !== weekKey()) buildPlan();
  const tasks = profile.plan.tasks.slice(0, 3);
  $('plan-tasks').innerHTML = tasks.map((t) => `
    <div class="task">
      <button class="chk" data-home-check="${t.id}" style="${t.done ? 'background:var(--purple);border-color:var(--purple)' : ''}" aria-label="Mark ${esc(t.label)} done">${t.done ? icon('play', 11, 3) : ''}</button>
      <div class="task-main">
        <div class="task-title">
          <span class="name" style="${t.done ? 'color:var(--slate-5);text-decoration:line-through' : ''}">${esc(t.label)}</span>
          ${t.section === 'review' && !profile.mistakes.length ? '<span class="tag tag-overdue">nothing to review</span>' : ''}
        </div>
        <div class="task-meta">
          <span class="tag-subject">${t.domain ? esc(t.domain) : (t.section === 'review' ? 'Mistakes' : 'Mixed')}</span>
          <span class="time">${icon('planner', 13, 2)}${t.count} questions</span>
        </div>
      </div>
      <button class="btn-soft" data-home-start="${t.id}">Start ${icon('play', 12, 2.2)}</button>
    </div>`).join('');

  document.querySelectorAll('[data-home-check]').forEach((b) => {
    b.onclick = () => {
      const t = profile.plan.tasks.find((x) => x.id === b.dataset.homeCheck);
      t.done = !t.done;
      saveProfile();
      renderHome();
      refreshPlannerBadge();
    };
  });
  document.querySelectorAll('[data-home-start]').forEach((b) => {
    b.onclick = () => startPlanTask(b.dataset.homeStart);
  });

  bindSoloButtons();
  renderExamCountdown();
}

/* ================= SAT test date =================
   Official SAT dates from College Board (satsuite.collegeboard.org/sat/dates-deadlines,
   checked October 2026). The 2027-28 dates are College Board's anticipated dates;
   update this list when new ones are announced. Students can pick only these, and
   only up to six months ahead. */
const SAT_DATES = [
  '2026-10-03', '2026-11-07', '2026-12-05', '2027-03-06', '2027-05-01', '2027-06-05',
  '2027-08-28', '2027-09-18', '2027-10-09', '2027-11-06', '2027-12-04',
  '2028-03-04', '2028-05-06', '2028-06-03',
];
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
function sixMonthsOut() {
  const now = new Date();
  const end = new Date(now.getFullYear(), now.getMonth() + 6, 1);
  // Same day of the month, or the month's last day (Aug 31 -> Feb 28).
  const last = new Date(end.getFullYear(), end.getMonth() + 1, 0).getDate();
  end.setDate(Math.min(now.getDate(), last));
  return isoDay(end);
}
function pickableSatDates() {
  const today = isoDay(new Date()), limit = sixMonthsOut();
  return SAT_DATES.filter((d) => d >= today && d <= limit);
}
// The date the countdown uses: the student's pick while it's still ahead,
// otherwise the next official date.
function currentTestDate() {
  const today = isoDay(new Date());
  if (SAT_DATES.includes(profile.testDate) && profile.testDate >= today) return profile.testDate;
  return SAT_DATES.find((d) => d >= today) || '';
}
const longDate = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString('en-US',
  { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });

function renderExamCountdown(numsId = 'exam-nums', dateId = 'exam-date') {
  const date = currentTestDate();
  if (!date) {
    $(numsId).innerHTML = '<span class="u">No upcoming SAT dates are listed yet.</span>';
    $(dateId).textContent = '';
    return;
  }
  const target = new Date(date + 'T08:00:00');
  const diff = Math.max(0, target - Date.now());
  const days = Math.floor(diff / 86400000);
  const hrs = Math.floor((diff % 86400000) / 3600000);
  const min = Math.floor((diff % 3600000) / 60000);
  $(numsId).innerHTML = `
    <span class="grp"><span class="n tabnum">${days}</span><span class="u">days</span></span>
    <span class="grp"><span class="n tabnum">${String(hrs).padStart(2, '0')}</span><span class="u">hrs</span></span>
    <span class="grp"><span class="n tabnum">${String(min).padStart(2, '0')}</span><span class="u">min</span></span>`;
  $(dateId).textContent = target.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' });
}

let dateOpener = null;
function switchTestDate(e) {
  dateOpener = (e && e.currentTarget) || document.activeElement;
  const options = pickableSatDates();
  const chosen = currentTestDate();
  const today = isoDay(new Date());
  $('date-options').innerHTML = options.map((d) => {
    const days = Math.round((new Date(`${d}T12:00:00`) - new Date(`${today}T12:00:00`)) / 86400000);
    const when = days === 0 ? 'today' : days === 1 ? 'tomorrow' : `in ${days} days`;
    return `<label><input type="radio" name="sat-date" value="${d}" ${d === chosen ? 'checked' : ''}>
      <span class="date-opt"><span>${esc(longDate(d))}</span><span class="date-when">${when}</span></span></label>`;
  }).join('');
  if (options.length && !options.includes(chosen)) $('date-options').querySelector('input').checked = true;
  $('btn-date-save').disabled = !options.length;
  $('date-overlay').classList.remove('hidden');
  const first = $('date-options').querySelector('input:checked') || $('btn-date-cancel');
  first.focus();
}
function closeTestDate() {
  $('date-overlay').classList.add('hidden');
  if (dateOpener && dateOpener.focus) dateOpener.focus();
}
$('btn-date-cancel').onclick = closeTestDate;
$('date-overlay').addEventListener('keydown', (e) => { if (e.key === 'Escape') closeTestDate(); });
$('date-overlay').addEventListener('click', (e) => { if (e.target === $('date-overlay')) closeTestDate(); });
$('date-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const picked = (document.querySelector('#date-options input:checked') || {}).value;
  // Only an official date inside the window is ever saved.
  if (!picked || !pickableSatDates().includes(picked)) return closeTestDate();
  profile.testDate = picked;
  saveProfile();
  renderExamCountdown();
  if ($('v-planner').classList.contains('active')) renderExamCountdown('planner-exam-nums', 'planner-exam-date');
  closeTestDate();
  toast(`Test date set to ${longDate(picked)}.`);
});

$('btn-switch-date').onclick = (e) => { e.preventDefault(); switchTestDate(e); };
$('btn-review-errors').onclick = () => {
  const ids = profile.mistakes.slice(0, 10).map((m) => m.id);
  if (ids.length) return startPractice({ ids, count: ids.length }, 'Review');
  navTo('Saved & Mistakes');
};


/* ================= Rush ================= */
let bankStats = { math: 32, rw: 32 };
async function renderRush() {
  try {
    const res = await api('stats');
    if (res.bank) bankStats = res.bank;
  } catch {}
  const rwSolved = Math.min(profile.solved.rw || 0, bankStats.rw);
  const mathSolved = Math.min(profile.solved.math || 0, bankStats.math);
  $('rw-solved').textContent = `${rwSolved} of ${bankStats.rw} solved`;
  $('math-solved').textContent = `${mathSolved} of ${bankStats.math} solved`;
  const rwPct = Math.round((rwSolved / bankStats.rw) * 100);
  const mathPct = Math.round((mathSolved / bankStats.math) * 100);
  $('rw-pct').textContent = `${rwPct}%`;
  $('math-pct').textContent = `${mathPct}%`;
  $('rw-fill').style.width = `${rwPct}%`;
  $('math-fill').style.width = `${mathPct}%`;

  const list = $('session-list');
  if (!profile.sessions.length) {
    list.innerHTML = `<div class="session-row"><div class="body"><span class="cnt">No sessions yet</span><span class="ago" style="font-size:13px">Hit Continue on a subject above to play your first rush.</span></div></div>`;
  } else {
    list.innerHTML = profile.sessions.map((s) => {
      const pct = Math.round((s.correct / s.qs) * 100);
      return `<div class="session-row">
        <div class="body">
          <div class="l1"><span class="cnt">${s.qs} questions</span><span class="ago">${timeAgo(s.when)}</span></div>
          <div class="l2">
            <span class="m"><svg class="ic" style="width:13px;height:13px;color:#0EA5E9;stroke-width:2" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 8v4.4l3 1.6"/></svg>${fmtDur(s.secs)}</span>
            <span class="m"><svg class="ic" style="width:13px;height:13px;color:#6D28D9;stroke-width:2" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 12l4-3"/></svg>${s.correct}/${s.qs} (${pct}%)</span>
            <span class="m"><svg class="ic ic-fill" style="width:13px;height:13px;color:#F97316" viewBox="0 0 24 24"><path d="M13 2c1 4-3 5-3 8a3 3 0 0 0 6 0c2 2 3 4 3 6a7 7 0 0 1-14 0c0-6 8-8 8-14z"/></svg>${s.bestStreak} streak</span>
            <span class="m">${SECTION_LABEL[s.section] || 'Mixed'}</span>
          </div>
        </div>
        <button class="btn-soft" data-solo="${s.section}">Replay ${icon('play', 12, 2.2)}</button>
      </div>`;
    }).join('');
  }
  bindSoloButtons();
}

/* ================= Play ================= */
async function renderPlay() {
  paintEloPill();
  // Ranked record: real wins and losses, and the share of games won.
  const wins = profile.wins || 0, losses = profile.losses || 0, played = wins + losses;
  const rate = played ? Math.round((wins / played) * 100) : 0;
  $('ladder-fill').style.width = `${rate}%`;
  $('ladder-lbl').textContent = played ? `${rate}% won` : 'No games yet';
  $('ladder-note').textContent = played
    ? `${wins} win${wins === 1 ? '' : 's'}, ${losses} loss${losses === 1 ? '' : 'es'} in ranked games.`
    : 'Play ranked duels to build your record.';
  $('my-friend-code').textContent = profile.friendCode || '…';
  paintFriends();
  pingPresence();
  // People with Lumo open right now (you included). Hidden if the count can't be read.
  try {
    const res = await api('stats');
    const active = Number(res.active);
    $('online-pill').classList.toggle('hidden', !(active >= 1));
    if (active >= 1) $('online-count').textContent = active.toLocaleString();
  } catch { $('online-pill').classList.add('hidden'); }
}

document.querySelectorAll('#duel-modes .duel-mode').forEach((b) => {
  b.onclick = () => {
    duelSection = b.dataset.sec;
    document.querySelectorAll('#duel-modes .duel-mode').forEach((x) => x.classList.toggle('sel', x === b));
  };
});
function paintEloPill() {
  $('elo-pill').textContent = `${DIFF_LABEL[duelDifficulty]} · ${myElo().toLocaleString()} ELO`;
}
document.querySelectorAll('#duel-diffs .duel-mode').forEach((b) => {
  b.onclick = () => {
    duelDifficulty = b.dataset.diff;
    document.querySelectorAll('#duel-diffs .duel-mode').forEach((x) => x.classList.toggle('sel', x === b));
    paintEloPill();
  };
});
$('btn-find-match').onclick = findMatch;
$('btn-host-party').onclick = hostParty;
$('btn-join-party').onclick = joinParty;
$('btn-squad').onclick = hostParty;
$('btn-queue-cancel').onclick = () => cancelQueue();
$('btn-queue-practice').onclick = () => { cancelQueue(true); startSolo(duelSection); };

/* ================= Search ================= */
let searchHits = [];

async function runSearch(q) {
  const res = await api('search', { q });
  searchHits = res.results || [];
  $('search-summary').textContent = searchHits.length
    ? `${searchHits.length} question${searchHits.length === 1 ? '' : 's'} matching "${q}"`
    : `No questions match "${q}"`;
  $('btn-practice-results').classList.toggle('hidden', !searchHits.length);
  $('search-results').innerHTML = searchHits.length
    ? searchHits.map((r) => `
      <div class="mistake">
        <div class="top">
          <span class="kicker">${esc(r.domain)} · ${esc(r.difficulty)}</span>
          <span class="tag-subject">${esc(r.skill)}</span>
        </div>
        <div class="qt">${esc(r.question)}</div>
        <div class="acts"><button class="btn-soft" data-search-id="${esc(r.id)}">Practice this one</button></div>
      </div>`).join('')
    : `<div class="empty-note">
        <span class="lumo"><span class="dot"></span></span>
        <span class="t">Nothing found</span>
        <span class="d">Try a domain ("algebra"), a skill ("transitions"), a difficulty ("hard"), or a word from a question ("triangle").</span>
      </div>`;
  document.querySelectorAll('[data-search-id]').forEach((b) => {
    b.onclick = () => startPractice({ ids: [b.dataset.searchId], count: 1 }, 'Search');
  });
  // keep the sidebar from highlighting a stale page
  document.querySelectorAll('.sb-item').forEach((b) => b.classList.remove('active'));
  switchView('v-search');
}

$('search-input').addEventListener('keydown', (e) => {
  if (e.key !== 'Enter') return;
  const q = e.target.value.trim();
  if (q.length < 2) return toast('Type at least two characters to search.');
  runSearch(q);
});
$('btn-practice-results').onclick = () => {
  const ids = searchHits.slice(0, 20).map((r) => r.id);
  if (!ids.length) return;
  startPractice({ ids, count: ids.length }, 'Search');
};

/* ================= Question Bank ================= */
const bankFilter = { difficulty: '', count: 10 };
let bankData = null;

async function renderBank() {
  if (!bankData) {
    const res = await api('bank');
    bankData = res.domains || [];
    $('bank-total').textContent = (res.total || 0).toLocaleString();
  }
  const card = (d) => {
    const st = profile.domainStats[d.domain] || { correct: 0, total: 0 };
    const pct = st.total ? Math.round((st.correct / st.total) * 100) : 0;
    const topSkills = d.skills.slice(0, 3).map((s) => s.skill).join(' · ');
    return `<div class="bank-card">
      <div class="top">
        <span class="name">${esc(d.domain)}</span>
        <span class="count">${d.total} questions</span>
      </div>
      <div class="diff-chips">
        <span class="diff-chip e">${d.easy} easy</span>
        <span class="diff-chip m">${d.medium} medium</span>
        <span class="diff-chip h">${d.hard} hard</span>
      </div>
      <div class="skills">${esc(topSkills)}${d.skills.length > 3 ? ` and ${d.skills.length - 3} more` : ''}</div>
      <div class="foot">
        <span class="mastery">
          ${st.total ? `${pct}% correct` : 'Not attempted'}
          <span class="track"><span class="fill" style="width:${pct}%"></span></span>
        </span>
        <button class="btn-soft" data-bank-domain="${esc(d.domain)}">Practice ${icon('play', 12, 2.2)}</button>
      </div>
    </div>`;
  };
  $('bank-rw').innerHTML = bankData.filter((d) => d.section === 'rw').map(card).join('');
  $('bank-math').innerHTML = bankData.filter((d) => d.section === 'math').map(card).join('');
  document.querySelectorAll('[data-bank-domain]').forEach((b) => {
    b.onclick = () => {
      const domain = b.dataset.bankDomain;
      startPractice({
        section: DOMAIN_SECTION[domain] || 'mixed',
        domains: [domain],
        difficulties: bankFilter.difficulty ? [bankFilter.difficulty] : [],
        count: bankFilter.count,
      }, 'Bank');
    };
  });
}

document.querySelectorAll('#bank-diff .seg-btn').forEach((b) => {
  b.onclick = () => {
    bankFilter.difficulty = b.dataset.diff;
    document.querySelectorAll('#bank-diff .seg-btn').forEach((x) => x.classList.toggle('active', x === b));
  };
});
document.querySelectorAll('#bank-count .seg-btn').forEach((b) => {
  b.onclick = () => {
    bankFilter.count = parseInt(b.dataset.count, 10);
    document.querySelectorAll('#bank-count .seg-btn').forEach((x) => x.classList.toggle('active', x === b));
  };
});

/* ================= Saved & Mistakes ================= */
function renderMistakes() {
  const list = profile.mistakes;
  $('mk-count').textContent = list.length;
  $('mk-retry').textContent = profile.retryTotal
    ? `${Math.round((profile.retryCorrect / profile.retryTotal) * 100)}%` : 'None yet';

  const attempted = Object.entries(profile.domainStats).filter(([, s]) => s.total >= 2);
  if (attempted.length) {
    attempted.sort((a, b) => (a[1].correct / a[1].total) - (b[1].correct / b[1].total));
    $('mk-weak').textContent = attempted[0][0];
  } else {
    $('mk-weak').textContent = 'None yet';
  }

  $('btn-review-all').disabled = !list.length;
  const el = $('mistake-list');
  if (!list.length) {
    el.innerHTML = `<div class="empty-note">
      <span class="lumo"><span class="dot"></span></span>
      <span class="t">Nothing missed yet</span>
      <span class="d">Questions you get wrong land here with the full explanation. Get one right on review, or mark it reviewed, and it goes back into the regular rotation.</span>
      <button class="btn btn-primary" style="font-size:13px;padding:9px 18px" data-nav="Question Rush">Start a rush</button>
    </div>`;
    bindNavButtons();
    return;
  }
  el.innerHTML = list.map((m) => `
    <div class="mistake">
      <div class="top">
        <span class="kicker">${esc(m.domain)} · ${esc(m.difficulty)}</span>
        <span class="tag-subject">${esc(m.skill)}</span>
      </div>
      ${m.passage ? `<div class="why" style="border-left-color:var(--border)"${m.hasRich ? ` data-rich="passage" data-qid="${esc(m.id)}"` : ''}>${esc(m.passage.slice(0, 220))}${m.passage.length > 220 ? '…' : ''}</div>` : ''}
      <div class="qt"${m.hasRich ? ` data-rich="question" data-qid="${esc(m.id)}"` : ''}>${esc(m.question)}</div>
      <div class="answers">
        ${m.type === 'spr' ? `
        <span class="ans-chip mine">You: ${m.mine === null || m.mine === undefined || m.mine === '' ? 'no answer' : esc(String(m.mine).replace(/-/g, '−'))}</span>
        <span class="ans-chip right">Correct: ${esc(String(m.correctAnswer).replace(/-/g, '−'))}</span>` : `
        <span class="ans-chip mine">You: ${m.mine === null || m.mine === undefined ? 'no answer' : m.hasRich ? LETTERS[m.mine] : `${LETTERS[m.mine]}. ${esc(String(m.choices[m.mine]).slice(0, 40))}`}</span>
        <span class="ans-chip right">Correct: ${m.hasRich ? LETTERS[m.correctIndex] : `${LETTERS[m.correctIndex]}. ${esc(String(m.choices[m.correctIndex]).slice(0, 40))}`}</span>`}
      </div>
      <div class="why"${m.hasRich ? ` data-rich="explanation" data-qid="${esc(m.id)}"` : ''}>${esc(m.explanation)}</div>
      <div class="acts">
        <button class="btn-soft" data-retry-id="${esc(m.id)}">Retry this one</button>
        <button class="btn-soft" data-similar-id="${esc(m.id)}">Practice similar</button>
        <button class="btn-soft" data-reviewed-id="${esc(m.id)}" title="Take it off this list and put it back in the regular question rotation">Mark reviewed</button>
      </div>
    </div>`).join('');
  showRichMistakes(el, list);

  document.querySelectorAll('[data-similar-id]').forEach((b) => {
    b.onclick = () => startPractice({ similar: b.dataset.similarId, count: 5 }, 'More like this');
  });
  document.querySelectorAll('[data-retry-id]').forEach((b) => {
    b.onclick = () => startPractice({ ids: [b.dataset.retryId], count: 1 }, 'Review');
  });
  document.querySelectorAll('[data-reviewed-id]').forEach((b) => {
    b.onclick = () => {
      markReviewed([b.dataset.reviewedId]);
      toast('Marked reviewed. It\u2019s back in the question rotation.');
    };
  });
}

// Saved mistakes keep only the plain text. The pictured version of each is fetched by id.
const richCache = {};
function showRichMistakes(host, list) {
  const need = list.filter((m) => m.hasRich).map((m) => m.id);
  if (!need.length) return;
  const missing = need.filter((id) => !(id in richCache));
  const byId = Object.fromEntries(list.map((m) => [m.id, m]));
  const done = () => window.Rich.hydrate(host, (id) => ({ ...richCache[id], explanation: (byId[id] || {}).richEx }));
  if (!missing.length) { done(); return; }
  api('rich', { ids: missing.slice(0, 30) }).then((res) => {
    missing.forEach((id) => { richCache[id] = (res && res.rich && res.rich[id]) || null; });
    done();
  }).catch(() => {});
}

// Reviewed mistakes leave the list and go back into the regular rotation:
// forgetting that they were seen lets drills and duels deal them again.
function markReviewed(ids) {
  const done = new Set(ids);
  profile.mistakes = profile.mistakes.filter((m) => !done.has(m.id));
  profile.seen = profile.seen.filter((id) => !done.has(id));
  saveProfile();
  renderMistakes();
}

$('btn-review-all').onclick = () => {
  const ids = profile.mistakes.slice(0, 20).map((m) => m.id);
  if (!ids.length) return toast('No missed questions to review yet.');
  startPractice({ ids, count: ids.length }, 'Review');
};
$('btn-clear-mistakes').onclick = () => {
  const n = profile.mistakes.length;
  if (!n) return;
  if (!confirm(`Mark all ${n} as reviewed? They leave this list and go back into the regular question rotation.`)) return;
  markReviewed(profile.mistakes.map((m) => m.id));
  toast(`${n} question${n === 1 ? '' : 's'} back in the rotation.`);
};

/* ================= Study Planner ================= */
function weekKey() {
  const d = new Date();
  const onejan = new Date(d.getFullYear(), 0, 1);
  return `${d.getFullYear()}-W${Math.ceil(((d - onejan) / 86400000 + onejan.getDay() + 1) / 7)}`;
}

function buildPlan() {
  const weak = weakestDomains(3);
  const tasks = weak.map((w, i) => ({
    id: `d${i}`,
    label: `${w.domain} drill`,
    domain: w.domain,
    section: DOMAIN_SECTION[w.domain],
    count: 10,
    done: false,
  }));
  tasks.push({ id: 'mixed', label: 'Mixed set: all domains', domain: null, section: 'mixed', count: 10, done: false });
  tasks.push({ id: 'review', label: 'Review your missed questions', domain: null, section: 'review', count: 10, done: false });
  profile.plan = { week: weekKey(), tasks };
  saveProfile();
}

// Launching a plan task marks it done and routes to the right kind of session.
function startPlanTask(id) {
  const t = profile.plan.tasks.find((x) => x.id === id);
  if (!t) return;
  if (t.section === 'review') {
    const ids = profile.mistakes.slice(0, 10).map((m) => m.id);
    if (!ids.length) return toast('No missed questions saved yet. Play a session first.');
    t.done = true; saveProfile();
    return startPractice({ ids, count: ids.length }, 'Review');
  }
  t.done = true;
  saveProfile();
  startPractice({
    section: t.section,
    domains: t.domain ? [t.domain] : [],
    count: t.count,
  }, 'Plan');
}

function renderPlanner() {
  if (!profile.plan || profile.plan.week !== weekKey()) buildPlan();
  const tasks = profile.plan.tasks;
  const done = tasks.filter((t) => t.done).length;
  $('planner-fill').style.width = `${Math.round((done / tasks.length) * 100)}%`;
  $('planner-lbl').textContent = `${done} / ${tasks.length} done`;
  $('planner-note').textContent = Object.keys(profile.domainStats).length
    ? 'Ordered by the domains you miss most.'
    : 'Play a session and the plan will retarget your weak spots.';

  $('planner-tasks').innerHTML = tasks.map((t) => `
    <div class="task">
      <button class="chk" data-plan-check="${t.id}" style="${t.done ? 'background:var(--purple);border-color:var(--purple)' : ''}" aria-label="Mark done">${t.done ? icon('play', 11, 3) : ''}</button>
      <div class="task-main">
        <div class="task-title">
          <span class="name" style="${t.done ? 'color:var(--slate-5);text-decoration:line-through' : ''}">${esc(t.label)}</span>
          ${t.section === 'review' && !profile.mistakes.length ? '<span class="tag tag-overdue">nothing to review</span>' : ''}
        </div>
        <div class="task-meta">
          <span class="tag-subject">${t.domain ? esc(t.domain) : (t.section === 'review' ? 'Mistakes' : 'Mixed')}</span>
          <span class="time">${icon('planner', 13, 2)}${t.count} questions</span>
        </div>
      </div>
      <button class="btn-soft" data-plan-start="${t.id}">Start ${icon('play', 12, 2.2)}</button>
    </div>`).join('');

  document.querySelectorAll('[data-plan-check]').forEach((b) => {
    b.onclick = () => {
      const t = profile.plan.tasks.find((x) => x.id === b.dataset.planCheck);
      t.done = !t.done;
      saveProfile();
      renderPlanner();
    };
  });
  document.querySelectorAll('[data-plan-start]').forEach((b) => {
    b.onclick = () => startPlanTask(b.dataset.planStart);
  });

  renderExamCountdown('planner-exam-nums', 'planner-exam-date');
  refreshPlannerBadge();
}

$('btn-regen-plan').onclick = () => { buildPlan(); renderPlanner(); toast('Plan rebuilt around your weakest domains.'); };
$('btn-reset-plan').onclick = () => {
  if (!profile.plan) return;
  profile.plan.tasks.forEach((t) => (t.done = false));
  saveProfile();
  renderPlanner();
};
$('btn-switch-date-2').onclick = (e) => { e.preventDefault(); switchTestDate(e); };

/* ================= Vocab ================= */
let vocab = null;
let vocabIdx = 0;
let vocabFlipped = false;

async function renderVocab() {
  if (!vocab) {
    try { vocab = await (await fetch('vocab.json')).json(); }
    catch { vocab = []; }
  }
  const remaining = vocab.filter((w) => !profile.vocabKnown.includes(w.word));
  const deck = remaining.length ? remaining : vocab;
  if (vocabIdx >= deck.length) vocabIdx = 0;
  const w = deck[vocabIdx];
  if (!w) return;

  $('vc-word').textContent = w.word;
  $('vc-pos').textContent = w.pos;
  $('vc-def').textContent = w.def;
  $('vc-ex').textContent = `"${w.ex}"`;
  $('vc-progress').textContent = remaining.length
    ? `${vocabIdx + 1} / ${deck.length} left to learn`
    : `All ${vocab.length} marked known`;
  setVocabFace(false);
}

function setVocabFace(flipped) {
  vocabFlipped = flipped;
  $('vocab-card').classList.toggle('flipped', flipped);
  $('vocab-front').classList.toggle('hidden', flipped);
  $('vocab-back').classList.toggle('hidden', !flipped);
}

$('vocab-card').onclick = () => setVocabFace(!vocabFlipped);
$('vc-next').onclick = () => { vocabIdx += 1; renderVocab(); };
$('vc-prev').onclick = () => { vocabIdx = Math.max(0, vocabIdx - 1); renderVocab(); };
$('vc-known').onclick = () => {
  const word = $('vc-word').textContent;
  if (word && !profile.vocabKnown.includes(word)) profile.vocabKnown.push(word);
  saveProfile();
  renderVocab();
  toast(`"${word}" marked as known`);
};
$('vc-reset').onclick = () => { profile.vocabKnown = []; vocabIdx = 0; saveProfile(); renderVocab(); };

/* ================= Analytics ================= */
async function renderAnalytics() {
  $('an2-attempted').textContent = profile.attempted.toLocaleString();
  $('an2-accuracy').textContent = profile.attempted ? `${Math.round((profile.correct / profile.attempted) * 100)}%` : 'None yet';
  $('an2-wins').textContent = profile.wins;
  $('an2-streak').textContent = profile.bestStreak;

  const doms = Object.keys(DOMAIN_SECTION)
    .map((d) => ({ domain: d, ...(profile.domainStats[d] || { correct: 0, total: 0 }) }))
    .filter((d) => d.total > 0)
    .sort((a, b) => (b.correct / b.total) - (a.correct / a.total));
  $('an2-domains').innerHTML = doms.length ? doms.map((d) => {
    const pct = Math.round((d.correct / d.total) * 100);
    return `<div class="bd-row">
      <span class="lbl">${esc(d.domain)}</span>
      <span class="track"><span class="fill" style="width:${pct}%;background:var(--purple)"></span></span>
      <span class="val">${d.correct}/${d.total}</span>
    </div>`;
  }).join('') : '<span class="muted" style="font-size:13px">Play a session to see accuracy by domain.</span>';
}

/* ================= Shared helpers ================= */
function bindSoloButtons() {
  document.querySelectorAll('[data-solo]').forEach((b) => {
    b.onclick = () => startSolo(b.dataset.solo);
  });
}
function bindNavButtons() {
  document.querySelectorAll('[data-nav]').forEach((b) => {
    b.onclick = (e) => { e.preventDefault(); navTo(b.dataset.nav); };
  });
}
bindNavButtons();

function fmtDur(secs) {
  if (secs < 60) return `${secs}s`;
  const m = Math.floor(secs / 60), s = secs % 60;
  return `${m}m ${s}s`;
}
function timeAgo(ts) {
  const d = Date.now() - ts;
  if (d < 60000) return 'just now';
  if (d < 3600000) return `${Math.floor(d / 60000)}m ago`;
  if (d < 86400000) return `${Math.floor(d / 3600000)}h ago`;
  return `${Math.floor(d / 86400000)}d ago`;
}
function ordinal(n) {
  const s = ['th', 'st', 'nd', 'rd'], v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}

/* ================= Boot ================= */
buildSidebar();
if (profile.plan && profile.plan.week !== weekKey()) buildPlan(); // fresh week, fresh plan
refreshPlannerBadge();
const homeBtn = document.querySelector('.sb-item[data-navgroup="Home"]');
homeBtn.classList.add('active');
renderHome();
// account.js finishes boot: it restores the session or asks for a name.
