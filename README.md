# Stanovi Beograd

Skuplja oglase za prodaju stanova u Beogradu, šalje dobre ponude na Telegram
i prikazuje sve oglase na sajtu: https://stanovi-beograd.vercel.app

## Kako radi

| Gde | Šta | Kako |
|---|---|---|
| Claude Code cloud (svaka 2 sata) | 4zida.rs, City Expert, Nekretnine.rs | `./run_cloud.sh` → `scraper.py --cloud` |
| Windows računar (svaki sat) | Halo Oglasi (blokira servere) | `podesi_automatski.bat` → `scraper.py --local` |
| Vercel | sajt iz foldera `web/` | sam se objavi na svaki push na granu |

Oba izvora šalju Telegram poruke za oglase koji prolaze kriterijume iz
`config.json` (lokacije, max €/m², max cena) i 📉 poruke kad oglasu padne cena.

## Sajt

- **Oglasi** — filteri (cena, m², €/m², sobe, opštine), „Pojeftinili“,
  „Ispod proseka“ (u odnosu na medijanu opštine), omiljeni ★ i sakriveni ✕
  (čuvaju se u pregledaču), „Takođe na“ kad je isti stan na više sajtova.
- **Statistika** — medijana €/m² po opštini i dnevni trend.

## Windows podešavanje

```
git pull
podesi_automatski.bat
```

Prebaci repo na granu `claude/twitter-access-messaging-anytjb` i napravi
Task Scheduler zadatak „Stanovi scraper“. Isključivanje: `ukloni_automatski.bat`.
Telegram token i chat ID se ne čuvaju u repou.

## Fajlovi

- `scraper.py` — skrejperi, Telegram, git sync
- `web_export.py` — normalizacija, istorija cena, duplikati, statistika
- `seen_cloud.json` — već viđeni oglasi u cloudu (ne brisati)
- `web/` — sajt (`listings.json`, `listings_halo.json`, `stats.json` pišu skrejperi)
- `HANDOFF.md` — uputstvo za novu Claude sesiju
