---
name: google-flow-veo
description: Pravljenje AI videa preko Google Flow (Veo modeli) kroz korisnikov browser i njegov Google nalog — bez API-ja. Koristi kad korisnik traži da se napravi video, scena ili klip "na Veo-u", "u Flow-u" ili generalno AI video od opisa.
---

# Google Flow / Veo skill

Video se pravi u Google Flow (https://labs.google/fx/tools/flow) preko
**browser** skill-a (`python ~/.claude/skills/browser/browser.py`, dalje `B`).
Generisanje troši kredite sa korisnikovog Google naloga (AI Pro/Ultra ili besplatni krediti).

## 1. Pre početka (sa korisnikom)

Razjasni i potvrdi pre generisanja:
- šta je u sceni (ko/šta, radnja, okruženje, svetlo, kamera, stil), trajanje, format
  (16:9 horizontalno ili 9:16 za telefon/reels), da li treba zvuk/dijalog;
- koliko verzija (default: 1 — svaka verzija troši kredite).

Napiši prompt NA ENGLESKOM (Veo ga najbolje razume), konkretno i vizuelno:
`[kadar/kamera], [subjekat + radnja], [okruženje], [svetlo/atmosfera], [stil], [zvuk]`.
Primer: "Slow dolly-in, a grey cat playing a grand piano on a rooftop at night,
city lights bokeh behind, soft moonlight, cinematic, gentle piano music."
Pokaži prompt korisniku pre generisanja.

## 2. Otvaranje Flow-a

1. `B status` / `B start`
2. `B goto https://labs.google/fx/tools/flow`
3. `B snapshot`. Ako vidiš Google prijavu ili "Sign in": STANI i reci korisniku da se
   prijavi u otvorenom prozoru browsera. Posle potvrde ponovo `B snapshot`.

## 3. Generisanje

Flow interfejs se često menja — NE pretpostavljaj raspored, oslanjaj se na snapshot
(tekst dugmadi) i po potrebi screenshot. Tipičan tok:
1. Novi projekat ("New project" / "+").
2. Režim "Text to Video" (ako postoji izbor; za animiranje slike "Frames to Video"/"Ingredients").
3. Podešavanja (ikonica podešavanja/tune pored polja): model (Veo — uzmi "Fast" verziju
   ako korisnik želi manji trošak), format 16:9 ili 9:16, broj izlaza = koliko je traženo.
4. Upiši prompt u glavno tekstualno polje: `B type N "prompt"`.
5. Klik na dugme za slanje/generisanje (strelica / "Generate" / "Create").

## 4. Čekanje

Generisanje traje ~1–5 min. Proveravaj na ~20 s sa `B snapshot` (ili `B videos`),
najviše ~10 min. Ako se pojavi greška (npr. odbijen prompt zbog pravila, nema kredita),
prenesi korisniku tačan tekst greške i predloži izmenu — ne ponavljaj isti prompt naslepo.

## 5. Preuzimanje i provera

1. Kada se video pojavi: `B videos`, pa
   `B save-video --index N --out ~/Videos/flow/<kratko-ime>.mp4`.
2. Ako `save-video` ne uspe: probaj Flow-ovo dugme za preuzimanje (ikonica strelice
   nadole na videu, ponekad tek na hover/klik videa) — fajl ide u Downloads folder browser profila.
3. Proveri fajl: veličina > 100 KB; ako postoji `ffprobe`, proveri trajanje.
4. Napravi screenshot kao kontrolu: `B screenshot ~/Videos/flow/<ime>.png`, pogledaj ga.
5. Korisniku vrati: putanju do videa, korišćen prompt i šta bi se moglo poboljšati.

## Više scena

Za priču od više scena: napravi listu scena (svaka 1 prompt, isti opis likova i stila
radi doslednosti), potvrdi listu sa korisnikom, generiši redom, sačuvaj kao
`scena01.mp4`, `scena02.mp4`... Ako je `ffmpeg` instaliran i korisnik želi jedan fajl:
spoji ih (`ffmpeg -f concat`).
