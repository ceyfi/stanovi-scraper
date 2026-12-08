#!/usr/bin/env python3
"""Jutarnji izveštaj: šta je skrejper radio u poslednjih N sati (podrazumevano 24).

Čita runs_cloud.json (cloud, svaka 2 sata) i runs_local.json (Windows računar,
Halo, svaki sat) i ispisuje pregled u Markdownu, po beogradskom vremenu.
Pokretanje: python izvestaj.py [sati]
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
TZ = ZoneInfo('Europe/Belgrade')
CLOUD_EVERY_H = 2
LOCAL_EVERY_H = 1


def load(name):
    try:
        with open(BASE / name, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def hm(ts):
    return datetime.fromtimestamp(ts, TZ).strftime('%H:%M')


def dm(ts):
    return datetime.fromtimestamp(ts, TZ).strftime('%d.%m. %H:%M')


def eur(n):
    return f"{n:,.0f} €".replace(',', '.') if n else '?'


def gaps(runs, every_h, since, now):
    """Periodi duži od 1.5x intervala bez ijednog run-a."""
    out, prev = [], since
    for r in runs + [{'ts': now}]:
        if r['ts'] - prev > every_h * 3600 * 1.5:
            out.append((prev, r['ts']))
        prev = r['ts']
    return out


def section(title, runs, every_h, since, now):
    lines = [f"### {title}"]
    if not runs:
        lines.append(f"⚠️ **Nijedan run** u ovom periodu.")
        return lines
    new = sum(r.get('new', 0) for r in runs)
    sent = sum(r.get('sent', 0) for r in runs)
    lines.append(f"**{len(runs)} run-ova** · {new} novih oglasa · {sent} poslato na Telegram")
    lines.append("")
    lines.append("| Vreme | Trajanje | Prikupljeno | Novi | Poslato | Problemi |")
    lines.append("|---|---|---|---|---|---|")
    for r in runs:
        scraped = ', '.join(f"{k.replace(' Oglasi', '')} {v}" for k, v in sorted(r.get('scraped', {}).items())) or '—'
        probs = len(r.get('problems') or [])
        lines.append(f"| {hm(r['ts'])} | {r.get('duration', 0)} s | {scraped} | {r.get('new', 0)} | "
                     f"{r.get('sent', 0)} | {'⚠️ ' + str(probs) if probs else '—'} |")
    for a, b in gaps(runs, every_h, since, now):
        lines.append(f"\n⏸️ Pauza bez run-ova: {dm(a)} → {dm(b)}"
                     + (" (računar verovatno ugašen)" if every_h == LOCAL_EVERY_H else ""))
    return lines


def main():
    hours = int(sys.argv[1]) if len(sys.argv) > 1 else 24
    now = int(time.time())
    since = now - hours * 3600
    cloud = sorted((r for r in load('runs_cloud.json') if r.get('ts', 0) >= since), key=lambda r: r['ts'])
    local = sorted((r for r in load('runs_local.json') if r.get('ts', 0) >= since), key=lambda r: r['ts'])
    allruns = cloud + local

    out = [f"## 🏠 Stanovi — izveštaj za poslednjih {hours}h",
           f"{dm(since)} → {dm(now)} (Beograd)", ""]

    sent = [(r['ts'], it) for r in allruns for it in r.get('sent_items') or []]
    drops = [(r['ts'], it) for r in allruns for it in r.get('drops') or []]
    cmds = [(r['ts'], c) for r in allruns for c in r.get('commands') or []]
    probs = [(r['ts'], r.get('mode', ''), p) for r in allruns for p in r.get('problems') or []]

    out.append(f"**Ukratko:** {len(cloud)} cloud run-ova, {len(local)} run-ova na računaru, "
               f"{len(sent)} oglasa poslato na Telegram, {len(drops)} pojeftinjenja, "
               f"{len(probs)} upozorenja/grešaka.")
    out.append("")

    out.append("### 📨 Poslato na Telegram")
    if sent:
        for ts, it in sorted(sent, key=lambda x: x[0]):
            out.append(f"- {hm(ts)} · **{eur(it.get('price'))}** · {it.get('title') or 'Stan'} — "
                       f"{it.get('location') or ''} ([{it.get('source')}]({it.get('url')}))")
    else:
        out.append("Ništa — nijedan novi oglas nije prošao kriterijume.")
    out.append("")

    if drops:
        out.append("### 📉 Pojeftinili")
        for ts, it in drops:
            out.append(f"- {hm(ts)} · ~~{eur(it.get('old'))}~~ → **{eur(it.get('price'))}** · "
                       f"{it.get('title') or 'Stan'} — {it.get('location') or ''} ([link]({it.get('url')}))")
        out.append("")

    if cmds:
        out.append("### 🤖 Telegram komande")
        out += [f"- {hm(ts)} · `{c}`" for ts, c in cmds]
        out.append("")

    out += section(f"☁️ Cloud (4zida, City Expert, Nekretnine — svaka {CLOUD_EVERY_H}h)", cloud, CLOUD_EVERY_H, since, now)
    out.append("")
    out += section("💻 Računar (Halo Oglasi — svaki sat dok je upaljen)", local, LOCAL_EVERY_H, since, now)
    out.append("")

    out.append("### ⚠️ Problemi")
    if probs:
        seen = set()
        for ts, mode, p in probs:
            if p in seen:
                continue
            seen.add(p)
            out.append(f"- {hm(ts)} [{mode}] {p}")
    else:
        out.append("Nema — sve je prošlo bez grešaka.")
    out.append("")

    try:
        with open(BASE / 'web' / 'listings.json', encoding='utf-8') as f:
            web = json.load(f)
        n = len(web.get('listings', []))
        out.append(f"🌐 Sajt: {n} oglasa (+ Halo), ažurirano {dm(web.get('updated', now))} — "
                   "https://stanovi-beograd.vercel.app")
    except (OSError, ValueError):
        pass
    print('\n'.join(out))


if __name__ == '__main__':
    main()
