#!/usr/bin/env python3
"""
Upravljanje pravim browserom (Brave / Chrome) za Claude Code.

Browser se pokreće kao OBIČAN program (ne kao Playwright "test" browser),
sa posebnim profilom i uključenim remote debugging portom. Zato Google
login radi normalno, a prijava ostaje zapamćena između pokretanja.
Svaka komanda se kratko poveže na taj browser, uradi jednu stvar i izađe.

Komande:
  start [--browser brave|chrome|PUTANJA] [--headless]   pokreni browser
  status                                                 da li browser radi
  goto URL                                               otvori stranicu
  snapshot [--max-text N]                                spisak elemenata [N] + tekst stranice
  click N | click-text "TEKST"                           klikni element
  type N "TEKST" [--enter]                               upiši tekst u polje
  press TASTER                                           npr. Enter, Escape, Tab
  wait-text "TEKST" [--timeout SEK]                      čekaj da se tekst pojavi
  screenshot [FAJL]                                      slika ekrana (default screenshot.png)
  videos                                                 spisak <video> elemenata na stranici
  save-video [--index N] [--out FAJL]                    sačuvaj video sa stranice
  eval "JS"                                              izvrši JavaScript (napredno)
  tabs | tab N                                           spisak tabova / prebaci na tab
"""

import argparse
import base64
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PORT = int(os.environ.get('CLAUDE_BROWSER_PORT', '9222'))
CDP_URL = f'http://127.0.0.1:{PORT}'
PROFILE_DIR = Path(os.environ.get('CLAUDE_BROWSER_PROFILE',
                                  Path.home() / '.claude-browser-profile'))
STATE_FILE = PROFILE_DIR / 'claude_active_tab.txt'

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def find_browser(choice):
    if choice and Path(choice).exists():
        return choice
    pf = os.environ.get('PROGRAMFILES', r'C:\Program Files')
    pf86 = os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')
    local = os.environ.get('LOCALAPPDATA', '')
    candidates = {
        'brave': [
            rf'{pf}\BraveSoftware\Brave-Browser\Application\brave.exe',
            rf'{pf86}\BraveSoftware\Brave-Browser\Application\brave.exe',
            rf'{local}\BraveSoftware\Brave-Browser\Application\brave.exe',
            '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
            shutil.which('brave-browser') or '', shutil.which('brave') or '',
        ],
        'chrome': [
            rf'{pf}\Google\Chrome\Application\chrome.exe',
            rf'{pf86}\Google\Chrome\Application\chrome.exe',
            rf'{local}\Google\Chrome\Application\chrome.exe',
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            shutil.which('google-chrome') or '', shutil.which('chromium') or '',
        ],
    }
    order = [choice] if choice in candidates else ['brave', 'chrome']
    for name in order:
        for path in candidates[name]:
            if path and Path(path).exists():
                return path
    return None


def browser_running():
    try:
        with urllib.request.urlopen(f'{CDP_URL}/json/version', timeout=2) as r:
            return json.load(r)
    except Exception:
        return None


def cmd_start(args):
    info = browser_running()
    if info:
        print(f"Browser već radi: {info.get('Browser')}")
        return
    exe = find_browser(args.browser)
    if not exe:
        sys.exit('GREŠKA: nisam našao Brave ni Chrome. Navedi putanju: start --browser "C:\\...\\brave.exe"')
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [exe, f'--remote-debugging-port={PORT}', f'--user-data-dir={PROFILE_DIR}',
           '--no-first-run', '--no-default-browser-check']
    if args.headless:
        cmd += ['--headless=new', '--no-sandbox']
    cmd.append('about:blank')
    kwargs = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    if platform.system() == 'Windows':
        kwargs['creationflags'] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    subprocess.Popen(cmd, **kwargs)
    for _ in range(30):
        time.sleep(0.5)
        info = browser_running()
        if info:
            print(f"Pokrenut: {info.get('Browser')}  (profil: {PROFILE_DIR})")
            return
    sys.exit('GREŠKA: browser se nije javio na debug portu. Ako je već otvoren sa istim profilom, zatvori ga i probaj ponovo.')


class Session:
    def __enter__(self):
        if not browser_running():
            sys.exit('GREŠKA: browser ne radi. Prvo pokreni: browser.py start')
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.connect_over_cdp(CDP_URL)
        self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
        return self

    def __exit__(self, *exc):
        self._pw.stop()  # samo se odvoji; browser ostaje otvoren

    @property
    def page(self):
        pages = [p for p in self.context.pages if not p.url.startswith('devtools://')]
        if not pages:
            return self.context.new_page()
        try:
            idx = int(STATE_FILE.read_text())
            if 0 <= idx < len(pages):
                return pages[idx]
        except Exception:
            pass
        return pages[-1]


SNAPSHOT_JS = r"""
(maxText) => {
  const sel = 'a[href],button,input,textarea,select,summary,[role=button],[role=link],[role=tab],' +
              '[role=menuitem],[role=option],[role=checkbox],[role=radio],[role=switch],' +
              '[role=textbox],[role=combobox],[contenteditable=""],[contenteditable=true],[onclick]';
  document.querySelectorAll('[data-claude-id]').forEach(e => e.removeAttribute('data-claude-id'));
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    n += 1;
    el.setAttribute('data-claude-id', String(n));
    const role = el.getAttribute('role') || el.tagName.toLowerCase();
    const type = el.getAttribute('type') ? `[${el.getAttribute('type')}]` : '';
    let label = (el.getAttribute('aria-label') || el.innerText || el.value ||
                 el.getAttribute('placeholder') || el.getAttribute('title') ||
                 el.getAttribute('alt') || el.getAttribute('href') || '').trim().replace(/\s+/g, ' ');
    if (label.length > 80) label = label.slice(0, 80) + '…';
    const dis = el.disabled || el.getAttribute('aria-disabled') === 'true' ? ' (disabled)' : '';
    out.push(`[${n}] ${role}${type} "${label}"${dis}`);
  }
  let text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').trim();
  if (text.length > maxText) text = text.slice(0, maxText) + '\n…(skraćeno)';
  return {title: document.title, url: location.href, elements: out, text};
}
"""


def locate(page, n):
    loc = page.locator(f'[data-claude-id="{n}"]')
    if loc.count() == 0:
        sys.exit(f'GREŠKA: nema elementa [{n}]. Pokreni ponovo snapshot (stranica se promenila).')
    return loc.first


def cmd_goto(args):
    with Session() as s:
        p = s.page
        p.goto(args.url, wait_until='domcontentloaded', timeout=60000)
        try:
            p.wait_for_load_state('networkidle', timeout=10000)
        except Exception:
            pass
        print(f'Otvoreno: {p.title()} | {p.url}')


def cmd_snapshot(args):
    with Session() as s:
        d = s.page.evaluate(SNAPSHOT_JS, args.max_text)
        print(f"NASLOV: {d['title']}\nURL: {d['url']}\n\nELEMENTI ({len(d['elements'])}):")
        print('\n'.join(d['elements']) or '(nema)')
        print(f"\nTEKST STRANICE:\n{d['text']}")


def cmd_click(args):
    with Session() as s:
        locate(s.page, args.n).click(timeout=15000)
        print(f'Kliknuto [{args.n}]')


def cmd_click_text(args):
    with Session() as s:
        loc = s.page.get_by_text(args.text, exact=False)
        if loc.count() == 0:
            loc = s.page.get_by_role('button', name=args.text)
        if loc.count() == 0:
            sys.exit(f'GREŠKA: nema elementa sa tekstom "{args.text}"')
        loc.first.click(timeout=15000)
        print(f'Kliknuto: "{args.text}"')


def cmd_type(args):
    with Session() as s:
        el = locate(s.page, args.n)
        el.click(timeout=15000)
        try:
            el.fill(args.text, timeout=5000)
        except Exception:
            s.page.keyboard.press('Control+A')
            s.page.keyboard.type(args.text, delay=10)
        if args.enter:
            s.page.keyboard.press('Enter')
        print(f'Upisano u [{args.n}]: {args.text[:60]}')


def cmd_press(args):
    with Session() as s:
        s.page.keyboard.press(args.key)
        print(f'Pritisnuto: {args.key}')


def cmd_wait_text(args):
    with Session() as s:
        s.page.get_by_text(args.text, exact=False).first.wait_for(timeout=args.timeout * 1000)
        print(f'Pojavilo se: "{args.text}"')


def cmd_screenshot(args):
    with Session() as s:
        s.page.screenshot(path=args.file)
        print(f'Sačuvano: {Path(args.file).resolve()}')


VIDEOS_JS = r"""
() => [...document.querySelectorAll('video')].map((v, i) => ({
  index: i,
  src: v.currentSrc || v.src || (v.querySelector('source') || {}).src || '',
  duration: v.duration || null,
  w: v.videoWidth, h: v.videoHeight,
}))
"""

BLOB_JS = r"""
async (src) => {
  const b = await (await fetch(src)).blob();
  const buf = new Uint8Array(await b.arrayBuffer());
  let s = ''; const C = 0x8000;
  for (let i = 0; i < buf.length; i += C) s += String.fromCharCode.apply(null, buf.subarray(i, i + C));
  return btoa(s);
}
"""


def cmd_videos(args):
    with Session() as s:
        vids = s.page.evaluate(VIDEOS_JS)
        if not vids:
            print('Nema <video> elemenata na stranici.')
        for v in vids:
            src = v['src'][:100] + ('…' if len(v['src']) > 100 else '')
            print(f"[{v['index']}] {v['w']}x{v['h']} {v['duration'] or '?'}s  {src}")


def cmd_save_video(args):
    with Session() as s:
        vids = s.page.evaluate(VIDEOS_JS)
        vids = [v for v in vids if v['src']]
        if not vids:
            sys.exit('GREŠKA: na stranici nema videa sa izvorom.')
        v = vids[args.index] if args.index is not None else vids[-1]
        src = v['src']
        if src.startswith('blob:') or src.startswith('data:'):
            data = base64.b64decode(s.page.evaluate(BLOB_JS, src))
        else:
            resp = s.context.request.get(src, timeout=120000)
            if not resp.ok:
                sys.exit(f'GREŠKA: preuzimanje vratilo {resp.status}')
            data = resp.body()
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        print(f'Video sačuvan: {out.resolve()} ({len(data) / 1_000_000:.1f} MB)')


def cmd_eval(args):
    with Session() as s:
        print(json.dumps(s.page.evaluate(args.js), ensure_ascii=False, indent=2, default=str))


def cmd_tabs(args):
    with Session() as s:
        pages = [p for p in s.context.pages if not p.url.startswith('devtools://')]
        active = s.page
        for i, p in enumerate(pages):
            mark = '*' if p == active else ' '
            print(f'{mark}[{i}] {p.title()[:60]} | {p.url[:100]}')


def cmd_tab(args):
    with Session() as s:
        pages = [p for p in s.context.pages if not p.url.startswith('devtools://')]
        if not 0 <= args.n < len(pages):
            sys.exit('GREŠKA: nema tog taba')
        STATE_FILE.write_text(str(args.n))
        pages[args.n].bring_to_front()
        print(f'Aktivan tab [{args.n}]: {pages[args.n].url}')


def cmd_status(args):
    info = browser_running()
    print(f"Radi: {info.get('Browser')}" if info else 'Browser NE radi (pokreni: browser.py start)')


def main():
    ap = argparse.ArgumentParser(description='Upravljanje browserom za Claude Code')
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('start'); p.add_argument('--browser'); p.add_argument('--headless', action='store_true'); p.set_defaults(f=cmd_start)
    sp.add_parser('status').set_defaults(f=cmd_status)
    p = sp.add_parser('goto'); p.add_argument('url'); p.set_defaults(f=cmd_goto)
    p = sp.add_parser('snapshot'); p.add_argument('--max-text', type=int, default=3000); p.set_defaults(f=cmd_snapshot)
    p = sp.add_parser('click'); p.add_argument('n', type=int); p.set_defaults(f=cmd_click)
    p = sp.add_parser('click-text'); p.add_argument('text'); p.set_defaults(f=cmd_click_text)
    p = sp.add_parser('type'); p.add_argument('n', type=int); p.add_argument('text'); p.add_argument('--enter', action='store_true'); p.set_defaults(f=cmd_type)
    p = sp.add_parser('press'); p.add_argument('key'); p.set_defaults(f=cmd_press)
    p = sp.add_parser('wait-text'); p.add_argument('text'); p.add_argument('--timeout', type=int, default=60); p.set_defaults(f=cmd_wait_text)
    p = sp.add_parser('screenshot'); p.add_argument('file', nargs='?', default='screenshot.png'); p.set_defaults(f=cmd_screenshot)
    sp.add_parser('videos').set_defaults(f=cmd_videos)
    p = sp.add_parser('save-video'); p.add_argument('--index', type=int); p.add_argument('--out', default='video.mp4'); p.set_defaults(f=cmd_save_video)
    p = sp.add_parser('eval'); p.add_argument('js'); p.set_defaults(f=cmd_eval)
    sp.add_parser('tabs').set_defaults(f=cmd_tabs)
    p = sp.add_parser('tab'); p.add_argument('n', type=int); p.set_defaults(f=cmd_tab)
    args = ap.parse_args()
    args.f(args)


if __name__ == '__main__':
    main()
