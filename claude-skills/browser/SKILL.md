---
name: browser
description: Upravljanje pravim browserom (Brave ili Chrome) na ovom računaru — otvaranje stranica, klikanje, upisivanje teksta, čekanje, screenshot i preuzimanje videa sa stranice. Koristi kad korisnik traži da se nešto uradi na nekom sajtu "u browseru", ili kad drugi skill (npr. google-flow-veo) kaže da koristi browser skill.
---

# Browser skill

Skripta: `~/.claude/skills/browser/browser.py` (u daljem tekstu `B`).
Pokreće se sa: `python ~/.claude/skills/browser/browser.py <komanda>`

Browser radi sa POSEBNIM profilom (`~/.claude-browser-profile`), odvojenim od
korisnikovog svakodnevnog browsera. Prijave (Google itd.) se pamte u tom profilu.

## Postupak

1. `B status` → ako ne radi: `B start` (bira Brave, pa Chrome; ili `--browser brave|chrome|PUTANJA`).
2. `B goto URL`
3. `B snapshot` → dobiješ listu elemenata `[N] tip "tekst"` i tekst stranice.
4. Radi sa brojevima iz POSLEDNJEG snapshot-a:
   - `B click N` ili `B click-text "Tekst dugmeta"`
   - `B type N "tekst"` (dodaj `--enter` za Enter)
   - `B press Enter|Escape|Tab`
5. Posle svake akcije koja menja stranicu ponovo `B snapshot` — brojevi se menjaju.
6. Za duge operacije: `B wait-text "tekst" --timeout 300`, ili ponavljaj snapshot na 15–30 s.
7. Ako nešto nije jasno iz teksta: `B screenshot shot.png`, pa pogledaj sliku (Read alat).
8. Video sa stranice: `B videos` (spisak), `B save-video --index N --out putanja.mp4`.
9. Više tabova: `B tabs`, `B tab N`.

## Pravila

- **Nikad ne upisuj lozinke niti kodove za prijavu.** Ako sajt traži login, reci
  korisniku da se sam prijavi u otvorenom prozoru browsera, sačekaj da potvrdi, pa nastavi.
- Ne kupuj, ne plaćaj i ne prihvataj uslove korišćenja bez izričitog odobrenja korisnika.
- Ne zatvaraj browser na kraju — korisnik ga možda koristi; prijava ostaje sačuvana.
- Ako `start` javi da browser ne odgovara: verovatno je već otvoren isti profil bez
  debug porta — zamoli korisnika da zatvori taj prozor.
- Ako fali Playwright: `pip install playwright` (NE treba `playwright install`, koristi se instalirani Brave/Chrome).
