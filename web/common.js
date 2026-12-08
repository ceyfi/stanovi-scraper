// Zajedničko za index.html i stats.html
const $ = (id) => document.getElementById(id);
const DAY = 86400;
const fmt = (n) => n == null ? '' : Math.round(n).toLocaleString('sr-RS');

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function safeUrl(u) { return /^https:\/\//.test(u || '') ? u : '#'; }
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 3600) return 'pre ' + Math.max(1, Math.round(s / 60)) + ' min';
  if (s < DAY) return 'pre ' + Math.round(s / 3600) + ' h';
  return 'pre ' + Math.round(s / DAY) + ' d';
}
function dateStr(ts) {
  return new Date(ts * 1000).toLocaleDateString('sr-RS', { day: 'numeric', month: 'numeric', year: '2-digit' });
}

// localStorage može da baci izuzetak (privatni prozor) — stranica radi i bez njega
const store = {
  get(k, def) { try { const v = localStorage.getItem(k); return v == null ? def : JSON.parse(v); } catch (e) { return def; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
};

function median(arr) {
  const a = arr.slice().sort((x, y) => x - y);
  const m = a.length >> 1;
  return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
}

async function getJson(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(url + ' ' + r.status);
  return r.json();
}

// Učitaj cloud oglase + Halo (sa kućnog računara), spoji duplikate, izračunaj
// pad cene i odstupanje od medijane €/m² u opštini.
async function loadData() {
  const [main, halo] = await Promise.all([
    getJson('listings.json'),
    getJson('listings_halo.json').catch(() => null),
  ]);
  const raw = [...main.listings, ...(halo ? halo.listings : [])];
  raw.forEach((l) => {
    l.district = l.district || (l.location || '').split(',')[0].trim() || 'Ostalo';
    const h = l.price_history || [];
    if (h.length > 1 && l.price && l.price < h[0][1]) {
      l.drop = { from: h[0][1], amount: h[0][1] - l.price, pct: Math.round((h[0][1] - l.price) / h[0][1] * 100) };
    }
  });

  // Duplikati: isti stan na više sajtova -> jedna kartica (najstariji oglas), ostali u "Takođe na"
  const groups = new Map();
  const listings = [];
  raw.sort((a, b) => a.first_seen - b.first_seen).forEach((l) => {
    const g = l.dup_key && groups.get(l.dup_key);
    if (g) {
      if (l.source !== g.source && !(g.also || []).some((a) => a.source === l.source)) {
        (g.also = g.also || []).push({ source: l.source, url: l.url });
      }
      g.match = g.match || l.match;
      if (!g.image && l.image) g.image = l.image;
      if (!g.lat && l.lat) { g.lat = l.lat; g.lng = l.lng; }
      if (!g.drop && l.drop) g.drop = l.drop;
      return;
    }
    if (l.dup_key) groups.set(l.dup_key, l);
    listings.push(l);
  });

  // Medijana €/m² po opštini (bez sumnjivih cena), pa odstupanje svakog oglasa
  const by = {};
  listings.forEach((l) => {
    if (!l.suspicious && l.price_per_m2 && l.district !== 'Ostalo') (by[l.district] = by[l.district] || []).push(l.price_per_m2);
  });
  const medians = {};
  Object.entries(by).forEach(([d, v]) => { if (v.length >= 3) medians[d] = { median: median(v), count: v.length }; });
  listings.forEach((l) => {
    const m = medians[l.district];
    if (m && l.price_per_m2 && !l.suspicious) {
      l.avg = m.median;
      l.vsavg = Math.round((l.price_per_m2 - m.median) / m.median * 100);
    }
  });

  return {
    listings, medians,
    meta: main,
    updated: main.updated,
    updatedHalo: halo ? halo.updated : null,
  };
}

// Plutajuća oznaka "Oglasi i cene ažurirani ..." (dole desno)
function showUpdated(updated, updatedHalo) {
  const el = $('updated');
  if (!el) return;
  const tick = () => {
    $('updAt').textContent = new Date(updated * 1000).toLocaleString('sr-RS',
      { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });
    $('updAgo').textContent = '(' + ago(updated) + ')';
    el.title = updatedHalo ? `Halo Oglasi: ${ago(updatedHalo)}` : 'Halo Oglasi: još nisu stigli sa računara';
    // Cloud run je svaka 2 sata; posle 3 sata bez osvežavanja tačka postaje narandžasta
    el.classList.toggle('stale', Date.now() / 1000 - updated > 3 * 3600);
  };
  tick(); setInterval(tick, 60000);
  el.hidden = false;
}
