/* Disc map: rings, reading layer, laser pickup, and the one rAF loop that turns the disc. */
const DiscMap = (() => {
  const G = { hole: 22, ri: 30, ro: 160 };
  const C = 170;
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
  let root = null, rotor = null, pick = null, readG = null, dot = null, halo = null;
  let discId, cap = 1, angle = 0, vScan = 0, vExport = 0, playT0 = null, scanning = false, reading = false;
  let raf = 0, last = 0;

  const ringR = (s, c) => Math.sqrt(G.ri * G.ri + (G.ro * G.ro - G.ri * G.ri) * s / c);

  // An annulus covering radii r0..r1, drawn as a circle with stroke = band width.
  function annulus(cls, r0, r1, attrs = '') {
    const w = Math.max(r1 - r0, 1.5);
    const r = (r0 + r1) / 2;
    // Load moment: inner rings draw first, the whole stagger spans 400 ms (+200 ms each).
    const d = Math.max(0, Math.round(400 * (r - G.ri) / (G.ro - G.ri)));
    return `<circle class="${cls}" cx="${C}" cy="${C}" r="${r.toFixed(2)}" style="--w:${w.toFixed(2)}px;--d:${d}ms" ${attrs}/>`;
  }

  function ringsMarkup(d) {
    const out = [];
    if (d.usedSectors < cap) out.push(annulus('unwritten', ringR(d.usedSectors, cap), G.ro));
    const ring = (it, cls) => it.extents.forEach(([a, b]) => {
      out.push(annulus(`ring ${cls}`, ringR(a, cap), ringR(b + 1, cap), `data-title="${it.title}"`));
    });
    if (d.movie) { ring(d.movie.main, 'movie'); d.movie.versions.forEach((v) => ring(v, 'movie')); }
    d.extras.forEach((it) => {
      ring(it, it.type === 'collection' ? 'collection' : 'item');
      (it.parts || []).forEach((p) => ring(p, 'item'));
    });
    d.other.forEach((it) => ring(it, 'item'));
    return out.join('');
  }

  function markup(d) {
    const rings = d ? ringsMarkup(d) : '';
    return `<div class="disc-spin"><div class="surface"></div>
      <svg class="rot" viewBox="0 0 340 340" aria-hidden="true">
        ${rings}
        <g class="reading"></g>
        <circle class="hole" cx="${C}" cy="${C}" r="${G.hole}"/>
        <circle class="hub" cx="${C}" cy="${C}" r="26"/>
        <circle class="edge" cx="${C}" cy="${C}" r="${G.hole}"/>
        <circle class="edge" cx="${C}" cy="${C}" r="${G.ri}"/>
        <circle class="edge" cx="${C}" cy="${C}" r="164"/>
      </svg></div>
      <svg class="pickup-layer" viewBox="0 0 340 340" aria-hidden="true">
        <g class="pickup"><circle class="halo" cx="${C + G.ri}" cy="${C}" r="8"/><circle class="dot" cx="${C + G.ri}" cy="${C}" r="3.4"/></g>
      </svg>
      <div class="tip" hidden></div>`;
  }

  function refs() {
    rotor = root.querySelector('.disc-spin');
    pick = root.querySelector('.pickup-layer');
    readG = root.querySelector('.reading');
    dot = pick.querySelector('.dot');
    halo = pick.querySelector('.halo');
  }

  function mount(el) {
    root = el;
    root.innerHTML = markup(null);
    refs();
  }

  // Rebuilds the disc only when the disc itself changes; the caller handles the draw-in.
  function setDisc(d) {
    const id = d ? d.id : null;
    root.classList.toggle('is-empty', !d);
    if (id === discId) return;
    discId = id;
    cap = d ? d.capacitySectors : 1;
    root.innerHTML = markup(d);
    refs();
    angle = 0;
    rotor.style.transform = '';
    if (d) {
      root.classList.remove('drawin');
      void root.offsetWidth;
      root.classList.add('drawin');
      setTimeout(() => root.classList.remove('drawin'), 1200);
    }
  }

  // Called on every poll: only a real start wakes the rAF loop.
  function setScanning(on) {
    if (on && !scanning) kick();
    scanning = on;
  }

  function readArcs(item, progress) {
    if (!item.extents.length) return { arcs: [], head: 0 };
    const total = item.extents.reduce((n, [a, b]) => n + (b - a + 1), 0);
    let left = progress * total;
    const arcs = [];
    let head = item.extents[0][0];
    for (const [a, b] of item.extents) {
      const len = b - a + 1;
      if (left >= len) { arcs.push([a, b + 1]); head = b + 1; left -= len; continue; }
      if (left > 0) { arcs.push([a, a + left]); head = a + left; }
      else head = a;
      break;
    }
    return { arcs, head };
  }

  // item = the title being read, or null. progress is 0..1 of that title.
  function setReading(item, progress = 0) {
    const was = reading;
    reading = !!item;
    root.querySelectorAll('.ring.running').forEach((el) => el.classList.remove('running'));
    readG.innerHTML = '';
    pick.classList.toggle('on', reading);
    if (!item) return;
    root.querySelectorAll(`.ring[data-title="${item.title}"]`).forEach((el) => el.classList.add('running'));
    const { arcs, head } = readArcs(item, progress);
    readG.innerHTML = arcs.map(([a, b]) => annulus('read', ringR(a, cap), ringR(b, cap))).join('');
    const r = ringR(head, cap);
    dot.setAttribute('cx', C + r);
    halo.setAttribute('cx', C + r);
    if (!was) kick();
  }

  // Pinned title: a faint laser fill over its bands plus crisp laser edges at each band's inner and outer radius.
  function setPinned(title) {
    const cur = root.querySelector('.ring.pinned');
    if ((cur ? Number(cur.dataset.title) : null) === (title ?? null)) return;
    root.querySelectorAll('.ring.pinned').forEach((el) => el.classList.remove('pinned'));
    root.querySelectorAll('.pin-edge').forEach((el) => el.remove());
    if (title == null) return;
    const svg = root.querySelector('svg.rot');
    root.querySelectorAll(`.ring[data-title="${title}"]`).forEach((el) => {
      el.classList.add('pinned');
      const r = Number(el.getAttribute('r'));
      const w = parseFloat(el.style.getPropertyValue('--w'));
      [r - w / 2, r + w / 2].forEach((rr) => {
        const c = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
        c.setAttribute('class', 'pin-edge');
        c.setAttribute('cx', C);
        c.setAttribute('cy', C);
        c.setAttribute('r', rr.toFixed(2));
        svg.appendChild(c);
      });
    });
  }

  function flash(title) {
    if (reducedMotion) return;
    root.querySelectorAll(`.ring[data-title="${title}"]`).forEach((el) => {
      el.classList.remove('flash');
      void el.getBoundingClientRect();
      el.classList.add('flash');
      setTimeout(() => el.classList.remove('flash'), 700);
    });
  }

  // Spin-up to ~2 rev/s over 600 ms, then coast to a stop over ~1.4 s.
  function playSpin() {
    if (reducedMotion) return;
    playT0 = performance.now();
    kick();
  }

  function playSpeed(now) {
    if (playT0 === null) return 0;
    const e = (now - playT0) / 1000;
    if (e < 0.6) return 2 * (e / 0.6) ** 2;
    if (e < 2) return 2 * (1 - (e - 0.6) / 1.4) ** 2;
    playT0 = null;
    return 0;
  }

  function tick(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    vScan += ((scanning ? 0.3 : 0) - vScan) * (1 - Math.exp(-dt / 0.6));
    vExport += ((reading ? 0.25 : 0) - vExport) * (1 - Math.exp(-dt / 0.8));
    const v = Math.max(playSpeed(now), vExport, vScan);
    angle = (angle + v * 360 * dt) % 360;
    rotor.style.transform = `rotate(${angle.toFixed(2)}deg)`;
    raf = v > 0.002 || playT0 !== null ? requestAnimationFrame(tick) : 0;
  }

  function kick() {
    if (raf || reducedMotion || !rotor) return;
    last = performance.now();
    raf = requestAnimationFrame(tick);
  }

  return { mount, setDisc, setScanning, setReading, setPinned, flash, playSpin };
})();
