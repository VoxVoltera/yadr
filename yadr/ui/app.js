(() => {
'use strict';

/* ---------- setup and helpers ---------- */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const params = new URLSearchParams(location.search);
const token = params.get('t');
const mockMode = params.get('mock') || (token ? null : '1');
const CH = { 1: 'Mono', 2: 'Stereo', 6: '5.1', 8: '7.1' };

let state = null;
let index = new Map();
let movieChoice = null;
let expandedFor = null;
const expanded = new Set();
const dismissed = new Set();
const jobEls = new Map(); // job id -> row element, updated in place each poll
const trackPick = new Map(); // movie title -> {audio, sub}, shared by the movie block and Play
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
let thumbsShown = new Set();
let lastKey = '';
let panelKey = '';
let lastFlat = false;
const selected = new Set();
const view = { q: '', len: 'all', sort: 'disc' };
const chapReq = new Set();
let panelT = null;
let panelOpener = null;
let range = null;
let sheetCtx = null;
let sheetOpener = null;

const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const pad = (n) => String(n).padStart(2, '0');
const dur = (sec) => {
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return `${pad(h)}:${pad(m)}:${pad(s)}`;
};
const longDur = (sec) => {
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
};
const gb = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`);
const ar = (it) => (it.aspect === '16:9' ? '16/9' : '4/3');
const nameOf = (it, s) => (s.names && s.names[it.title]) || it.defaultName;
const chLabel = (ch) => CH[ch] || `${ch} channels`;
const audioLabel = (a) => [a.language, a.codec, chLabel(a.channels), a.note].filter(Boolean).join(', ');
const subLabel = (u) => [u.language, u.note].filter(Boolean).join(', ');
const pickTitles = (it) => (it.type === 'collection' ? it.parts.map((p) => p.title) : [it.title]);
const isBusy = () => $('#sheet').open || !!document.querySelector('input.rename');

// Chapter helpers: chapterTimes[i] is the start second of chapter i+1.
const chStart = (it, n) => (it.chapterTimes || [])[n - 1] ?? 0;
const chEnd = (it, n) => ((it.chapterTimes || []).length > n ? it.chapterTimes[n] : it.duration);
const chLen = (it, n) => chEnd(it, n) - chStart(it, n);

function indexDisc(d) {
  const m = new Map();
  const add = (it) => { m.set(it.title, it); (it.parts || []).forEach(add); };
  if (d.movie) { add(d.movie.main); d.movie.versions.forEach(add); }
  d.extras.forEach(add);
  d.other.forEach(add);
  return m;
}

function shownCount(d) {
  const t = new Set();
  const add = (it) => { t.add(it.title); (it.parts || []).forEach(add); };
  if (d.movie) { add(d.movie.main); d.movie.versions.forEach(add); }
  d.extras.forEach(add);
  return t.size;
}

// innerHTML rebuild that keeps keyboard focus on the same control (matched by data-k).
function setHTML(el, html) {
  const k = el.contains(document.activeElement) ? document.activeElement.dataset.k : null;
  el.innerHTML = html;
  if (k) el.querySelector(`[data-k="${k}"]`)?.focus();
}

function notify(err) {
  const n = $('#notice');
  n.textContent = err.message || String(err);
  n.hidden = false;
  clearTimeout(notify.t);
  notify.t = setTimeout(() => { n.hidden = true; }, 6000);
}

/* ---------- API (real and mock) ---------- */

async function api(method, path, body) {
  if (mockMode) return mockApi(method, path, body);
  const headers = { 'X-YADR-Token': token };
  const opts = { method, headers };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch('/api' + path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// Mock backend: fake disc, a one-at-a-time export queue, fake chapter thumbs.
const mock = { mode: mockMode, movie: mockMode === 'movie', disc: null, jobs: [], names: {}, nextId: 1, chapReady: {} };

function makeMovieDisc(base) {
  const d = structuredClone(base);
  d.title = 'Harbor Lights';
  const item = (o) => Object.assign({ type: 'item', aliases: [], interactive: false, exportable: true, chapters: 1 }, o);
  const audio = [
    { id: '0x80', lang: 'en', language: 'English', codec: 'AC-3', channels: 6, note: null },
    { id: '0x81', lang: 'fr', language: 'French', codec: 'AC-3', channels: 2, note: null },
    { id: '0x82', lang: 'en', language: 'English', codec: 'AC-3', channels: 2, note: "Director's commentary" },
  ];
  const subs = [
    { id: '0x20', lang: 'en', language: 'English', note: null },
    { id: '0x21', lang: 'fr', language: 'French', note: null },
    { id: '0x22', lang: 'de', language: 'German', note: null },
    { id: '0x23', lang: 'es', language: 'Spanish', note: 'Forced' },
  ];
  const main = item({
    title: 1, defaultName: d.title, versionLabel: 'Widescreen', aspect: '16:9',
    duration: 5520.4, chapters: 28, sizeBytes: 6.1e9, extents: [[40000, 3300000]], audio, subs,
  });
  const full = item({
    title: 2, defaultName: `${d.title} (Full screen)`, versionLabel: 'Full screen', aspect: '4:3',
    duration: 5510.2, chapters: 28, sizeBytes: 5.6e9, extents: [[3300001, 3900000]],
    audio: audio.slice(0, 2), subs: subs.slice(0, 2),
  });
  Object.assign(d, {
    id: 'mock-movie-0001', label: 'Harbor_Lights', kind: 'movie',
    movie: { main, versions: [full] },
    other: d.other.filter((o) => o.title > 2),
  });
  return d;
}

// Fills chapterTimes for mock items that lack them (even spacing).
function fillChapterTimes(d) {
  const fill = (it) => {
    if (!it.chapterTimes) it.chapterTimes = Array.from({ length: it.chapters }, (_, i) => +(i * it.duration / it.chapters).toFixed(2));
    (it.parts || []).forEach(fill);
  };
  if (d.movie) { fill(d.movie.main); d.movie.versions.forEach(fill); }
  d.extras.forEach(fill);
  d.other.forEach(fill);
}

async function mockDisc() {
  if (!mock.disc) {
    const base = await (await fetch('../../tests/fixtures/beauty_beast_disc2.json')).json();
    mock.disc = mock.movie ? makeMovieDisc(base) : base;
    fillChapterTimes(mock.disc);
  }
  return mock.disc;
}

// One job runs at a time, the rest wait in the queue.
function advanceJobs() {
  if (!mock.jobs.some((j) => j.status === 'running')) {
    const next = mock.jobs.find((j) => j.status === 'queued');
    if (next) next.status = 'running';
  }
  for (const j of mock.jobs) {
    if (j.status !== 'running') continue;
    j.progress = Math.min(1, j.progress + 0.02);
    j.speed = '4.4x';
    j.eta = Math.round((1 - j.progress) * 50);
    if (j.name === 'fail' && j.progress > 0.3) { j.status = 'failed'; j.error = 'ffmpeg exited with status 1 (mock)'; }
    else if (j.progress >= 1) { j.status = 'done'; j.eta = null; j.speed = null; }
  }
}

// A fake frame for mock chapter thumbs, as a data URL.
function mockFrame(title, n) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="135"><rect width="240" height="135" fill="#F4F5F7"/><text x="120" y="72" text-anchor="middle" font-family="Archivo" font-size="16" fill="#5A6070">Title ${title}, chapter ${n}</text></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

async function mockApi(method, path, body) {
  const job = path.match(/^\/jobs\/(\d+)\/(cancel|reveal)$/);
  if (path === '/state') {
    const m = mock.mode;
    const disc = m === '1' || m === 'movie' ? await mockDisc() : null;
    advanceJobs();
    const status = { '1': 'ready', movie: 'ready', nodisc: 'nodisc', nodrive: 'nodrive', scanning: 'scanning', error: 'error' }[m];
    const chapterThumbs = {};
    for (const [t, n] of Object.entries(mock.chapReady)) chapterThumbs[t] = n;
    return {
      drives: m === 'nodrive' ? [] : [{ device: '/dev/sr0', label: disc ? disc.label : null, hasDisc: !!disc }],
      scan: { status, error: status === 'error' ? 'the drive did not respond (mock)' : null, disc },
      names: mock.names,
      thumbs: [],
      chapterThumbs,
      jobs: mock.jobs.map((j) => ({ ...j })),
      playing: null,
    };
  }
  if (path === '/scan') {
    mock.mode = 'scanning';
    setTimeout(() => { mock.mode = mock.movie ? 'movie' : '1'; }, 1200);
    return {};
  }
  if (path === '/chapthumbs') {
    const T = body.title;
    setTimeout(() => {
      const it = index.get(T);
      mock.chapReady[T] = Array.from({ length: it ? it.chapters : 0 }, (_, i) => i + 1);
    }, 1500);
    return {};
  }
  if (path === '/export') {
    const j = {
      id: mock.nextId++, title: body.title, name: body.filename, quality: body.quality, chapters: body.chapters || null,
      path: `${body.dir}/${body.filename}.mkv`, status: 'queued', progress: 0, speed: null, eta: null, error: null,
    };
    mock.jobs.push(j);
    return j;
  }
  if (job && job[2] === 'cancel') {
    const j = mock.jobs.find((x) => x.id == job[1]);
    if (j) j.status = 'cancelled';
    return {};
  }
  if (path === '/rename') {
    if (body.name) mock.names[body.title] = body.name;
    else delete mock.names[body.title];
    return {};
  }
  if (path === '/choose-folder') return { dir: body.start || '~/Videos' };
  return {};
}

/* ---------- header, map, status ---------- */

function renderHeader(s) {
  const d = s.scan.disc;
  $('#disc-title').textContent = d ? d.title : 'YADR';
  $('#disc-sub').textContent = d
    ? `${d.kind === 'movie' ? 'Movie disc' : 'Bonus disc'}, ${d.standard}. ${d.titleCount} titles on the disc, ${shownCount(d)} shown.`
    : '';
  $('#eject').disabled = !s.drives.length;
}

function renderMap(s) {
  const d = s.scan.disc;
  DiscMap.setDisc(d);
  DiscMap.setScanning(s.scan.status === 'scanning');
  const job = s.jobs.find((j) => j.status === 'running');
  const item = job ? index.get(job.title) : null;
  DiscMap.setReading(item || null, job ? job.progress : 0);
  DiscMap.setPinned(panelT);
}

function setHl(T, on) {
  document.querySelectorAll(`.ring[data-title="${T}"], .row[data-title="${T}"]`).forEach((el) => el.classList.toggle('hl', on));
}

function wireMapHover() {
  const map = $('#map');
  map.addEventListener('mouseover', (e) => {
    const r = e.target.closest('.ring');
    if (!r) return;
    const T = Number(r.dataset.title);
    setHl(T, true);
    const it = index.get(T);
    const tip = $('.tip', map);
    if (it && tip) { tip.textContent = `${nameOf(it, state)}, ${dur(it.duration)}`; tip.hidden = false; }
  });
  map.addEventListener('mousemove', (e) => {
    const tip = $('.tip', map);
    if (!tip || tip.hidden) return;
    const box = map.getBoundingClientRect();
    tip.style.left = `${e.clientX - box.left + 14}px`;
    tip.style.top = `${e.clientY - box.top - 10}px`;
  });
  map.addEventListener('mouseout', (e) => {
    const r = e.target.closest('.ring');
    if (!r || r.contains(e.relatedTarget)) return;
    setHl(Number(r.dataset.title), false);
    const tip = $('.tip', map);
    if (tip) tip.hidden = true;
  });
}

function statusHTML(s) {
  const st = s.scan.status;
  if (!s.drives.length || st === 'nodrive') {
    return '<p class="lede">No DVD drive found. Connect one and it\'ll show up here.</p>';
  }
  if (st === 'scanning') return '<p class="lede">Reading the disc…</p>';
  if (st === 'error') {
    return `<p class="lede">Couldn't read the disc: ${esc(s.scan.error)}</p>
      <button class="btn btn-outline" type="button" data-act="retry" data-k="retry">Try again</button>`;
  }
  return '<p class="lede">Insert a DVD.</p>';
}

/* ---------- list: rows, nesting, filters ---------- */

function isFlat() {
  return view.len !== 'all' || view.q.trim() !== '' || view.sort !== 'disc';
}

function passes(it) {
  const q = view.q.trim().toLowerCase();
  if (q && !nameOf(it, state).toLowerCase().includes(q)) return false;
  if (view.len === 'short') return it.duration < 300;
  if (view.len === 'mid') return it.duration >= 300 && it.duration <= 1200;
  if (view.len === 'long') return it.duration > 1200;
  return true;
}

function sorter() {
  if (view.sort === 'longest') return (a, b) => b.duration - a.duration;
  if (view.sort === 'shortest') return (a, b) => a.duration - b.duration;
  if (view.sort === 'name') return (a, b) => nameOf(a, state).localeCompare(nameOf(b, state));
  return (a, b) => a.title - b.title;
}

// Flat view: every exportable item once, parts deduplicated.
function flatItems(d) {
  const seen = new Map();
  d.extras.forEach((it) => {
    seen.set(it.title, it);
    (it.parts || []).forEach((p) => { if (!seen.has(p.title)) seen.set(p.title, p); });
  });
  return [...seen.values()].filter((it) => it.exportable && passes(it)).sort(sorter());
}

function rowHTML(it, o = {}) {
  const T = it.title;
  const name = nameOf(it, state);
  const label = esc(name);
  const pick = it.exportable && !o.placeholder
    ? (it.type === 'collection'
      ? `<input class="pick" type="checkbox" data-pick-group="${T}" data-k="pick-${T}" aria-label="Select the parts of ${label}">`
      : `<input class="pick" type="checkbox" data-pick="${T}" data-k="pick-${T}" aria-label="Select ${label}">`)
    : '';
  let lead;
  if (o.collection) {
    lead = `<button class="disclose" type="button" aria-expanded="${o.open}" aria-label="${o.open ? 'Hide' : 'Show'} parts of ${label}" data-act="toggle" data-title="${T}" data-k="toggle-${T}">
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>`;
  } else if (o.placeholder) {
    lead = thumbMarkup(it, true);
  } else {
    lead = `<button class="thumb-btn" type="button" data-act="details" data-title="${T}" data-k="thumb-${T}" aria-label="Details for ${label}">${thumbMarkup(it, false)}</button>`;
  }
  const note = o.note ? `<p class="note">${esc(o.note)}</p>` : (o.collection ? `<p class="note">${it.parts.length} parts</p>` : '');
  const actions = o.placeholder
    ? `<button class="btn-quiet" type="button" data-act="play" data-title="${T}" data-k="play-${T}">Play</button>`
    : `<button class="btn-quiet" type="button" data-act="play" data-title="${T}" data-k="play-${T}">Play</button>
       <button class="btn-quiet" type="button" data-act="details" data-title="${T}" data-k="details-${T}">Details</button>
       ${it.exportable ? `<button class="btn-quiet" type="button" data-act="export" data-title="${T}" data-k="export-${T}">Export…</button>` : ''}`;
  return `<div class="row" role="group" tabindex="0" aria-label="${label}" data-title="${T}">
    ${pick}${lead}
    <div class="row-main"><button class="name" type="button" data-title="${T}" data-k="name-${T}">${label}</button>${note}</div>
    <span class="dur">${dur(it.duration)}</span>
    <div class="actions">${actions}</div>
  </div>`;
}

function thumbMarkup(it, placeholder) {
  const label = `<span>${it.title}</span>`;
  const attr = placeholder ? '' : ` data-thumb="${it.title}"`;
  return `<div class="thumb" style="--ar:${ar(it)}"${attr}>${label}</div>`;
}

function nestedItemHTML(it) {
  if (it.type !== 'collection') return `<li class="item">${rowHTML(it)}</li>`;
  const open = expanded.has(it.title);
  const parts = `<div class="collapse${open ? ' open' : ''}"><div class="collapse-inner">
      <ul class="parts"${open ? '' : ' inert'}>${it.parts.map((p) => `<li class="item">${rowHTML(p)}</li>`).join('')}</ul>
    </div></div>`;
  return `<li class="item collection">${rowHTML(it, { collection: true, open })}${parts}</li>`;
}

function listHTML(d) {
  if (!isFlat()) return `<ul class="list">${d.extras.map(nestedItemHTML).join('')}</ul>`;
  // The movie is pinned above the filtered extras and ignores the filters.
  const pinned = movieVersions().map((v, i) => `<li class="item pinned">${rowHTML(v, { note: i ? `Movie, ${v.versionLabel || 'other version'}` : 'Movie' })}</li>`).join('');
  const items = flatItems(d);
  if (!items.length) {
    return `${pinned ? `<ul class="list">${pinned}</ul>` : ''}<div class="empty-result"><p class="lede">No extras match.</p>
      <button class="btn btn-outline" type="button" data-act="clear-filters" data-k="clear">Clear filters</button></div>`;
  }
  return `<ul class="list">${pinned}${items.map((it) => `<li class="item">${rowHTML(it)}</li>`).join('')}</ul>`;
}

// Titles covered by the current view (collections count as their parts).
function visibleTitles(d) {
  const items = isFlat() ? flatItems(d) : d.extras;
  return items.flatMap((it) => pickTitles(it).filter((t) => index.get(t)?.exportable));
}

/* ---------- movie block, extras, other ---------- */

const movieVersions = () => (state?.scan.disc?.movie ? [state.scan.disc.movie.main, ...state.scan.disc.movie.versions] : []);

// Audio and subtitle choice for a movie title: what the movie block shows, and what Play sends.
function movieTracks(T) {
  const it = index.get(T);
  return trackPick.get(T) || { audio: it?.audio[0]?.id ?? null, sub: null };
}

function movieHTML(d, s) {
  const versions = movieVersions();
  const cur = versions.find((v) => v.title === movieChoice) || versions[0];
  const seg = versions.length < 2 ? '' : `<fieldset class="seg">
      <legend>Version</legend>
      <div class="seg-opts">${versions.map((v) => `<label class="seg-opt">
        <input type="radio" name="version" value="${v.title}" data-k="ver-${v.title}" ${v === cur ? 'checked' : ''}>
        <span>${esc(v.versionLabel || nameOf(v, s))}</span></label>`).join('')}</div>
    </fieldset>`;
  const pk = movieTracks(cur.title);
  const audio = cur.audio.map((a) => `<option value="${a.id}"${a.id === pk.audio ? ' selected' : ''}>${esc(audioLabel(a))}</option>`).join('');
  const subs = cur.subs.map((u) => `<option value="${u.id}"${u.id === pk.sub ? ' selected' : ''}>${esc(subLabel(u))}</option>`).join('');
  const T = cur.title;
  // One checkbox per version, so a batch can take any of them whichever one is shown.
  const picks = versions.length < 2
    ? `<label class="check"><input class="pick" type="checkbox" data-pick="${T}" data-k="pick-${T}"><span>Select for export</span></label>`
    : `<p class="field-label">Select for export</p><div class="movie-picks">${versions.map((v) => `<label class="check"><input class="pick" type="checkbox" data-pick="${v.title}" data-k="pick-${v.title}"><span>${esc(v.versionLabel || nameOf(v, s))}</span></label>`).join('')}</div>`;
  return `<section class="movie" data-title="${T}">
    <button class="thumb-btn big" type="button" data-act="details" data-title="${T}" data-k="thumb-${T}" aria-label="Details for ${esc(nameOf(cur, s))}">${thumbMarkup(cur, false)}</button>
    <div class="movie-info">
      <h2 class="movie-name"><button class="name" type="button" data-title="${T}" data-k="name-${T}">${esc(nameOf(cur, s))}</button></h2>
      <p class="meta">${longDur(cur.duration)}, ${cur.chapters} ${cur.chapters === 1 ? 'chapter' : 'chapters'}, ${gb(cur.sizeBytes)}</p>
      ${seg}
      <div class="track-row">
        <div class="field"><label class="field-label" for="mv-audio">Audio</label><select id="mv-audio">${audio}</select></div>
        <div class="field"><label class="field-label" for="mv-sub">Subtitles</label><select id="mv-sub"><option value="">Off</option>${subs}</select></div>
      </div>
      <div class="actions">
        <button class="btn btn-primary" type="button" data-act="play" data-title="${T}" data-k="play-${T}">Play</button>
        <button class="btn btn-outline" type="button" data-act="export" data-title="${T}" data-k="export-${T}">Export…</button>
        <button class="btn-quiet" type="button" data-act="details" data-title="${T}" data-k="details-${T}">Details</button>
      </div>
      ${picks}
    </div>
  </section>`;
}

function otherHTML(d) {
  if (!d.other.length) return '';
  const open = $('details.other')?.open ? ' open' : '';
  return `<details class="other"${open}><summary>Menus, games and galleries (${d.other.length})</summary>
    <ul class="list">${d.other.map((it) => `<li class="item">${rowHTML(it, {
      placeholder: true,
      note: it.interactive ? "Interactive. Play it, it can't be exported." : '',
    })}</li>`).join('')}</ul></details>`;
}

// Lead: the movie block, the bonus-disc sentence, or the status message. Rebuilt on key change.
function leadHTML(s) {
  const d = s.scan.disc;
  if (!d) return statusHTML(s);
  return d.movie ? movieHTML(d, s)
    : '<p class="plain">This disc has no feature film. Everything on it is listed under Extras.</p>';
}

// Body: Extras (under the sticky toolbar) and the collapsed Other group.
function bodyHTML(s) {
  const d = s.scan.disc;
  if (!d) return '';
  const extras = d.extras.length ? `<div class="section-row">
      <h2 class="section">Extras</h2>
      <button class="btn-quiet" type="button" data-act="export-extras" data-k="export-extras">Export all extras…</button>
    </div>${listHTML(d)}` : '';
  return extras + otherHTML(d);
}

// Thumb path for a key: "5" (title) or "5-c3" (chapter 3 of title 5). Null while not ready.
function thumbSrc(key) {
  const d = state.scan.disc;
  if (!d) return null;
  const [T, c] = key.split('-c');
  if (c) {
    const ready = (state.chapterThumbs?.[T] || []).includes(Number(c));
    if (!ready) return null;
    return mockMode ? mockFrame(T, c) : `/api/thumb/${d.id}/${key}.jpg?t=${encodeURIComponent(token)}`;
  }
  if (!thumbsShown.has(key)) return null;
  return mockMode ? null : `/api/thumb/${d.id}/${key}.jpg?t=${encodeURIComponent(token)}`;
}

function paintThumbs() {
  $$('[data-thumb], [data-chthumb]').forEach((el) => {
    const key = el.dataset.thumb ?? el.dataset.chthumb;
    if (el.querySelector('img') || el.dataset.failed) return;
    const src = thumbSrc(key);
    if (!src) return;
    const img = new Image();
    img.alt = '';
    img.onload = () => img.classList.add('shown');
    img.onerror = () => {
      el.dataset.failed = '1';
      el.replaceChildren(Object.assign(document.createElement('span'), { textContent: key.replace('-c', ' ') }));
    };
    img.src = src;
    el.replaceChildren(img);
  });
}

function syncPicks() {
  $$('[data-pick]').forEach((el) => { el.checked = selected.has(Number(el.dataset.pick)); });
  $$('[data-pick-group]').forEach((el) => {
    const parts = (index.get(Number(el.dataset.pickGroup))?.parts || []).map((p) => p.title);
    const n = parts.filter((t) => selected.has(t)).length;
    el.checked = parts.length > 0 && n === parts.length;
    el.indeterminate = n > 0 && n < parts.length;
  });
  document.body.classList.toggle('has-sel', selected.size > 0);
  renderSelbar();
}

function renderSelbar() {
  const titles = [...selected].filter((t) => index.has(t));
  const total = titles.reduce((n, t) => n + index.get(t).duration, 0);
  $('#selbar').classList.toggle('open', selected.size > 0);
  $('#sel-text').textContent = `${selected.size} selected, ${longDur(total)}`;
}

const contentKey = () => JSON.stringify([state.scan, state.names, state.drives, movieChoice, [...expanded], view]);

function renderContent(force) {
  const d = state.scan.disc;
  if (d && d.id !== expandedFor) {
    expandedFor = d.id;
    expanded.clear();
    const first = d.extras.find((x) => x.type === 'collection');
    if (first) expanded.add(first.title);
    movieChoice = null;
    trackPick.clear();
  }
  $('#toolbar').hidden = !d;
  const flat = isFlat();
  const key = contentKey();
  if (!force && (key === lastKey || isBusy())) return;
  lastKey = key;
  const body = $('#body');
  setHTML($('#lead'), leadHTML(state));
  if (flat !== lastFlat) {
    body.classList.remove('xfade');
    void body.offsetWidth;
    body.classList.add('xfade');
  }
  lastFlat = flat;
  setHTML(body, bodyHTML(state));
  paintThumbs();
  syncPicks();
}

function syncToolbar() {
  $('#q').value = view.q;
  $('#sort').value = view.sort;
  $$('.chip').forEach((c) => c.setAttribute('aria-pressed', String(c.dataset.len === view.len)));
}

/* ---------- detail panel ---------- */

const chapterRange = () => (range ? { a: range.a, b: range.b ?? range.a } : null);

const rangeLabel = (r) => (r.a === r.b ? `Chapter ${r.a}` : `Chapters ${r.a}–${r.b}`);
const rangeLen = (it, r) => dur(chEnd(it, r.b) - chStart(it, r.a));

function trackList(tracks, labelOf, empty) {
  return tracks.length ? `<ul class="tracklist">${tracks.map((t) => `<li>${esc(labelOf(t))}</li>`).join('')}</ul>` : `<p class="note">${empty}</p>`;
}

function chaptersHTML(it, T) {
  const times = it.chapterTimes || [];
  const r = range && range.title === T ? chapterRange() : null;
  const bar = r ? `<div class="range-bar">
      <span>${esc(rangeLabel(r))} selected, ${rangeLen(it, r)}</span>
      <button class="btn btn-outline" type="button" data-act="export-chapters" data-title="${T}" data-k="export-chapters">Export chapters…</button>
      <button class="btn-quiet" type="button" data-act="range-clear" data-k="range-clear">Clear</button>
    </div>` : '';
  const items = times.map((_, i) => {
    const n = i + 1;
    if (chLen(it, n) < 2) return '';
    const inR = r && n >= r.a && n <= r.b;
    return `<li class="chapter${inR ? ' in-range' : ''}" tabindex="0" data-ch="${n}" data-title="${T}" data-k="ch-${n}">
      <div class="ch-thumb" data-chthumb="${T}-c${n}"><span>${n}</span></div>
      <div class="ch-main"><span class="ch-name">Chapter ${n}</span><span class="ch-meta">Starts ${dur(chStart(it, n))}, ${dur(chLen(it, n))} long</span></div>
      <button class="btn-quiet" type="button" data-act="play-ch" data-title="${T}" data-ch="${n}" data-k="playch-${n}">Play from here</button>
    </li>`;
  }).join('');
  return `${bar}<ol class="chapters">${items}</ol>`;
}

function panelHTML(it) {
  const T = it.title;
  const s = state;
  const d = s.scan.disc;
  const tracks = it.interactive
    ? '<p class="plain">Interactive. This title can only be played.</p>'
    : `<div class="tracks">
        <div><h3 class="sub-h">Audio</h3>${trackList(it.audio, (a) => `${audioLabel(a)}`, 'No audio tracks.')}</div>
        <div><h3 class="sub-h">Subtitles</h3>${trackList(it.subs, subLabel, 'No subtitles.')}</div>
      </div>`;
  return `<h2 class="panel-name" tabindex="-1" id="panel-title"><button class="name" type="button" data-title="${T}" data-k="name-${T}">${esc(nameOf(it, s))}</button></h2>
    <p class="meta">${dur(it.duration)}, ${it.chapters} ${it.chapters === 1 ? 'chapter' : 'chapters'}, ${gb(it.sizeBytes)}, ${it.aspect}, ${d.standard}</p>
    <div class="panel-preview" style="--ar:${ar(it)}" data-thumb="${T}"><span>${T}</span></div>
    <div class="actions">
      <button class="btn btn-primary" type="button" data-act="play" data-title="${T}" data-k="play-${T}">Play</button>
      ${it.exportable ? `<button class="btn btn-outline" type="button" data-act="export" data-title="${T}" data-k="export-${T}">Export…</button>` : ''}
    </div>
    <h2 class="section">Tracks</h2>
    ${tracks}
    <h2 class="section">Chapters</h2>
    ${it.chapters > 1 ? chaptersHTML(it, T) : '<p class="note">This title has one chapter.</p>'}`;
}

function renderPanel(force) {
  const panel = $('#panel');
  panel.classList.toggle('open', panelT != null);
  panel.setAttribute('aria-hidden', String(panelT == null));
  if (panelT == null) return;
  const it = index.get(panelT);
  if (!it) { closePanel(); return; }
  const key = JSON.stringify([panelT, state.names, state.chapterThumbs?.[panelT], range, state.scan.disc.id]);
  if (!force && (key === panelKey || isBusy())) return;
  panelKey = key;
  setHTML($('#panel-body'), panelHTML(it));
  paintThumbs();
}

function openPanel(T, opener) {
  const it = index.get(T);
  if (!it) return;
  if (panelT !== T) range = null;
  panelT = T;
  panelOpener = opener;
  if (!chapReq.has(T) && it.chapters > 1) {
    chapReq.add(T);
    api('POST', '/chapthumbs', { title: T }).catch(notify);
  }
  renderPanel(true);
  DiscMap.setPinned(T);
  $('#panel-title')?.focus();
}

function closePanel() {
  if (panelT == null) return;
  panelT = null;
  range = null;
  renderPanel(true);
  DiscMap.setPinned(null);
  if (panelOpener && panelOpener.isConnected) panelOpener.focus();
}

function pickChapter(T, n, extend) {
  if (extend && range && range.title === T) {
    range = { title: T, a: Math.min(range.a, n), b: Math.max(range.a, n) };
  } else {
    range = { title: T, a: n, b: null };
  }
  renderPanel(true);
}

/* ---------- jobs ---------- */

// Rows are keyed by job id. A running row is patched in place, so the 1 s poll never rebuilds it.
function renderJobs(s) {
  const jobs = s.jobs.slice().reverse()
    .filter((j) => j.status !== 'cancelled' && !dismissed.has(j.id))
    .slice(0, 3);
  $('#jobs').classList.toggle('open', jobs.length > 0);
  const box = $('#jobs-inner');
  const live = new Set(jobs.map((j) => j.id));
  for (const [id, el] of jobEls) if (!live.has(id)) { el.remove(); jobEls.delete(id); }
  jobs.forEach((j, i) => {
    let el = jobEls.get(j.id);
    if (!el) {
      el = document.createElement('div');
      el.className = 'job-line enter';
      el.dataset.state = '';
      jobEls.set(j.id, el);
    }
    if (box.children[i] !== el) box.insertBefore(el, box.children[i] || null);
    updateJob(el, j);
  });
}

const cancelBtn = (j) => `<button class="btn-quiet" type="button" data-act="cancel" data-job="${j.id}" data-k="cancel-${j.id}">Cancel</button>`;
const dismissBtn = (j) => `<button class="btn-quiet" type="button" data-act="dismiss" data-job="${j.id}" data-k="dismiss-${j.id}">Dismiss</button>`;

function updateJob(el, j) {
  const st = el.dataset.state;
  const q = `"${esc(j.name)}"`;
  const put = (sel, txt) => { const n = el.querySelector(sel); if (n && n.textContent !== txt) n.textContent = txt; };
  if (j.status === 'running') {
    if (st === 'finishing') return;
    if (st !== 'running') {
      el.dataset.state = 'running';
      setHTML(el, `<span class="job-name">Exporting ${q}</span>
        <span class="bar" role="progressbar" aria-label="Export progress" aria-valuemin="0" aria-valuemax="100"><i></i></span>
        <span class="num pct"></span><span class="num speed"></span><span class="num left"></span>${cancelBtn(j)}`);
    }
    const pct = Math.round(j.progress * 100);
    el.querySelector('.bar i').style.width = `${pct}%`;
    el.querySelector('.bar').setAttribute('aria-valuenow', String(pct));
    put('.pct', `${pct} %`);
    put('.speed', j.speed ? j.speed.replace('x', '×') : '');
    put('.left', j.eta != null ? `${dur(j.eta)} left` : '');
    return;
  }
  if (j.status === 'done') {
    if (st === 'done' || st === 'finishing') return;
    if (st === 'running') {
      // Fill the bar to 100 %, then swap to the Exported row with the check draw.
      el.dataset.state = 'finishing';
      const i = el.querySelector('.bar i');
      i.style.transition = 'width .3s ease-out';
      i.style.width = '100%';
      put('.pct', '100 %');
      setTimeout(() => { if (el.dataset.state === 'finishing') doneRow(el, j); }, 320);
      return;
    }
    doneRow(el, j);
    return;
  }
  if (j.status === 'failed' && st !== 'failed') {
    el.dataset.state = 'failed';
    setHTML(el, `<span class="job-name">Export failed: ${esc(j.error)}</span>${dismissBtn(j)}`);
  } else if (j.status === 'queued' && st !== 'queued') {
    el.dataset.state = 'queued';
    setHTML(el, `<span class="job-name">Queued: ${q}</span>${cancelBtn(j)}`);
  }
}

function doneRow(el, j) {
  el.dataset.state = 'done';
  el.classList.add('fresh');
  setHTML(el, `<svg class="tick" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3 3 7-7"/></svg><span class="job-name">Exported "${esc(j.name)}"</span>
    <button class="btn-quiet" type="button" data-act="reveal" data-job="${j.id}" data-k="reveal-${j.id}">Show in folder</button>${dismissBtn(j)}`);
}

/* ---------- rename ---------- */

function startRename(btn) {
  const T = Number(btn.dataset.title);
  const cur = btn.textContent;
  const input = document.createElement('input');
  input.className = 'rename';
  input.value = cur;
  input.setAttribute('aria-label', 'Name');
  btn.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    if (save && name !== cur.trim()) {
      state.names = { ...state.names };
      if (name) state.names[T] = name; else delete state.names[T];
      try { await api('POST', '/rename', { title: T, name }); } catch (e) { notify(e); }
    }
    const hadFocus = document.activeElement === input;
    input.remove();
    renderContent(true);
    renderPanel(true);
    if (hadFocus) ($(`#body .name[data-title="${T}"]`) || $(`#panel .name[data-title="${T}"]`))?.focus();
  };
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  input.addEventListener('blur', () => finish(true));
}

/* ---------- export sheet (single and batch) ---------- */

function checkList(opts) {
  return opts.map((o) => `<label class="check"><input type="checkbox" value="${esc(o.id)}" checked><span>${esc(o.label)}</span></label>`).join('')
    || '<p class="note">None on these titles.</p>';
}

// Union of languages across the batch, "Unlabeled" when some tracks have no language.
function languageOptions(items, key) {
  const m = new Map();
  items.forEach((it) => it[key].forEach((t) => {
    const k = t.lang || '';
    if (!m.has(k)) m.set(k, t.lang ? t.language : 'Unlabeled');
  }));
  return [...m].map(([id, label]) => ({ id, label }));
}

function openSheet(ctx) {
  sheetCtx = ctx;
  sheetOpener = ctx.opener;
  const items = ctx.items;
  const batch = items.length > 1;
  const single = items[0];
  const base = nameOf(single, state);
  const r = ctx.range;
  $('#sheet-title').textContent = batch ? `Export ${items.length} videos` : `Export "${base}"`;
  $('#ex-name-field').hidden = batch;
  $('#ex-files-field').hidden = !batch;
  $('#ex-files').innerHTML = batch ? items.map((it) => `<li>${esc(nameOf(it, state))}.mkv</li>`).join('') : '';
  $('#ex-range').hidden = batch || !r;
  if (!batch && r) $('#ex-range-text').textContent = `${rangeLabel(r)} (${rangeLen(single, r)})`;
  $('#ex-name').value = !batch && r ? `${base} (chapters ${r.a}–${r.b})` : base;
  const size = items.reduce((n, it) => n + it.sizeBytes, 0);
  $('#q-original').textContent = `Exact copy of the DVD video. Fastest, largest (about ${gb(size)}).`;
  document.querySelector('input[name="quality"][value="original"]').checked = true;
  if (batch) {
    $('#ex-audio-legend').textContent = 'Audio languages';
    $('#ex-subs-legend').textContent = 'Subtitle languages';
    $('#ex-audio').innerHTML = checkList(languageOptions(items, 'audio'));
    $('#ex-subs').innerHTML = checkList(languageOptions(items, 'subs'));
  } else {
    $('#ex-audio-legend').textContent = 'Audio tracks';
    $('#ex-subs-legend').textContent = 'Subtitles';
    $('#ex-audio').innerHTML = checkList(single.audio.map((a) => ({ id: a.id, label: audioLabel(a) })));
    $('#ex-subs').innerHTML = checkList(single.subs.map((u) => ({ id: u.id, label: subLabel(u) })));
  }
  $('#ex-error').hidden = true;
  if (!$('#ex-dir').value) $('#ex-dir').value = '~/Videos';
  $('#sheet').showModal();
  ($('#ex-name-field').hidden ? $('#ex-audio input') : $('#ex-name')).focus();
}

function checked(form, sel) {
  return [...form.querySelectorAll(`${sel} input:checked`)].map((i) => i.value);
}

function batchBodies(form, items) {
  const langs = new Set(checked(form, '#ex-audio'));
  const subLangs = new Set(checked(form, '#ex-subs'));
  return items.map((it) => {
    const audio = it.audio.filter((t) => langs.has(t.lang || '')).map((t) => t.id);
    return {
      title: it.title,
      quality: form.quality.value,
      audio: audio.length ? audio : it.audio.map((t) => t.id),
      subs: it.subs.filter((t) => subLangs.has(t.lang || '')).map((t) => t.id),
      dir: $('#ex-dir').value.trim(),
      filename: nameOf(it, state),
    };
  });
}

async function submitExport(e) {
  e.preventDefault();
  const form = e.target;
  if (!form.reportValidity()) return;
  const items = sheetCtx.items;
  const bodies = items.length > 1
    ? batchBodies(form, items)
    : [{
      title: items[0].title,
      quality: form.quality.value,
      audio: checked(form, '#ex-audio'),
      subs: checked(form, '#ex-subs'),
      dir: $('#ex-dir').value.trim(),
      filename: $('#ex-name').value.trim(),
      ...(sheetCtx.range ? { chapters: [sheetCtx.range.a, sheetCtx.range.b] } : {}),
    }];
  let queued = 0;
  try {
    for (const body of bodies) { await api('POST', '/export', body); queued++; }
    closeSheet();
    if (bodies.length > 1) {
      selected.clear();
      syncPicks();
      notify({ message: `Queued ${bodies.length} exports` });
    }
  } catch (err) {
    // A batch that fails part way keeps the sheet open and says how far it got.
    const msg = bodies.length > 1 ? `Queued ${queued} of ${bodies.length}. Export failed: ${err.message}` : `Export failed: ${err.message}`;
    $('#ex-error').textContent = msg;
    $('#ex-error').hidden = false;
  }
  poll();
}

// Plays the 160 ms ease-in exit, then closes. Reduced motion closes at once.
function closeSheet() {
  const sheet = $('#sheet');
  if (!sheet.open || sheet.classList.contains('closing')) return;
  let fin = false;
  const onEnd = (e) => { if (e.target === sheet) done(); }; // ignore animations on children, e.g. the checkbox tick
  const done = () => {
    if (fin) return;
    fin = true;
    sheet.removeEventListener('animationend', onEnd);
    sheet.classList.remove('closing');
    sheet.close();
  };
  if (reducedMotion) return done();
  sheet.classList.add('closing');
  sheet.addEventListener('animationend', onEnd);
  setTimeout(done, 220); // fallback if the animation never runs
}

function openBatch(titles, opener) {
  const items = titles.map((t) => index.get(t)).filter((it) => it && it.exportable).sort((a, b) => a.title - b.title);
  if (items.length) openSheet({ items, range: null, opener });
}

/* ---------- wiring ---------- */

function wireBody() {
  const body = $('#content');
  body.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    const T = Number(b.dataset.title);
    switch (b.dataset.act) {
      case 'play': play(T, b); break;
      case 'export': openSheet({ items: [index.get(T)], range: null, opener: b }); break;
      case 'details': openPanel(T, b); break;
      case 'toggle': toggleCollection(T, b); break;
      case 'retry': api('POST', '/scan').catch(notify); break;
      case 'clear-filters': clearFilters(); break;
      case 'export-extras': openBatch(extrasTitles(), b); break;
      default:
        if (b.classList.contains('name')) startRename(b);
    }
  });
  body.addEventListener('change', (e) => {
    const el = e.target;
    if (el.name === 'version') {
      movieChoice = Number(el.value);
      renderContent(true);
    } else if (el.id === 'mv-audio' || el.id === 'mv-sub') {
      const sec = el.closest('.movie');
      trackPick.set(Number(sec.dataset.title), { audio: $('#mv-audio', sec).value, sub: $('#mv-sub', sec).value || null });
    } else if (el.dataset.pick) {
      toggleSelect([Number(el.dataset.pick)], el.checked);
    } else if (el.dataset.pickGroup) {
      toggleSelect(index.get(Number(el.dataset.pickGroup)).parts.map((p) => p.title), el.checked);
    }
  });
  body.addEventListener('mouseover', (e) => {
    const r = e.target.closest('.row[data-title]');
    if (r) setHl(Number(r.dataset.title), true);
  });
  body.addEventListener('mouseout', (e) => {
    const r = e.target.closest('.row[data-title]');
    if (r && !r.contains(e.relatedTarget) && !r.contains(document.activeElement)) setHl(Number(r.dataset.title), false);
  });
  body.addEventListener('focusin', (e) => {
    const r = e.target.closest('.row[data-title]');
    if (r) setHl(Number(r.dataset.title), true);
  });
  body.addEventListener('focusout', (e) => {
    const r = e.target.closest('.row[data-title]');
    if (r && !r.contains(e.relatedTarget)) setHl(Number(r.dataset.title), false);
  });
  body.addEventListener('keydown', (e) => {
    const r = e.target.closest('.row[data-title]');
    if (r && e.target === r && e.key === 'Enter') { e.preventDefault(); openPanel(Number(r.dataset.title), r); }
  });
}

function toggleCollection(T, btn) {
  const li = btn.closest('.collection');
  const open = !expanded.has(T);
  if (open) expanded.add(T); else expanded.delete(T);
  btn.setAttribute('aria-expanded', String(open));
  btn.setAttribute('aria-label', `${open ? 'Hide' : 'Show'} parts of ${nameOf(index.get(T), state)}`);
  li.querySelector('.collapse').classList.toggle('open', open);
  li.querySelector('.parts').toggleAttribute('inert', !open);
  lastKey = contentKey(); // the DOM already matches, so the next poll must not rebuild it
}

function toggleSelect(titles, on) {
  titles.forEach((t) => (on ? selected.add(t) : selected.delete(t)));
  syncPicks();
}

function extrasTitles() {
  const d = state.scan.disc;
  return [...new Set(d.extras.flatMap((it) => pickTitles(it)))].filter((t) => index.get(t)?.exportable);
}

function clearFilters() {
  view.q = '';
  view.len = 'all';
  view.sort = 'disc';
  syncToolbar();
  renderContent(true);
}

function wireToolbar() {
  $('#q').addEventListener('input', (e) => { view.q = e.target.value; renderContent(true); });
  $('#sort').addEventListener('change', (e) => { view.sort = e.target.value; renderContent(true); });
  $$('.chip').forEach((c) => c.addEventListener('click', () => { view.len = c.dataset.len; syncToolbar(); renderContent(true); }));
}

function wirePanel() {
  const panel = $('#panel');
  $('#panel-close').addEventListener('click', closePanel);
  panel.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b && b.dataset.act === 'play-ch') { play(Number(b.dataset.title), b, Number(b.dataset.ch)); return; }
    if (b && b.dataset.act === 'export-chapters') {
      const it = index.get(Number(b.dataset.title));
      openSheet({ items: [it], range: chapterRange(), opener: b });
      return;
    }
    if (b && b.dataset.act === 'range-clear') { range = null; renderPanel(true); return; }
    if (b && b.dataset.act === 'export') { openSheet({ items: [index.get(Number(b.dataset.title))], range: null, opener: b }); return; }
    if (b && b.dataset.act === 'play') { play(Number(b.dataset.title), b); return; }
    if (b && b.classList.contains('name')) { startRename(b); return; }
    const li = e.target.closest('li.chapter');
    if (li && !b) pickChapter(Number(li.dataset.title), Number(li.dataset.ch), e.shiftKey);
  });
  panel.addEventListener('keydown', (e) => {
    const li = e.target.closest('li.chapter');
    if (li && e.target === li && e.key === 'Enter') {
      e.preventDefault();
      pickChapter(Number(li.dataset.title), Number(li.dataset.ch), e.shiftKey);
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && panelT != null && !e.defaultPrevented && !$('#sheet').open) closePanel();
  });
}

async function play(T, btn, chapter) {
  const body = { title: T, audio: null, sub: null };
  if (movieVersions().some((v) => v.title === T)) Object.assign(body, movieTracks(T));
  if (chapter) body.chapter = chapter;
  DiscMap.flash(T);
  DiscMap.playSpin();
  const label = btn.textContent;
  btn.textContent = 'Opening mpv';
  setTimeout(() => { btn.textContent = label; }, 1500);
  try { await api('POST', '/play', body); } catch (e) { notify(e); }
}

function wireSelection() {
  $('#sel-clear').addEventListener('click', () => { selected.clear(); syncPicks(); });
  $('#sel-all').addEventListener('click', () => {
    if (!state.scan.disc) return;
    visibleTitles(state.scan.disc).forEach((t) => selected.add(t));
    syncPicks();
  });
  $('#sel-export').addEventListener('click', (e) => openBatch([...selected], e.currentTarget));
}

function wireJobs() {
  $('#jobs').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    const id = b.dataset.job;
    if (b.dataset.act === 'dismiss') {
      dismissed.add(Number(id));
      renderJobs(state);
      return;
    }
    const verb = b.dataset.act === 'cancel' ? 'cancel' : 'reveal';
    api('POST', `/jobs/${id}/${verb}`).catch(notify);
    poll();
  });
}

function wireSheet() {
  const sheet = $('#sheet');
  sheet.addEventListener('close', () => {
    if (sheetOpener && sheetOpener.isConnected) sheetOpener.focus();
  });
  $('#ex-cancel').addEventListener('click', closeSheet);
  // Esc: stop the native close here so the exit animation runs. Keydown is what prevents it; cancel covers other close requests.
  sheet.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); closeSheet(); } });
  sheet.addEventListener('cancel', (e) => { e.preventDefault(); closeSheet(); });
  $('#ex-whole').addEventListener('click', () => {
    sheetCtx.range = null;
    $('#ex-range').hidden = true;
    $('#ex-name').value = nameOf(sheetCtx.items[0], state);
  });
  $('#ex-choose').addEventListener('click', async () => {
    try {
      const r = await api('POST', '/choose-folder', { start: $('#ex-dir').value });
      if (r.dir) $('#ex-dir').value = r.dir;
    } catch (e) { notify(e); }
  });
  $('#export-form').addEventListener('submit', submitExport);
}

/* ---------- main loop ---------- */

function render() {
  for (const t of [...selected]) if (!index.has(t)) selected.delete(t);
  renderHeader(state);
  renderMap(state);
  renderContent(false);
  renderPanel(false);
  renderJobs(state);
  thumbsShown = new Set(state.thumbs.map(String));
  paintThumbs();
}

async function poll() {
  try {
    state = await api('GET', '/state');
    index = state.scan.disc ? indexDisc(state.scan.disc) : new Map();
    render();
  } catch (e) {
    // The backend may be restarting; keep the last view and retry.
  }
}

function start() {
  DiscMap.mount($('#map'));
  wireMapHover();
  wireBody();
  wireToolbar();
  wirePanel();
  wireSelection();
  wireJobs();
  wireSheet();
  $('#eject').addEventListener('click', () => api('POST', '/eject').catch(notify));
  const loop = async () => { await poll(); setTimeout(loop, 1000); };
  loop();
}

start();
})();
