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

  let presbyteries = [];
  let layer = null;
  let active = null;

  function styleFor(p) {
    return {
      fillColor: css('--c' + step(p.pct)),
      fillOpacity: 0.78,
      color: p === active ? css('--ink') : css('--edge'),
      weight: p === active ? 3 : 1,
      opacity: 1
    };
  }

  function restyle() {
    if (layer) layer.eachLayer((l) => l.setStyle(styleFor(l.feature.p)));
  }
  // Theme changes (device setting or the map's saved choice).
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', restyle);

  function popupHtml(p) {
    const left = p.total - p.reviewed;
    return `<div class="pop"><h3>${esc(p.name)}</h3>` +
      `<p><strong>${pctText(p.pct)} reviewed</strong> · ${fmt.format(p.reviewed)} of ${fmt.format(p.total)} congregations</p>` +
      `<p>${left ? fmt.format(left) + ' left to review' : 'Every congregation reviewed'}</p>` +
      `<p>${fmt.format(p.on_map)} on the PftK map</p></div>`;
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
      if (zoom) map.fitBounds(p.layer.getBounds(), { maxZoom: 8, padding: [24, 24] });
      p.layer.openPopup(zoom ? p.layer.getBounds().getCenter() : undefined);
    }
  }

  // ---------- List ----------
  function renderList() {
    const q = $('filter').value.trim().toLowerCase();
    const sort = $('sort').value;
    const rows = presbyteries.filter((p) => !q || p.name.toLowerCase().includes(q));
    const by = {
      'pct-asc': (a, b) => a.pct - b.pct || b.total - a.total,
      'pct-desc': (a, b) => b.pct - a.pct || b.total - a.total,
      'left-desc': (a, b) => (b.total - b.reviewed) - (a.total - a.reviewed),
      name: (a, b) => a.name.localeCompare(b.name)
    }[sort];
    rows.sort((a, b) => by(a, b) || a.name.localeCompare(b.name));
    const list = $('list');
    if (!rows.length) {
      list.innerHTML = '<li class="empty">No presbytery matches that.</li>';
      return;
    }
    list.innerHTML = rows.map((p) => {
      const note = p.spread_out ? ' · not drawn: congregations spread across other presbyteries' : '';
      return `<li><button type="button" class="row${p === active ? ' active' : ''}" data-name="${esc(p.name)}">` +
        `<span class="name">${esc(p.name)}</span><span class="pct">${pctText(p.pct)}</span>` +
        `<span class="detail">${fmt.format(p.reviewed)} of ${fmt.format(p.total)} reviewed${note}</span>` +
        '<span class="mini" aria-hidden="true"><span></span></span>' +
        '</button></li>';
    }).join('');
    // Widths set here, not in the HTML: the page's CSP blocks style="".
    list.querySelectorAll('.mini span').forEach((bar, i) => {
      bar.style.width = (rows[i].pct * 100).toFixed(1) + '%';
    });
  }

  $('list').addEventListener('click', (e) => {
    const btn = e.target.closest('.row');
    if (!btn) return;
    const p = presbyteries.find((x) => x.name === btn.dataset.name);
    if (p) select(p, { zoom: true, fromList: true });
  });
  $('filter').addEventListener('input', renderList);
  $('sort').addEventListener('change', renderList);

  // ---------- Data ----------
  fetch('data/presbytery_coverage.geojson')
    .then((res) => {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const modified = res.headers.get('Last-Modified');
      return res.json().then((data) => ({ data, modified }));
    })
    .then(({ data, modified }) => {
      presbyteries = data.features.map((f) => {
        const p = { ...f.properties };
        p.pct = p.total ? p.reviewed / p.total : 0;
        p.feature = f;
        return p;
      });

      const drawn = data.features.filter((f) => f.geometry);
      layer = L.geoJSON({ type: 'FeatureCollection', features: drawn }, {
        style: (f) => styleFor(presbyteries.find((p) => p.feature === f)),
        onEachFeature: (f, l) => {
          const p = presbyteries.find((x) => x.feature === f);
          l.feature.p = p;
          p.layer = l;
          l.bindPopup(() => popupHtml(p), { autoPanPadding: [24, 24] });
          l.bindTooltip(`${esc(p.name)}: ${pctText(p.pct)}`, { sticky: true, direction: 'top' });
          l.on('click', () => select(p));
          l.on('mouseover', () => { if (p !== active) l.setStyle({ weight: 2.5 }); });
          l.on('mouseout', () => { if (p !== active) l.setStyle({ weight: 1 }); });
        }
      });
      // Restyle once the sheet colours are computed (theme.js has run).
      layer.addTo(map);
      restyle();

      const total = presbyteries.reduce((s, p) => s + p.total, 0);
      const reviewed = presbyteries.reduce((s, p) => s + p.reviewed, 0);
      const pct = total ? reviewed / total : 0;
      $('overall').innerHTML = `<strong>${pctText(pct)}</strong> of PC(USA) congregations reviewed`;
      $('overall-bar').style.width = (pct * 100).toFixed(1) + '%';
      const started = presbyteries.filter((p) => p.reviewed > 0).length;
      let meta = `${fmt.format(reviewed)} of ${fmt.format(total)} congregations · ` +
        `${started} of ${presbyteries.length} presbyteries started`;
      if (modified) {
        const d = new Date(modified);
        if (!isNaN(d)) meta += ` · updated ${d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}`;
      }
      $('meta').textContent = meta;
      renderList();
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
