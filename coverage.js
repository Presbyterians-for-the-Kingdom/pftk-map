// coverage.html: shades each presbytery by the share of its congregations
// PftK has reviewed. Data: data/presbytery_coverage.geojson, rebuilt by the
// sheet sync (scripts/presbytery_coverage.py). Counts only, no churches.
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const fmt = new Intl.NumberFormat('en-US');
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ---------- Visit counts (GoatCounter) ----------
  // Same rules as app.js: only on map.pftk.org, and #skip-count there stops
  // counting in that browser (shared with the map).
  let countOff = location.hostname !== 'map.pftk.org' || navigator.webdriver === true;
  try {
    if (location.hash === '#skip-count') localStorage.setItem('pftk-skip-count', '1');
    if (location.hash === '#count-me') localStorage.removeItem('pftk-skip-count');
    if (localStorage.getItem('pftk-skip-count')) countOff = true;
  } catch {
    // Storage blocked: count as normal.
  }
  if (!countOff) {
    const q = new URLSearchParams({
      p: '/coverage',
      t: 'Presbytery coverage',
      s: [screen.width, screen.height, window.devicePixelRatio || 1].join(','),
      rnd: Math.random().toString(36).slice(2)
    });
    if (document.referrer) q.set('r', document.referrer);
    const url = 'https://pftk-map.goatcounter.com/count?' + q;
    try {
      if (!(navigator.sendBeacon && navigator.sendBeacon(url))) new Image().src = url;
    } catch {
      new Image().src = url;
    }
  }

  // ---------- Shading ----------
  const STEPS = [
    { test: (p) => p === 0, label: 'None yet' },
    { test: (p) => p < 0.1, label: 'Under 10%' },
    { test: (p) => p < 0.25, label: '10–24%' },
    { test: (p) => p < 0.5, label: '25–49%' },
    { test: (p) => p < 1, label: '50–99%' },
    { test: () => true, label: 'All reviewed' }
  ];
  const step = (pct) => STEPS.findIndex((s) => s.test(pct));
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const pctText = (p) => (p > 0 && p < 0.01 ? '<1' : Math.round(p * 100)) + '%';

  // ---------- Map ----------
  const map = L.map('map', { zoomSnap: 0.5, minZoom: 2, worldCopyJump: true });
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 12,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
  }).addTo(map);
  const US_BOUNDS = [[24.5, -124.8], [49.4, -66.9]];
  map.fitBounds(US_BOUNDS);

  const legend = L.control({ position: 'bottomleft' });
  legend.onAdd = () => {
    const div = L.DomUtil.create('div', 'legend');
    div.innerHTML = '<h2>Congregations reviewed</h2><ul>' +
      STEPS.map((s, i) => `<li><span class="swatch s${i}"></span>${s.label}</li>`).join('') + '</ul>';
    return div;
  };
  legend.addTo(map);

  // Two levels share the map: presbyteries (default) and synods, switched
  // with the toggle. ?level=synod opens on synods, so a link can share it.
  const LEVELS = {
    presbytery: { one: 'presbytery', many: 'presbyteries', items: [], layer: null },
    synod: { one: 'synod', many: 'synods', items: [], layer: null }
  };
  let level = new URLSearchParams(location.search).get('level') === 'synod' ? 'synod' : 'presbytery';
  let active = null;
  const items = () => LEVELS[level].items;

  function styleFor(p) {
    return {
      fillColor: css('--c' + step(p.pct)),
      fillOpacity: 0.55,
      color: p === active ? css('--ink') : css('--edge'),
      weight: p === active ? 3 : level === 'synod' ? 1.5 : 1,
      opacity: 1
    };
  }

  function restyle() {
    const layer = LEVELS[level].layer;
    if (layer) layer.eachLayer((l) => l.setStyle(styleFor(l.feature.p)));
  }
  // Theme changes (device setting or the map's saved choice).
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', restyle);

  // Completion wheel: a ring filled to the share reviewed, in that share's
  // shading colour, with the percentage in the middle. Plain SVG attributes
  // (no style="", which the CSP blocks).
  function wheel(pct, size) {
    const r = 15.9155; // circumference 100, so the dash length is the percent
    const filled = Math.max(0, Math.min(100, pct * 100));
    const arc = filled > 0
      ? `<circle class="ring-fg k${step(pct)}" cx="18" cy="18" r="${r}" stroke-dasharray="${filled.toFixed(2)} ${(100 - filled).toFixed(2)}" stroke-dashoffset="25"/>`
      : '';
    return `<svg class="wheel" width="${size}" height="${size}" viewBox="0 0 36 36" role="img" aria-label="${pctText(pct)} reviewed">` +
      `<circle class="ring-bg" cx="18" cy="18" r="${r}"/>${arc}` +
      `<text x="18" y="18" class="ring-text" dominant-baseline="central" text-anchor="middle">${pctText(pct)}</text></svg>`;
  }

  function popupHtml(p) {
    const left = p.total - p.reviewed;
    const title = p.level === 'synod' ? 'Synod of ' + p.name : p.name;
    let html = `<div class="pop"><h3>${esc(title)}</h3><div class="pop-top">${wheel(p.pct, 84)}<dl class="stats">` +
      `<div><dt>Reviewed</dt><dd>${fmt.format(p.reviewed)} of ${fmt.format(p.total)}</dd></div>` +
      `<div><dt>Left to review</dt><dd>${fmt.format(left)}</dd></div>` +
      `<div><dt>On the PftK map</dt><dd>${fmt.format(p.on_map)}</dd></div>` +
      (p.level === 'synod' ? `<div><dt>Presbyteries</dt><dd>${p.presbyteries}</dd></div>` : '') +
      '</dl></div>';
    if (p.level === 'synod') {
      const members = LEVELS.presbytery.items.filter((x) => x.synod === p.name)
        .sort((a, b) => a.pct - b.pct || a.name.localeCompare(b.name));
      if (members.length) {
        html += '<p class="pop-sub">Its presbyteries, least reviewed first</p><ul class="pop-list">' +
          members.map((m) => `<li><button type="button" class="go" data-level="presbytery" data-name="${esc(m.name)}">` +
            `<span class="dot k${step(m.pct)}" aria-hidden="true"></span><span class="pl-name">${esc(m.name)}</span>` +
            `<span class="pl-pct">${pctText(m.pct)}</span></button></li>`).join('') + '</ul>';
      }
      html += `<button type="button" class="drill" data-synod="${esc(p.name)}">Show its presbyteries on the map</button>`;
    } else {
      if (p.spread_out) html += '<p class="pop-sub">Not drawn: its congregations sit across other presbyteries.</p>';
      if (p.synod) {
        html += `<button type="button" class="go drill" data-level="synod" data-name="${esc(p.synod)}">View the Synod of ${esc(p.synod)}</button>`;
      }
    }
    return html + '</div>';
  }

  function select(p, { zoom = false, fromList = false } = {}) {
    const prev = active;
    active = p;
    if (prev && prev.layer) prev.layer.setStyle(styleFor(prev));
    document.querySelectorAll('.row.active').forEach((r) => r.classList.remove('active'));
    const row = document.querySelector(`.row[data-name="${CSS.escape(p.name)}"]`);
    if (row) {
      row.classList.add('active');
      if (!fromList) row.scrollIntoView({ block: 'nearest' });
    }
    if (p.layer) {
      p.layer.setStyle(styleFor(p));
      p.layer.bringToFront();
      // Jump (no animation) so the popup can then pan itself fully into view.
      if (zoom) map.fitBounds(p.layer.getBounds(), { maxZoom: 8, padding: [24, 24], animate: false });
      p.layer.openPopup(zoom ? p.layer.getBounds().getCenter() : undefined);
    }
  }

  // ---------- List ----------
  function renderList() {
    const q = $('filter').value.trim().toLowerCase();
    const sort = $('sort').value;
    const rows = items().filter((p) => !q || p.name.toLowerCase().includes(q) ||
      (p.synod && p.synod.toLowerCase().includes(q)));
    const by = {
      'pct-asc': (a, b) => a.pct - b.pct || b.total - a.total,
      'pct-desc': (a, b) => b.pct - a.pct || b.total - a.total,
      'left-desc': (a, b) => (b.total - b.reviewed) - (a.total - a.reviewed),
      name: (a, b) => a.name.localeCompare(b.name)
    }[sort];
    rows.sort((a, b) => by(a, b) || a.name.localeCompare(b.name));
    const list = $('list');
    if (!rows.length) {
      list.innerHTML = `<li class="empty">No ${LEVELS[level].one} matches that.</li>`;
      return;
    }
    list.innerHTML = rows.map((p) => {
      let note = '';
      if (p.level === 'synod') note = ` · ${p.presbyteries} presbyteries`;
      else if (p.spread_out) note = ' · not drawn: congregations spread across other presbyteries';
      else if (p.synod) note = ` · ${esc(p.synod)}`;
      return `<li><button type="button" class="row${p === active ? ' active' : ''}" data-name="${esc(p.name)}">` +
        `<span class="name">${esc(p.name)}</span><span class="pct">${pctText(p.pct)}</span>` +
        `<span class="detail">${fmt.format(p.reviewed)} of ${fmt.format(p.total)} reviewed${note}</span>` +
        `<span class="mini" aria-hidden="true"><span class="k${step(p.pct)}"></span></span>` +
        '</button></li>';
    }).join('');
    // Widths set here, not in the HTML: the page's CSP blocks style="".
    list.querySelectorAll('.mini span').forEach((bar, i) => {
      bar.style.width = (rows[i].pct * 100).toFixed(1) + '%';
    });
  }

  function renderSummary() {
    const all = items();
    const total = all.reduce((s, p) => s + p.total, 0);
    const reviewed = all.reduce((s, p) => s + p.reviewed, 0);
    const pct = total ? reviewed / total : 0;
    $('overall-wheel').innerHTML = wheel(pct, 72);
    $('overall').innerHTML = `<strong>${pctText(pct)}</strong> of PC(USA) congregations reviewed`;
    const started = all.filter((p) => p.reviewed > 0).length;
    let meta = `${fmt.format(reviewed)} of ${fmt.format(total)} congregations · ` +
      `${started} of ${all.length} ${LEVELS[level].many} started`;
    if (lastModified) meta += ` · updated ${lastModified}`;
    $('meta').textContent = meta;
  }

  // Shows one level: its layer, list, summary and toggle state.
  function setLevel(next, { keepView = false } = {}) {
    level = next;
    active = null;
    map.closePopup();
    for (const [key, lv] of Object.entries(LEVELS)) {
      if (!lv.layer) continue;
      if (key === level) lv.layer.addTo(map);
      else lv.layer.remove();
    }
    restyle();
    document.querySelectorAll('.level button').forEach((b) => {
      b.setAttribute('aria-pressed', String(b.dataset.level === level));
    });
    $('heading-what').textContent = LEVELS[level].one;
    $('filter').placeholder = `Find a ${LEVELS[level].one}`;
    $('filter-label').textContent = `Find a ${LEVELS[level].one}`;
    $('list').setAttribute('aria-label', level === 'synod' ? 'Synods' : 'Presbyteries');
    const url = new URL(location.href);
    if (level === 'synod') url.searchParams.set('level', 'synod');
    else url.searchParams.delete('level');
    history.replaceState(null, '', url);
    if (!keepView) map.fitBounds(US_BOUNDS);
    renderSummary();
    renderList();
  }

  document.querySelectorAll('.level button').forEach((b) => {
    b.addEventListener('click', () => { if (b.dataset.level !== level) setLevel(b.dataset.level, { keepView: true }); });
  });

  // Buttons in a popup: a synod's presbyteries, "Show its presbyteries on
  // the map", and a presbytery's "View the Synod of ...".
  function goTo(levelKey, name) {
    const target = LEVELS[levelKey].items.find((x) => x.name === name);
    if (!target) return;
    if (level !== levelKey) setLevel(levelKey, { keepView: true });
    $('filter').value = '';
    renderList();
    select(target, { zoom: true });
  }

  map.on('popupopen', (e) => {
    const el = e.popup.getElement();
    el.querySelectorAll('.go').forEach((btn) => {
      btn.addEventListener('click', () => goTo(btn.dataset.level, btn.dataset.name));
    });
    const drill = el.querySelector('.drill[data-synod]');
    if (drill) {
      drill.addEventListener('click', () => {
        const synod = LEVELS.synod.items.find((x) => x.name === drill.dataset.synod);
        setLevel('presbytery', { keepView: true });
        $('filter').value = synod.name;
        renderList();
        if (synod.layer) map.fitBounds(synod.layer.getBounds(), { padding: [24, 24] });
      });
    }
  });

  $('list').addEventListener('click', (e) => {
    const btn = e.target.closest('.row');
    if (!btn) return;
    const p = items().find((x) => x.name === btn.dataset.name);
    if (!p) return;
    // On phones the map is above the list: bring it back into view.
    if (window.matchMedia('(max-width: 760px)').matches) $('map').scrollIntoView({ block: 'start' });
    select(p, { zoom: true, fromList: true });
  });
  $('filter').addEventListener('input', renderList);
  $('sort').addEventListener('change', renderList);

  // ---------- Data ----------
  let lastModified = '';

  function buildLevel(key, features) {
    const lv = LEVELS[key];
    lv.items = features.map((f) => {
      const p = { ...f.properties, level: key };
      p.pct = p.total ? p.reviewed / p.total : 0;
      p.feature = f;
      return p;
    });
    lv.layer = L.geoJSON({ type: 'FeatureCollection', features: features.filter((f) => f.geometry) }, {
      style: () => ({}),
      onEachFeature: (f, l) => {
        const p = lv.items.find((x) => x.feature === f);
        l.feature.p = p;
        p.layer = l;
        l.bindPopup(() => popupHtml(p), { autoPanPadding: [16, 16], minWidth: 260, maxWidth: 300 });
        l.bindTooltip(`${esc(p.name)}: ${pctText(p.pct)}`, { sticky: true, direction: 'top' });
        l.on('click', () => select(p));
        l.on('mouseover', () => { if (p !== active) l.setStyle({ weight: 2.5 }); });
        l.on('mouseout', () => { if (p !== active) l.setStyle(styleFor(p)); });
      }
    });
  }

  fetch('data/presbytery_coverage.geojson')
    .then((res) => {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const modified = new Date(res.headers.get('Last-Modified') || '');
      if (!isNaN(modified)) {
        lastModified = modified.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
      }
      return res.json();
    })
    .then((data) => {
      buildLevel('presbytery', data.features);
      buildLevel('synod', data.synods || []);
      // No synods in the file (an older sync): hide the toggle.
      if (!LEVELS.synod.items.length) {
        document.querySelector('.level').hidden = true;
        level = 'presbytery';
      }
      setLevel(level);
    })
    .catch(() => {
      $('overall').textContent = 'Coverage figures could not be loaded. Please try again later.';
    });

  // Theme choice made on the main map applies here too; follow changes to
  // it made in another tab.
  window.addEventListener('storage', (e) => {
    if (e.key !== 'pftk-theme') return;
    if (e.newValue === 'light' || e.newValue === 'dark') document.documentElement.dataset.theme = e.newValue;
    else delete document.documentElement.dataset.theme;
    restyle();
  });
})();
