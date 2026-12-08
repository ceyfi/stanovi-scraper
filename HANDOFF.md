# Handoff — stanovi-scraper (cloud run)

Kratak pregled za novu Claude Code sesiju. Pročitaj ovo umesto cele istorije.

## Šta radi
- `scraper.py --cloud` skuplja oglase (ceo Beograd) sa 4zida.rs, City Expert
  i Nekretnine.rs, šalje na Telegram nove oglase koji prolaze kriterijume
  i oglase koji su pojeftinili (📉), i upisuje sve u `web/listings.json`
  + dnevnu statistiku u `web/stats.json`.
- Halo Oglasi blokira serverske IP adrese (403) — radi samo na Windows
  računaru: `scraper.py --local` (Task Scheduler preko `podesi_automatski.bat`)
  skuplja samo Halo, šalje Telegram i pushuje `web/listings_halo.json`.
  `--local-all` = stari režim (svi sajtovi, bez sajta).
- `web_export.py` — normalizacija (opština, broj soba, sumnjive cene),
  istorija cena (`price_history`), pad cene, `dup_key` za isti stan na više sajtova.
  Testovi: `python -m pytest -q`.

## Grana i fajlovi
- Radna grana: `claude/twitter-access-messaging-anytjb` (Vercel production grana).
- `run_cloud.sh` — povuče granu, pokrene `python scraper.py --cloud`, commituje
  `seen_cloud.json`, `web/listings.json` i `web/stats.json` i pushuje na granu (4 pokušaja).
- `seen_cloud.json` — ID-jevi već viđenih oglasa (ne briši, inače stižu duplikati).
- `web/` — statična stranica: `index.html` (oglasi, filteri, omiljeni/sakriveni u
  localStorage), `stats.html` (medijana €/m² po opštini + trend), zajednički
  `common.js` (spaja cloud + Halo, duplikati, medijane) i `style.css`. Vercel projekat
  `stanovi-beograd` → https://stanovi-beograd.vercel.app (objavljuje se sama na svaki push).
- `config.json` — podrazumevani kriterijumi; `kriterijumi.json` (ako postoji) ih
  menja — piše ga Telegram komanda `/cena`, `/m2`, `/lokacije` (u cloudu na
  početku runa, lokalno iz `--listen`). `run_cloud.sh` ga commituje.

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
