# Handoff — stanovi-scraper

Pregled celog projekta za novu Claude Code sesiju. Pročitaj ovo umesto cele istorije.
Korisnik: Marko, piše srpski, najčešće sa telefona — odgovaraj kratko, na srpskom.

## Šta je projekat
Skrejper oglasa za prodaju stanova u Beogradu → Telegram poruke za dobre ponude
→ javni sajt https://stanovi-beograd.vercel.app (svi oglasi, mapa, statistika).

## Ko šta radi
| Gde | Kada | Šta | Komanda |
|---|---|---|---|
| Claude cloud (ova sesija, zakazano) | svaka 2 h, :51 UTC parnih sati | 4zida, City Expert, Nekretnine (ceo Beograd) | `./run_cloud.sh` → `scraper.py --cloud` |
| Windows računar (Task Scheduler) | svaki sat, :05, dok je upaljen | samo Halo Oglasi (blokira servere, 403) | `pythonw scraper.py --local` |
| Windows računar (Startup, skriveno) | stalno | Telegram komande odmah | `pythonw scraper.py --listen` |
| Claude cloud (nova sesija) | svako jutro 7:43 Beograd | izveštaj za 24 h | `python izvestaj.py 24` |
| Vercel | na svaki push | sajt iz `web/` | — |

Isti stan se ne javlja dvaput: cloud i računar dele `dup_key` (cena/500 | m² | opština)
preko `web/listings.json` i `web/listings_halo.json`.

## Grana
- Sve je na grani `claude/twitter-access-messaging-anytjb` — to je i Vercel production
  grana i grana na kojoj radi Windows računar. `main` je stari kod; ne prebacivati bez
  dogovora (trebalo bi menjati Vercel, .bat i zakazane zadatke).

## Fajlovi
- `scraper.py` — skrejperi, Telegram (poruke, komande, listener), git sync, run log.
- `web_export.py` — normalizacija (opština, sobe, sumnjive cene), istorija cena,
  pad cene, `dup_key`, dnevna statistika.
- `izvestaj.py` — jutarnji izveštaj iz `runs_cloud.json` + `runs_local.json`.
- `config.json` — podrazumevani kriterijumi (bez tajni; repo je javan).
- `kriterijumi.json` — kriterijumi iz Telegram komandi, imaju prednost nad config.json.
- `seen_cloud.json` / `seen_local.json` (samo na računaru) — viđeni oglasi. Ne brisati.
- `runs_cloud.json` / `runs_local.json` — dnevnik run-ova (7 dana) za izveštaj.
- `web/` — `index.html` (oglasi, filteri, ★ omiljeni / ✕ sakriveni u localStorage),
  `map.html` (Leaflet u `web/vendor/`, CARTO podloga; 4zida nema koordinate),
  `stats.html` (medijana €/m² po opštini + trend), `common.js`, `style.css`;
  podaci `listings.json`, `listings_halo.json`, `stats.json` (pišu skrejperi).
- `podesi_automatski.bat` — Windows: prebaci na granu, pip, Task Scheduler,
  skriveni listener u Startup (`Stanovi Telegram.vbs`). `ukloni_automatski.bat` gasi sve.
- Testovi: `python -m pytest -q` (16 prolazi).

## Telegram
- Poruke: novi oglas koji prolazi kriterijume; 📉 kad match oglasu padne cena.
- Komande: `/kriterijumi`, `/cena 150000` (`bez` = bez limita), `/m2 2000`,
  `/lokacije Zemun, Vračar` | `+X` | `-X` | `sve`, `/svi`, `/svi100`, `/pomoc`.
  Odmah ako radi listener na računaru, inače na sledećem cloud runu.
- Meni komandi je upisan u bota (setMyCommands).

## Okruženje (cloud environment "stanovi-scraper", env_01Axbs7Pz4YHXUcV16UZh5Xd)
- `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` su varijable okruženja (ne u repou!).
- Vercel token = network secret za api.vercel.com. Provera deploya:
  `curl -s "https://api.vercel.com/v6/deployments?projectId=prj_qXFwVotiworJzSOfh90KOc1bGtMR&limit=1"`
- `--cloud`: Telegram/slike kroz proxy; Nekretnine i City Expert direktno
  (CA bundle iz `REQUESTS_CA_BUNDLE`). vercel.app i cdnjs nisu dozvoljeni odavde.
- City Expert linkovi: pravi URL iz `sitemap-published-sale.xml`
  (`/prodaja-nekretnina/beograd/{id}/{slug}`); stari `/prodaja/stan-{id}` daje 404.

## Zakazani zadaci
- `trig_01RkzdQpoNtPBDqenrJEuDBv` — cloud run svaka 2 h (u ovu sesiju). Koraci:
  1. ReadNotifications; 2. ako nema `TELEGRAM_TOKEN`/`TELEGRAM_CHAT_ID` — NE pokreći;
  3. `./run_cloud.sh`, proveri da je lokalni HEAD = origin grana;
  4. jedan red na srpskom: novi oglasi, poslato, greške, sledeći run. Ne menjaj kod.
- `trig_016pwqm78oAVbutyYg1TAj1V` — jutarnji izveštaj 7:43 Beograd, nova sesija,
  samo čita (clone + `izvestaj.py`), push notifikacija.

## Pravila
- Push samo na radnu granu; bez PR-a dok korisnik ne traži.
- Tajne nikad u repo (javan je) i nikad u chat — samo okruženje / network secrets.
- Na Windowsu ništa ne sme da otvara prozor (pythonw, `CREATE_NO_WINDOW` za git).

## Moguće sledeće
- Prebacivanje na `main` (samo ako korisnik traži).
- Koordinate za 4zida (API ih ne daje — možda iz detalja oglasa).
- `/compact` ove sesije da zakazani run troši manje.
