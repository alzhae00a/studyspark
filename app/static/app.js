// StudySpark front-end: flashcard study session, quiz, small UI helpers.
const CSRF = document.querySelector('meta[name="csrf-token"]').content;

async function postJSON(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error('Request failed: ' + r.status);
  return r.json();
}

function setXP(total) {
  const el = document.getElementById('xp-total');
  if (el) el.textContent = total;
}

function floatXP(amount) {
  const pill = document.getElementById('xp-pill');
  if (!pill || !amount) return;
  const f = document.createElement('span');
  f.className = 'xp-float';
  f.textContent = '+' + amount;
  pill.appendChild(f);
  setTimeout(() => f.remove(), 900);
}

// confirm dialogs on dangerous forms
document.querySelectorAll('form[data-confirm]').forEach(f =>
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

// loading state on the AI generation form
const genForm = document.getElementById('gen-form');
if (genForm) genForm.addEventListener('submit', () => {
  const b = document.getElementById('gen-btn');
  b.disabled = true;
  b.textContent = b.dataset.loading;
  b.classList.add('loading');
});

// tabs on the "new deck" page
document.querySelectorAll('.tabs .tab').forEach(tab => tab.addEventListener('click', () => {
  const name = tab.dataset.tab;
  document.querySelectorAll('.tabs .tab').forEach(x => x.classList.toggle('active', x === tab));
  document.querySelectorAll('.pane').forEach(p => p.hidden = p.dataset.pane !== name);
  document.getElementById('source').value = name;
  document.querySelectorAll('.ai-only').forEach(el => el.hidden = name === 'import');
  const b = document.getElementById('gen-btn');
  b.textContent = name === 'import' ? b.dataset.labelImport : b.dataset.labelAi;
}));

// show/hide helper: <button data-toggle="#id">
document.querySelectorAll('[data-toggle]').forEach(b => b.addEventListener('click', () => {
  const el = document.querySelector(b.dataset.toggle);
  if (el) el.hidden = !el.hidden;
}));

// inline card editing
document.querySelectorAll('[data-edit]').forEach(b => b.addEventListener('click', () => {
  const row = b.closest('.card-row');
  row.querySelector('.card-view').hidden = true;
  row.querySelector('.card-edit').hidden = false;
}));
document.querySelectorAll('[data-edit-cancel]').forEach(b => b.addEventListener('click', () => {
  const row = b.closest('.card-row');
  row.querySelector('.card-view').hidden = false;
  row.querySelector('.card-edit').hidden = true;
}));

// "Explain it to me"
async function explain(btn, box, payload) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = btn.dataset.loading || '...';
  box.hidden = false;
  box.classList.add('loading-box');
  box.textContent = '';
  try {
    const r = await fetch('/api/explain', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
      body: JSON.stringify(payload),
    });
    const data = await r.json();
    if (data.error) {
      box.textContent = data.error;
    } else {
      box.textContent = data.explanation;
    }
  } catch (e) { box.textContent = e.message; }
  box.classList.remove('loading-box');
  btn.disabled = false;
  btn.textContent = label;
}
document.querySelectorAll('[data-explain-card]').forEach(b => b.addEventListener('click', () => {
  const box = b.closest('.card-row').querySelector('.explain-box');
  if (!box.hidden && box.textContent) { box.hidden = true; return; }
  explain(b, box, { card_id: b.dataset.explainCard });
}));

// share a deck: owner gets/creates the private link; others share the link they have
const shareBtn = document.getElementById('share-btn');
if (shareBtn) shareBtn.addEventListener('click', async () => {
  const panel = document.getElementById('share-panel');
  let link = shareBtn.dataset.link;
  if (!link) {
    shareBtn.disabled = true;
    try { link = (await postJSON(shareBtn.dataset.url, {})).url; shareBtn.dataset.link = link; }
    catch (e) { alert(e.message); shareBtn.disabled = false; return; }
    shareBtn.disabled = false;
  }
  document.getElementById('share-link').value = link;
  const wa = document.getElementById('share-wa');
  wa.href = 'https://wa.me/?text=' + encodeURIComponent(wa.dataset.msg + '\n' + link);
  const nat = document.getElementById('share-native');
  if (navigator.share) {
    nat.hidden = false;
    nat.onclick = () => navigator.share({ title: nat.dataset.title, url: link }).catch(() => {});
  }
  panel.hidden = false;
  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
});
const shareCopy = document.getElementById('share-copy');
if (shareCopy) shareCopy.addEventListener('click', () => {
  const input = document.getElementById('share-link');
  (navigator.clipboard ? navigator.clipboard.writeText(input.value) : Promise.reject())
    .catch(() => { input.select(); document.execCommand('copy'); });
  shareCopy.textContent = shareCopy.dataset.done;
});

// ---------------- Memorise ----------------
function initStudy(cards) {
  const queue = [...cards];
  let current = null, revealed = false, busy = false;
  const $ = id => document.getElementById(id);
  const card = $('flashcard'), showBtn = $('show-btn'), grades = $('grade-btns');
  const explainBtn = $('explain-btn'), explainBox = $('study-explain');
  explainBtn.addEventListener('click', () => explain(explainBtn, explainBox, { card_id: current.id }));

  function next() {
    $('remaining').textContent = queue.length;
    if (!queue.length) { $('study-area').hidden = true; $('done').hidden = false; return; }
    current = queue.shift();
    revealed = false;
    card.classList.remove('flipped');
    // wait for the flip back before swapping text
    setTimeout(() => {
      $('fc-front').textContent = current.front;
      $('fc-back').textContent = current.back;
    }, card.classList.contains('was-flipped') ? 250 : 0);
    card.classList.remove('was-flipped');
    showBtn.hidden = false; grades.hidden = true;
    explainBtn.hidden = true; explainBox.hidden = true;
  }

  function reveal() {
    if (revealed || !current) return;
    revealed = true;
    card.classList.add('flipped', 'was-flipped');
    showBtn.hidden = true; grades.hidden = false; explainBtn.hidden = false;
  }

  async function grade(g) {
    if (!revealed || busy) return;
    busy = true;
    try {
      const res = await postJSON('/api/review', { card_id: current.id, button: g });
      setXP(res.total_xp); floatXP(res.xp);
      if (res.repeat) queue.push(current); // forgotten cards come back this session
    } catch (e) { alert(e.message); }
    busy = false;
    next();
  }

  card.addEventListener('click', reveal);
  showBtn.addEventListener('click', reveal);
  grades.querySelectorAll('button').forEach(b => b.addEventListener('click', () => grade(b.dataset.g)));
  document.addEventListener('keydown', e => {
    if (e.target.matches('input, textarea')) return;
    if (e.code === 'Space') { e.preventDefault(); reveal(); }
    const map = { Digit1: 'again', Digit2: 'hard', Digit3: 'good', Digit4: 'easy' };
    if (map[e.code]) grade(map[e.code]);
  });
  next();
}

// ---------------- Quiz ----------------
function initQuiz(deckId, questions, labels) {
  const $ = id => document.getElementById(id);
  const order = [...questions].sort(() => Math.random() - 0.5);
  const answers = {};
  let i = 0, locked = false;

  function render() {
    const q = order[i];
    locked = false;
    $('q-progress').textContent = (i + 1) + ' / ' + order.length;
    $('q-bar').style.width = (i / order.length * 100) + '%';
    $('q-text').textContent = q.question;
    $('q-feedback').hidden = true;
    $('q-next').hidden = true;
    $('q-explain').hidden = true;
    $('q-explain-box').hidden = true;
    const box = $('q-options');
    box.innerHTML = '';
    q.options.forEach((opt, idx) => {
      const b = document.createElement('button');
      b.className = 'option';
      b.innerHTML = '<span class="opt-letter">' + 'ABCD'[idx] + '</span>';
      b.appendChild(document.createTextNode(opt));
      b.addEventListener('click', () => choose(idx));
      box.appendChild(b);
    });
  }

  async function choose(idx) {
    if (locked) return;
    locked = true;
    const q = order[i];
    answers[q.id] = idx;
    const res = await postJSON('/api/quiz/' + deckId + '/answer', { question_id: q.id, choice: idx });
    const btns = $('q-options').children;
    btns[res.answer_index].classList.add('right');
    if (!res.correct) btns[idx].classList.add('wrong');
    const fb = $('q-feedback');
    fb.hidden = false;
    fb.className = 'feedback ' + (res.correct ? 'ok' : 'bad');
    fb.textContent = (res.correct ? labels.correct : labels.wrong) + (res.explanation ? ' — ' + res.explanation : '');
    $('q-explain').hidden = false;
    $('q-explain').onclick = () => explain($('q-explain'), $('q-explain-box'), { question_id: q.id, choice: idx });
    const nb = $('q-next');
    nb.hidden = false;
    nb.textContent = i === order.length - 1 ? nb.dataset.finish : nb.dataset.next;
  }

  $('q-next').addEventListener('click', async () => {
    if (i < order.length - 1) { i++; render(); return; }
    const res = await postJSON('/api/quiz/' + deckId + '/finish', { answers });
    $('q-bar').style.width = '100%';
    $('quiz-area').hidden = true;
    $('q-done').hidden = false;
    $('q-score').textContent = res.score + ' / ' + res.total;
    $('q-xp').textContent = res.xp;
    setXP(res.total_xp); floatXP(res.xp);
  });
  render();
}

// ---------------- Live game ----------------
function initLive(code, isHost, labels) {
  const root = document.getElementById(isHost ? 'live-host' : 'live-play');
  const bind = name => root.querySelector('[data-bind="' + name + '"]');
  const COLORS = ['c0', 'c1', 'c2', 'c3'];
  const SHAPES = ['▲', '◆', '●', '■'];
  let last = null, myChoice = null, timerStart = 0, lastIndex = -2;

  function show(view) {
    root.querySelectorAll('[data-view]').forEach(s => s.hidden = s.dataset.view !== view);
  }

  function chips(players) {
    const el = bind('player-chips');
    if (!el || !players.length) return;
    const key = players.map(p => p.name).join('|');
    if (el.dataset.key === key) return; // only redraw when someone joins
    el.dataset.key = key;
    el.innerHTML = '';
    players.forEach(p => {
      const c = document.createElement('span');
      c.className = 'chip'; c.textContent = p.name;
      el.appendChild(c);
    });
  }

  function podium(players) {
    const el = bind('podium');
    el.innerHTML = '';
    players.slice(0, 10).forEach((p, i) => {
      const row = document.createElement('div');
      row.className = 'podium-row' + (i < 3 ? ' top' + (i + 1) : '');
      row.innerHTML = '<span class="medal">' + (['🥇', '🥈', '🥉'][i] || (i + 1)) + '</span>';
      const n = document.createElement('span'); n.className = 'pname'; n.textContent = p.name;
      const s = document.createElement('b'); s.textContent = p.score + ' ' + labels.points;
      row.append(n, s);
      el.appendChild(row);
    });
  }

  function renderOptions(st) {
    const box = bind('options');
    const q = st.question;
    const key = st.index + ':' + st.status + ':' + (st.me ? st.me.answered : '');
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.innerHTML = '';
    q.options.forEach((opt, i) => {
      const b = document.createElement('button');
      b.className = 'live-opt ' + COLORS[i % 4];
      b.innerHTML = '<span class="shape">' + SHAPES[i % 4] + '</span>';
      const txt = document.createElement('span'); txt.textContent = opt; b.appendChild(txt);
      if (st.status === 'reveal') {
        b.classList.add(i === st.correct_index ? 'is-correct' : 'is-dim');
        if (st.counts) { const c = document.createElement('b'); c.className = 'count'; c.textContent = st.counts[i]; b.appendChild(c); }
      }
      if (!isHost) {
        if (st.me && st.me.choice === i) b.classList.add('picked');
        b.disabled = st.status !== 'question' || (st.me && st.me.answered);
        b.addEventListener('click', () => answer(i));
      } else {
        b.disabled = true;
      }
      box.appendChild(b);
    });
  }

  async function answer(i) {
    if (myChoice !== null) return;
    myChoice = i;
    root.querySelectorAll('.live-opt').forEach((b, j) => { b.disabled = true; if (j === i) b.classList.add('picked'); });
    await postJSON('/live/' + code + '/answer', { choice: i });
    poll();
  }

  function tick() {
    if (!last || last.status !== 'question') return;
    const left = Math.max(0, last.time_left - (Date.now() - timerStart) / 1000);
    bind('timer').textContent = Math.ceil(left);
    bind('time-bar').style.width = (left / last.seconds * 100) + '%';
  }

  function render(st) {
    last = st; timerStart = Date.now();
    if (st.me) {
      bind('me-name').textContent = st.me.name;
      bind('me-score').textContent = st.me.score;
    }
    if (st.status === 'lobby') {
      show('lobby');
      chips(st.players);
      const cnt = bind('player-count'); if (cnt) cnt.textContent = st.players.length;
      return;
    }
    if (st.status === 'finished') {
      show('finished'); podium(st.players);
      if (st.me) bind('final-rank').textContent = '#' + st.me.rank;
      return;
    }
    show('question');
    if (st.index !== lastIndex) { lastIndex = st.index; myChoice = null; }
    bind('qnum').textContent = (st.index + 1) + ' / ' + st.total;
    bind('qtext').textContent = st.question.text;
    renderOptions(st);
    tick();
    if (st.status === 'reveal') { bind('timer').textContent = '✓'; bind('time-bar').style.width = '0%'; }

    if (isHost) {
      bind('answered').textContent = st.answered + ' / ' + st.players.length;
      const nb = root.querySelector('[data-view="question"] [data-action="next"]');
      nb.textContent = st.status === 'question' ? nb.dataset.labelQuestion : nb.dataset.labelReveal;
      const mb = bind('mini-board');
      mb.innerHTML = st.status === 'reveal'
        ? st.players.slice(0, 5).map((p, i) => '<div class="podium-row"><span class="medal">' + (i + 1) + '</span><span class="pname"></span><b>' + p.score + '</b></div>').join('')
        : '';
      mb.querySelectorAll('.pname').forEach((n, i) => n.textContent = st.players[i].name);
    } else {
      const s = bind('status');
      s.className = 'live-status';
      if (st.status === 'question') {
        s.textContent = st.me && st.me.answered ? s.dataset.answered : '';
      } else if (st.me) {
        if (!st.me.answered) { s.textContent = s.dataset.late; s.classList.add('bad'); }
        else if (st.me.correct) { s.textContent = s.dataset.correct + ' +' + st.me.points; s.classList.add('ok'); }
        else { s.textContent = s.dataset.wrong; s.classList.add('bad'); }
        s.textContent += ' · ' + s.dataset.rank + ' #' + st.me.rank;
      }
    }
  }

  async function poll() {
    try {
      const r = await fetch('/live/' + code + '/state', { cache: 'no-store' });
      if (r.ok) render(await r.json());
    } catch (e) { /* network hiccup: try again next tick */ }
  }

  if (isHost) {
    root.querySelectorAll('[data-action]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      await postJSON('/live/' + code + '/control', { action: b.dataset.action });
      b.disabled = false;
      poll();
    }));
    const copy = document.getElementById('copy-link');
    copy.addEventListener('click', () => {
      navigator.clipboard.writeText(document.getElementById('join-url').value);
      copy.textContent = copy.dataset.done;
    });
  }
  poll();
  setInterval(poll, 1000);
  setInterval(tick, 200);
}

// ---------------- PWA: service worker + install button ----------------
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
}
let deferredInstall = null;
window.addEventListener('beforeinstallprompt', e => {
  e.preventDefault();
  deferredInstall = e;
  const b = document.getElementById('install-btn');
  if (b) b.hidden = false;
});
const installBtn = document.getElementById('install-btn');
if (installBtn) installBtn.addEventListener('click', async () => {
  if (!deferredInstall) return;
  deferredInstall.prompt();
  await deferredInstall.userChoice;
  deferredInstall = null;
  installBtn.hidden = true;
});
