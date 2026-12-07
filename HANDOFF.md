# Handoff — stanovi-scraper (cloud run)

Kratak pregled za novu Claude Code sesiju. Pročitaj ovo umesto cele istorije.

## Šta radi
- `scraper.py` skuplja oglase za prodaju stanova u Beogradu sa 4zida.rs, City Expert
  i Nekretnine.rs, šalje nove oglase koji prolaze kriterijume na Telegram i
  upisuje sve oglase za web stranicu.
- Halo Oglasi blokira serverske IP adrese (403) — radi samo lokalno na Windows
  računaru (`--local`, Task Scheduler, `podesi_automatski.bat`).

## Grana i fajlovi
- Radna grana: `claude/twitter-access-messaging-anytjb` (Vercel production grana).
- `run_cloud.sh` — povuče granu, pokrene `python scraper.py --cloud`, commituje
  `seen_cloud.json` i `web/listings.json` i pushuje na granu (4 pokušaja).
- `seen_cloud.json` — ID-jevi već viđenih oglasa (ne briši, inače stižu duplikati).
- `web/` — statična stranica (index.html + listings.json), Vercel projekat
  `stanovi-beograd` → https://stanovi-beograd.vercel.app (objavljuje se sama na svaki push).
- `config.json` — Telegram kriterijumi: lokacije, max €/m², max cena.

## Okruženje (cloud environment "stanovi-scraper")
- Varijable `TELEGRAM_TOKEN` i `TELEGRAM_CHAT_ID` su u okruženju (ne u repou).
- Vercel token je network secret za api.vercel.com (proxy ga ubacuje sam).
- `--cloud` režim: Telegram i slike idu kroz proxy okruženja; Nekretnine.rs ide
  direktno uz CA bundle iz `REQUESTS_CA_BUNDLE` (kroz proxy vraća 403).

## Zakazani run (svaka 2 sata, u :51 UTC parnih sati)
1. `cd` u repo, `git fetch origin claude/twitter-access-messaging-anytjb`
   i `git checkout -B claude/twitter-access-messaging-anytjb FETCH_HEAD`.
2. Ako `TELEGRAM_TOKEN` ili `TELEGRAM_CHAT_ID` nisu postavljeni — NE pokreći
   (oglasi bi bili označeni kao viđeni bez slanja); samo prijavi.
3. `./run_cloud.sh`, pa proveri da je lokalni HEAD jednak `origin` grani.
4. Prijavi jednim redom: novi oglasi, poslate notifikacije, greške.
Ne menjaj kod u zakazanom runu.
