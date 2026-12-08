"""Obrada oglasa za web stranicu (web/) — normalizacija, istorija cena, duplikati.

Koristi ga scraper.py:
  - cloud run (--cloud)  -> web/listings.json       (4zida, City Expert, Nekretnine.rs)
  - lokalni run (--local) -> web/listings_halo.json (Halo Oglasi, samo sa kućnog IP-a)
Stranica (web/index.html) učitava oba fajla i spaja ih.
"""
import json
import re
import statistics
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

# 17 gradskih opština Beograda. Duža imena prva (da "Novi Beograd" ne pojede "Beograd").
DISTRICTS = [
    'Novi Beograd', 'Savski Venac', 'Stari Grad', 'Mladenovac', 'Lazarevac', 'Obrenovac',
    'Barajevo', 'Voždovac', 'Vračar', 'Zvezdara', 'Palilula', 'Rakovica', 'Čukarica',
    'Grocka', 'Surčin', 'Sopot', 'Zemun',
]

# Naselja koja se često pojavljuju bez imena opštine.
NEIGHBORHOODS = {
    'blok': 'Novi Beograd', 'bezanija': 'Novi Beograd', 'ledine': 'Novi Beograd',
    'belvil': 'Novi Beograd', 'tosin bunar': 'Novi Beograd', 'studentski grad': 'Novi Beograd',
    'beograd na vodi': 'Savski Venac', 'senjak': 'Savski Venac', 'dedinje': 'Savski Venac',
    'dorcol': 'Stari Grad', 'skadarlija': 'Stari Grad', 'kosancicev venac': 'Stari Grad',
    'zemun polje': 'Zemun', 'batajnica': 'Zemun', 'altina': 'Zemun', 'galenika': 'Zemun',
    'banovo brdo': 'Čukarica', 'zarkovo': 'Čukarica', 'cerak': 'Čukarica', 'julino brdo': 'Čukarica',
    'konjarnik': 'Voždovac', 'banjica': 'Voždovac', 'braca jerkovic': 'Voždovac', 'medakovic': 'Voždovac',
    'karaburma': 'Palilula', 'visnjicka banja': 'Palilula', 'krnjaca': 'Palilula', 'borca': 'Palilula',
    'mirijevo': 'Zvezdara', 'mali mokri lug': 'Zvezdara', 'bulbulder': 'Zvezdara',
    'kanarevo brdo': 'Rakovica', 'resnik': 'Rakovica', 'labudovo brdo': 'Rakovica',
    'jakovo': 'Surčin', 'becmen': 'Surčin', 'dobanovci': 'Surčin',
    'vracar': 'Vračar', 'neimar': 'Vračar', 'crveni krst': 'Vračar', 'kalenic': 'Vračar',
}

ROOM_WORDS = [  # redosled je bitan: "-iposoban" pre osnovnog oblika
    ('garsonjer', 0.5), ('studio', 0.5),
    ('jednoiposob', 1.5), ('dvoiposob', 2.5), ('troiposob', 3.5), ('cetvoroiposob', 4.5),
    ('jednosob', 1.0), ('dvosob', 2.0), ('trosob', 3.0), ('cetvorosob', 4.0),
    ('petosob', 5.0), ('visesob', 5.0),
]

# Cena/m² van ovog opsega je skoro uvek greška u oglasu (pogrešna cena ili kvadratura).
PPM_MIN, PPM_MAX = 700, 10000


def norm(text):
    text = unicodedata.normalize('NFKD', str(text or '').lower())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return text.replace('đ', 'dj')


_DISTRICTS_NORM = [(norm(d), d) for d in DISTRICTS]


def normalize_district(location):
    """'Bulbulder, Zvezdara opština, Beograd' -> 'Zvezdara'; 'Blok 45' -> 'Novi Beograd'."""
    loc = norm(location)
    if not loc:
        return 'Ostalo'
    # 1) deo koji eksplicitno kaže opštinu ("X opština" / "opština X")
    for part in loc.split(','):
        if 'opstina' in part:
            for dn, d in _DISTRICTS_NORM:
                if dn in part:
                    return d
    # 2) prvo pominjanje neke opštine u tekstu (najraniji pogodak pobeđuje)
    best = None
    for dn, d in _DISTRICTS_NORM:
        m = re.search(r'\b' + re.escape(dn) + r'\b', loc)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), d)
    if best:
        return best[1]
    # 3) poznata naselja
    for key, d in NEIGHBORHOODS.items():
        if re.search(r'\b' + re.escape(key) + r'\b', loc):
            return d
    return 'Ostalo'


def normalize_rooms(rooms, title=''):
    """'3.0' / '3' / '5+' / 'Trosoban stan' / naslov -> 3.0 (ili None)."""
    for text in (rooms, title):
        t = norm(text)
        if not t:
            continue
        m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*\+?\s*', t)
        if m:
            v = float(m.group(1).replace(',', '.'))
            return v if 0 < v <= 10 else None
        for word, v in ROOM_WORDS:
            if word in t:
                return v
    return None


def dup_key(item):
    """Isti stan na više sajtova: ista cena (zaokružena na 500 €), kvadratura (na 1 m²) i opština."""
    if not item.get('price') or not item.get('area'):
        return None
    return f"{round(item['price'] / 500)}|{round(item['area'])}|{item.get('district') or ''}"


def load_listings(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f).get('listings', [])
    except (OSError, ValueError, AttributeError):
        return []


def build_items(all_listings, prev_items, match_fn, now=None):
    """Napravi stavke za web od sirovih oglasa. Vraća (items, drops).

    drops = lista (item, stara_cena) za oglase kojima je cena pala od prošlog runa.
    """
    now = int(now or time.time())
    prev = {p['id']: p for p in prev_items if p.get('id')}
    fields = ('id', 'title', 'location', 'price', 'area', 'price_per_m2', 'rooms', 'url', 'source', 'image')
    items, drops, ids = [], [], set()
    for l in all_listings:
        lid = l.get('id')
        if not lid or lid in ids:
            continue
        ids.add(lid)
        item = {k: l.get(k) for k in fields}
        if l.get('lat') and l.get('lng'):
            item['lat'], item['lng'] = round(l['lat'], 5), round(l['lng'], 5)
        old = prev.get(lid, {})
        item['first_seen'] = old.get('first_seen') or now
        item['district'] = normalize_district(l.get('location'))
        item['rooms_n'] = normalize_rooms(l.get('rooms'), l.get('title'))
        ppm = item.get('price_per_m2')
        item['suspicious'] = bool(ppm) and not (PPM_MIN <= ppm <= PPM_MAX)
        item['match'] = bool(match_fn(l))

        # Istorija cena: [[timestamp, cena], ...] — novi unos samo kad se cena promeni
        history = [h for h in (old.get('price_history') or []) if isinstance(h, list) and len(h) == 2]
        old_price = history[-1][1] if history else old.get('price')
        price = item.get('price')
        if not history and old_price:
            history = [[old.get('first_seen') or now, old_price]]
        if price and (not history or history[-1][1] != price):
            history.append([now, price])
        item['price_history'] = history[-20:]
        if price and old_price and price < old_price:
            drops.append((item, old_price))
        item['dup_key'] = dup_key(item)
        items.append(item)
    items.sort(key=lambda x: x['first_seen'], reverse=True)
    return items, drops


def write_listings(path, items, meta):
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    data = {'updated': int(time.time()), **meta, 'listings': items}
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))


def update_stats_history(path, items, now=None):
    """Dnevni presek: medijana €/m² i broj oglasa po opštini (današnji dan se prepisuje)."""
    path = Path(path)
    try:
        with open(path, encoding='utf-8') as f:
            hist = json.load(f)
    except (OSError, ValueError):
        hist = {}
    days = hist.get('days', {})
    by = {}
    for it in items:
        if it.get('suspicious') or not it.get('price_per_m2') or it.get('district') == 'Ostalo':
            continue
        by.setdefault(it['district'], []).append(it['price_per_m2'])
    day = datetime.fromtimestamp(now or time.time(), tz=timezone.utc).strftime('%Y-%m-%d')
    days[day] = {d: {'median': round(statistics.median(v)), 'count': len(v)}
                 for d, v in sorted(by.items()) if len(v) >= 3}
    allv = [x for v in by.values() for x in v]
    if allv:
        days[day]['Beograd'] = {'median': round(statistics.median(allv)), 'count': len(allv)}
    # čuvaj poslednjih 365 dana
    days = dict(sorted(days.items())[-365:])
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'updated': int(now or time.time()), 'days': days}, f, ensure_ascii=False, separators=(',', ':'))


def format_drop_message(item, old_price):
    pct = (old_price - item['price']) / old_price * 100
    lines = [
        f"📉 <b>Pojeftinio {old_price - item['price']:,.0f} € (−{pct:.0f}%)</b>".replace(',', '.'),
        f"🏠 {item.get('title') or 'Stan'}",
        f"📍 {item.get('location') or ''}",
        f"💶 <s>{old_price:,.0f} €</s> → <b>{item['price']:,.0f} €</b>".replace(',', '.'),
    ]
    if item.get('area'):
        lines.append(f"📐 {item['area']} m²")
    if item.get('price_per_m2'):
        lines.append(f"📊 {item['price_per_m2']:,.0f} €/m²".replace(',', '.'))
    lines.append(f"🔗 {item.get('url') or ''}")
    lines.append(f"🕐 {item.get('source') or ''}")
    return '\n'.join(lines)
