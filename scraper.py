#!/usr/bin/env python3
"""
Scraper za stanove u Beogradu
Prati oglase na Halo Oglasi, 4zida.rs i City Expert.
Šalje Telegram notifikaciju kad nađe stan u željenim lokacijama ispod zadate cene/m².
"""

import requests
import json
import os
import sys
import re
import time
import logging
import urllib.request
import urllib.error
import http.client
import subprocess

import web_export


# Python-ov http.client preskače samo "100 Continue", a svaki drugi 1xx odgovor
# (npr. "103 Early Hints", koji Nekretnine.rs šalje pre pravog odgovora)
# tretira kao konačan — pa requests vrati status 103 sa praznim telom.
# Ovaj patch preskače informativne 1xx odgovore (osim 101) i čita pravi.
_orig_read_status = http.client.HTTPResponse._read_status


def _read_status_skip_1xx(self):
    while True:
        version, status, reason = _orig_read_status(self)
        if 100 <= status < 200 and status != 101:
            # odbaci zaglavlja informativnog odgovora (do prazne linije)
            while True:
                line = self.fp.readline(65537)
                if line in (b'\r\n', b'\n', b''):
                    break
            continue
        return version, status, reason


http.client.HTTPResponse._read_status = _read_status_skip_1xx
from datetime import datetime
from pathlib import Path
from bs4 import BeautifulSoup

# ============================================================
# SETUP
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / 'config.json'
SEEN_FILE = BASE_DIR / 'seen.json'

# Važi samo tokom života procesa. Lokalni Telegram listener radi dugo i može
# više puta da pokrene scrapere, pa nema potrebe da svaki put ponovo probava
# sve 4zida endpoint-e. Na GitHub Actions procesu se svakako radi samo jedan run.
FOUR_ZIDA_URL_CANDIDATES = (
    "https://api.4zida.rs/v6/search/apartments",
    "https://api.4zida.rs/v6/search/apartments?for=sale",
    "https://api.4zida.rs/v5/search/apartments",
)
_four_zida_working_url = None

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept-Language': 'sr-RS,sr;q=0.9,en;q=0.8',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
}

# SSL verify: lokalno isključen (antivirus/proxy intercept HTTPS-a),
# na GitHub Actions (CI=true) uključen — tamo nema proxy-ja i SSL radi normalno
# --cloud: satni run u Claude Code cloud sesiji. Tamo sav saobraćaj MORA ići
# kroz proxy okruženja (sa njegovim CA sertifikatom), pa ga ne zaobilazimo.
CLOUD = '--cloud' in sys.argv
SSL_VERIFY = os.environ.get('CI') == 'true'
if CLOUD:
    # Cloud presreće HTTPS svojim sertifikatom; requests ga mora znati i kad
    # sesija ignoriše env (trust_env=False), pa putanju dajemo eksplicitno.
    SSL_VERIFY = os.environ.get('REQUESTS_CA_BUNDLE') or True

# Zaobiđi lokalni proxy (antivirus/korporativni) koji blokira HTTPS tunel
# Ovo ne utiče na GitHub Actions gde nema proxy-ja
if not CLOUD:
    os.environ['NO_PROXY'] = '*'
    os.environ['no_proxy'] = '*'
# proxies= za Telegram i slike: lokalno direktno, u cloudu kroz proxy okruženja
NO_PROXIES = None if CLOUD else {'http': '', 'https': ''}

# ============================================================
# CONFIG & STATE
# ============================================================

CRITERIA_FILE = BASE_DIR / 'kriterijumi.json'
CRITERIA_KEYS = ('max_total_price', 'max_price_per_m2', 'target_locations')


def load_config():
    """Učitaj konfiguraciju iz config.json ili env varijabli (GitHub Actions)."""
    config = {
        'telegram_token': os.environ.get('TELEGRAM_TOKEN', ''),
        'telegram_chat_id': os.environ.get('TELEGRAM_CHAT_ID', ''),
        'max_price_per_m2': int(os.environ.get('MAX_PRICE_PER_M2', 1500)),
        'target_locations': ['Novi Beograd', 'Zemun', 'Ledine', 'Bezanija'],
    }
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE, encoding='utf-8') as f:
            file_config = json.load(f)
        config.update(file_config)
        # Env varijable imaju prednost nad config.json
        if os.environ.get('TELEGRAM_TOKEN'):
            config['telegram_token'] = os.environ['TELEGRAM_TOKEN']
        if os.environ.get('TELEGRAM_CHAT_ID'):
            config['telegram_chat_id'] = os.environ['TELEGRAM_CHAT_ID']
        if os.environ.get('TELEGRAM_EXTRA_CHAT_IDS'):
            # Može biti više ID-ova razdvojenih zarezom: "123,456"
            extra = [x.strip() for x in os.environ['TELEGRAM_EXTRA_CHAT_IDS'].split(',') if x.strip()]
            config['telegram_extra_chat_ids'] = extra
    # Kriterijumi promenjeni Telegram komandama (/cena, /m2, /lokacije) — poseban
    # fajl bez tajni, pa sme u git i deli se između clouda i Windows računara.
    if CRITERIA_FILE.exists():
        try:
            with open(CRITERIA_FILE, encoding='utf-8') as f:
                crit = json.load(f)
            config.update({k: v for k, v in crit.items() if k in CRITERIA_KEYS})
        except (OSError, ValueError) as e:
            logger.warning(f"⚠️  {CRITERIA_FILE.name} nije čitljiv: {e}")
    return config

# Koliko dana čuvamo ID u seen.json otkad je POSLEDNJI PUT viđen u feedu.
# Timestamp se osvežava svaki run dok je oglas živ, pa se brišu samo
# oglasi koji su skinuti sa sajta pre više od N dana.
SEEN_MAX_AGE_DAYS = 30

def load_seen(seen_file=None):
    """seen.json format: {"listing_id": unix_timestamp}. Stari format (lista) se migrira."""
    seen_file = seen_file or SEEN_FILE
    if seen_file.exists():
        try:
            with open(seen_file, encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return {}
        if isinstance(data, list):  # migracija starog formata
            now = time.time()
            return {str(lid): now for lid in data}
        return {str(k): float(v) for k, v in data.items()}
    return {}

def save_seen(seen, seen_file=None):
    seen_file = seen_file or SEEN_FILE
    cutoff = time.time() - SEEN_MAX_AGE_DAYS * 86400
    pruned = {k: v for k, v in seen.items() if v >= cutoff}
    removed = len(seen) - len(pruned)
    if removed:
        logger.info(f"🧹 seen.json: obrisano {removed} unosa starijih od {SEEN_MAX_AGE_DAYS} dana")
    with open(seen_file, 'w', encoding='utf-8') as f:
        json.dump(pruned, f, indent=2, sort_keys=True)

# ============================================================
# TELEGRAM
# ============================================================

def send_telegram(token, chat_id, message, retries=3):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = {
        'chat_id': chat_id,
        'text': message,
        'parse_mode': 'HTML',
        'disable_web_page_preview': False,
    }
    for attempt in range(1, retries + 1):
        try:
            r = requests.post(url, data=data, timeout=10, verify=SSL_VERIFY,
                              proxies=NO_PROXIES)
            r.raise_for_status()
            logger.info("✅ Telegram poruka poslata")
            return True
        except Exception as e:
            logger.error(f"❌ Greška pri slanju Telegram poruke (pokušaj {attempt}/{retries}): {e}")
            if attempt < retries:
                time.sleep(3 * attempt)
    return False

IMAGE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    # Bez image/avif i image/webp: City Expert tada vraća JPEG, a Telegram avif ne prima.
    'Accept': 'image/jpeg,image/png,image/*;q=0.5',
}


def send_telegram_photo(token, chat_id, image_url, caption):
    """Skine sliku i pošalje je kao fajl (radi i kad Telegram ne može sam da povuče URL).
    Vraća False ako bilo šta ne uspe — pozivalac tada šalje običnu tekst poruku."""
    try:
        img = requests.get(image_url, headers=IMAGE_HEADERS, timeout=15, verify=SSL_VERIFY,
                           proxies=NO_PROXIES)
        img.raise_for_status()
        ctype = img.headers.get('content-type', 'image/jpeg').split(';')[0]
        if not ctype.startswith('image/') or ctype in ('image/avif', 'image/svg+xml'):
            logger.warning(f"⚠️  Slika nije u formatu za Telegram ({ctype}): {image_url}")
            return False
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={'chat_id': chat_id, 'caption': caption[:1024], 'parse_mode': 'HTML'},
            files={'photo': ('slika.' + ctype.split('/')[-1], img.content, ctype)},
            timeout=30, verify=SSL_VERIFY, proxies=NO_PROXIES,
        )
        r.raise_for_status()
        logger.info("✅ Telegram poruka sa slikom poslata")
        return True
    except Exception as e:
        # Bez {e}: greška od requests sadrži URL, a u URL-u je token.
        logger.warning(f"⚠️  Slanje slike nije uspelo ({type(e).__name__}), šaljem bez slike")
        return False


def send_listing(token, chat_id, listing):
    """Oglas kao poruka sa slikom; ako nema slike ili slanje padne — tekst."""
    msg = format_message(listing)
    if listing.get('image') and send_telegram_photo(token, chat_id, listing['image'], msg):
        return True
    return send_telegram(token, chat_id, msg)


def halo_image(item):
    """Prva slika oglasa sa Halo liste, u većoj ('l') verziji umesto sličice ('m')."""
    img = item.select_one('img[src*="/slike/oglasi/"]')
    if not img:
        return None
    return img.get('src', '').replace('/m/', '/l/') or None


def format_message(listing):
    emoji_source = {
        'Halo Oglasi': '🟡',
        '4zida.rs': '🟢',
        'City Expert': '🔴',
        'Halo Zemljište': '🌳',
    }
    icon = emoji_source.get(listing.get('source', ''), '🏠')

    # Zemljišta: 'area' su ARI, 'price_per_m2' je cena PO ARU
    is_land = listing.get('source') == 'Halo Zemljište'
    area_unit = 'ari' if is_land else 'm²'
    ppm_label = 'Cena/ar' if is_land else 'Cena/m²'
    ppm_unit = '€/ar' if is_land else '€/m²'

    lines = [
        f"{icon} <b>{listing.get('title', 'Stan na prodaju')}</b>",
        f"📍 {listing.get('location', 'N/A')}",
    ]
    if listing.get('price'):
        lines.append(f"💶 Cena: <b>{listing['price']:,.0f} €</b>".replace(',', '.'))
    if listing.get('area'):
        lines.append(f"📐 Površina: <b>{listing['area']} {area_unit}</b>")
    if listing.get('price_per_m2'):
        lines.append(f"📊 {ppm_label}: <b>{listing['price_per_m2']:,.0f} {ppm_unit}</b>".replace(',', '.'))
    if listing.get('rooms'):
        lines.append(f"🚪 Sobnost: {listing['rooms']}")
    lines.append(f"🔗 {listing.get('url', '')}")
    lines.append(f"🕐 {listing.get('source', '')} | {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    return '\n'.join(lines)

# ============================================================
# HELPERS
# ============================================================

def parse_price(text):
    if not text:
        return None
    text = text.strip()
    cleaned = re.sub(r'[^\d.,]', '', text)
    if '.' in cleaned and ',' in cleaned:
        cleaned = cleaned.replace('.', '').replace(',', '.')
    elif cleaned.count('.') == 1 and len(cleaned.split('.')[-1]) == 2:
        pass
    else:
        cleaned = cleaned.replace('.', '').replace(',', '.')
    try:
        val = float(cleaned)
        if 10_000 <= val <= 10_000_000:
            return val
        return None
    except ValueError:
        return None

def parse_area(text):
    if not text:
        return None
    m = re.search(r'(\d+[\.,]?\d*)\s*m[²2]', text, re.IGNORECASE)
    if m:
        try:
            val = float(m.group(1).replace(',', '.'))
            if 10 <= val <= 1000:
                return val
        except ValueError:
            pass
    return None

def calc_ppm2(price, area):
    if price and area and area > 0:
        return round(price / area, 0)
    return None


def _numeric_candidate(value, minimum, maximum):
    """Pretvori broj/string/nested API vrednost u broj unutar očekivanog opsega."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if minimum <= number <= maximum else None
    if isinstance(value, str):
        cleaned = re.sub(r'[^\d.,]', '', value.strip())
        if not cleaned:
            return None
        if '.' in cleaned and ',' in cleaned:
            # Podrži i 149.500,00 i 149,500.00 format.
            decimal_sep = ',' if cleaned.rfind(',') > cleaned.rfind('.') else '.'
            thousands_sep = '.' if decimal_sep == ',' else ','
            cleaned = cleaned.replace(thousands_sep, '').replace(decimal_sep, '.')
        else:
            separator = '.' if '.' in cleaned else ',' if ',' in cleaned else None
            if separator:
                parts = cleaned.split(separator)
                if len(parts) == 2 and len(parts[-1]) == 2:
                    cleaned = '.'.join(parts)
                else:
                    cleaned = ''.join(parts)
        try:
            number = float(cleaned)
            return number if minimum <= number <= maximum else None
        except ValueError:
            return None
    if isinstance(value, dict):
        for key in ('value', 'amount', 'price', 'raw', 'formatted', 'displayValue'):
            number = _numeric_candidate(value.get(key), minimum, maximum)
            if number is not None:
                return number
    return None


def extract_nekretnine_price(item, real_estate, properties, area):
    """Izvuci ukupnu cenu iz varijanti Nekretnine.rs payload-a.

    Sajt ne šalje uvek ``realEstate.price.value``. Prvo proveravamo druga
    eksplicitna polja ukupne cene, a tek zatim računamo ukupnu cenu iz jasno
    označene cene po m². Namerno ne vadimo proizvoljne brojeve iz naslova.
    """
    total_price_fields = ('price', 'totalPrice', 'priceValue', 'askingPrice')
    for container in (real_estate, item, properties):
        if not isinstance(container, dict):
            continue
        for key in total_price_fields:
            price = _numeric_candidate(container.get(key), 10_000, 10_000_000)
            if price is not None:
                return price

    if not area:
        return None

    ppm2_fields = ('pricePerM2', 'pricePerSquareMeter', 'squareMeterPrice', 'priceM2')
    for container in (real_estate, item, properties):
        if not isinstance(container, dict):
            continue
        for key in ppm2_fields:
            ppm2 = _numeric_candidate(container.get(key), 100, 100_000)
            if ppm2 is not None:
                total = ppm2 * area
                if 10_000 <= total <= 10_000_000:
                    return round(total, 2)
    return None

_DIACRITICS_MAP = str.maketrans('čćšžđ', 'ccszd')

def normalize_text(text):
    """Lowercase + skini srpske dijakritike, da 'Bežanija' matchuje 'Bezanija' i obrnuto.
    'dj' → 'd' izjednačava dva zapisa slova đ (Đurđevo == Djurdjevo)."""
    return text.lower().translate(_DIACRITICS_MAP).replace('dj', 'd')

def is_target_location(location_text, targets):
    if not targets or '*' in targets:
        return True  # /lokacije sve → ceo Beograd
    loc = normalize_text(location_text)
    return any(normalize_text(t) in loc for t in targets)

def is_good_price(ppm2, max_ppm2):
    return ppm2 is not None and ppm2 <= max_ppm2

def fetch_json(url, extra_headers=None):
    """Fetch JSON bez URL re-encodinga i bez proxy-ja (fix za lokalni antivirus intercept)."""
    import ssl
    headers = {**HEADERS, 'Accept': 'application/json'}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    # SSL context: certifikati se ignorišu samo lokalno (SSL_VERIFY=False)
    ctx = ssl.create_default_context()
    if not SSL_VERIFY:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    # Eksplicitno zaobiđi proxy — ProxyHandler({}) = bez proxy-ja
    proxy_handler = urllib.request.ProxyHandler({})
    https_handler = urllib.request.HTTPSHandler(context=ctx)
    opener = urllib.request.build_opener(proxy_handler, https_handler)
    try:
        with opener.open(req, timeout=20) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body = ''
        try:
            body = e.read().decode('utf-8')
        except Exception:
            pass
        raise Exception(f"fetch_json greška: HTTP {e.code} {e.reason} | body: {body[:500]}")
    except Exception as e:
        raise Exception(f"fetch_json greška: {e}")

# ============================================================
# SCRAPER: HALO OGLASI
# ============================================================

# Jedan URL za sve lokacije: Novi Beograd, Zemun, Ledine, Bezanija
HALO_URL = (
    "https://www.halooglasi.com/nekretnine/prodaja-stanova"
    "?grad_id_l-lokacija_id_l-mikrolokacija_id_l=40574,40787,535592,55297,538989,525206,525208,525211,40776,40772,40784"
    "&sort=ValidFromMoment_desc"
)

def scrape_halooglasi(config):
    results = []
    session = requests.Session()
    session.trust_env = False
    session.headers.update({
        **HEADERS,
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
    })

    logger.info(f"[Halo Oglasi] {HALO_URL}")
    try:
        r = session.get(HALO_URL, timeout=20, verify=SSL_VERIFY)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, 'html.parser')

        items = soup.select('.product-item')
        logger.info(f"[Halo Oglasi] sve lokacije: {len(items)} oglasa")

        for item in items:
            try:
                link = item.select_one('h3.product-title a, .product-title a, a.ga-title')
                if not link:
                    link = item.select_one('a[href*="/prodaja-stanova/"]')
                if not link:
                    continue
                href = link.get('href', '')
                raw_id = href.rstrip('/').split('/')[-1].split('?')[0]
                listing_id = f"halo_{raw_id}"
                title = link.get_text(strip=True) or "Stan na prodaju"

                price = None
                # '.central-feature' je trenutna klasa za ukupnu cenu na halooglasi.com
                # (19.7.2026: sajt promenio markup, stari '.price-box-main' vise ne pogadja ništa).
                # Stari selektori ostaju kao fallback ako se sajt opet promeni.
                price_el = item.select_one('.central-feature, .price-box-main, [class*="price-main"]')
                if price_el:
                    price = parse_price(price_el.get_text())

                area = None
                for feat in item.select('.product-features li, .features-container li'):
                    a = parse_area(feat.get_text(strip=True))
                    if a:
                        area = a
                        break
                if not area:
                    area = parse_area(item.get_text())

                ppm2 = calc_ppm2(price, area)
                full_url = href if href.startswith('http') else f"https://www.halooglasi.com{href}"

                # Pokušaj da izvučeš lokaciju iz teksta oglasa
                location_str = 'Novi Beograd / Zemun'
                loc_el = item.select_one('.subtitle-places, [class*="subtitle"]')
                if loc_el:
                    location_str = loc_el.get_text(', ', strip=True)

                results.append({
                    'id': listing_id,
                    'title': title,
                    'location': location_str,
                    'price': price,
                    'area': area,
                    'price_per_m2': ppm2,
                    'url': full_url,
                    'source': 'Halo Oglasi',
                    'image': halo_image(item),
                })
            except Exception as e:
                logger.debug(f"[Halo Oglasi] oglas greška: {e}")

    except Exception as e:
        logger.error(f"[Halo Oglasi] greška: {e}")

    return results

# ============================================================
# SCRAPER: HALO OGLASI — ZEMLJIŠTA
# ============================================================

HALO_ZEMLJISTE_URL = (
    "https://www.halooglasi.com/nekretnine/prodaja-zemljista"
    "?grad_id_l-lokacija_id_l-mikrolokacija_id_l=525206,525208,525211,55297,538989"
    "&sort=ValidFromMoment_desc"
)

def scrape_halooglasi_zemljiste(config):
    """Scrape zemljišta na prodaju u Surčinu, Jakovu, Bečmenu i Ledinama."""
    results = []
    max_total = config.get('max_total_price_zemljiste', 60000)
    max_per_ar = config.get('max_price_per_ar', 7000)

    session = requests.Session()
    session.trust_env = False
    session.headers.update({
        **HEADERS,
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
    })

    logger.info(f"[Halo Zemljište] {HALO_ZEMLJISTE_URL}")
    try:
        r = session.get(HALO_ZEMLJISTE_URL, timeout=20, verify=SSL_VERIFY)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, 'html.parser')

        items = soup.select('.product-item')
        logger.info(f"[Halo Zemljište] {len(items)} oglasa")

        for item in items:
            try:
                link = item.select_one('h3.product-title a, .product-title a, a.ga-title')
                if not link:
                    link = item.select_one('a[href*="/prodaja-zemljista/"]')
                if not link:
                    continue
                href = link.get('href', '')
                raw_id = href.rstrip('/').split('/')[-1].split('?')[0]
                listing_id = f"halo_z_{raw_id}"
                title = link.get_text(strip=True) or "Zemljište na prodaju"

                price = None
                # '.central-feature' je trenutna klasa za ukupnu cenu na halooglasi.com
                # (19.7.2026: sajt promenio markup, stari '.price-box-main' vise ne pogadja ništa).
                # Stari selektori ostaju kao fallback ako se sajt opet promeni.
                price_el = item.select_one('.central-feature, .price-box-main, [class*="price-main"]')
                if price_el:
                    price = parse_price(price_el.get_text())

                # Površina u arima — tražimo "ar" ili "m²" u features
                area_ar = None
                area_m2 = None
                for feat in item.select('.product-features li, .features-container li'):
                    txt = feat.get_text(strip=True)
                    # Pokušaj ar
                    m = re.search(r'(\d+[\.,]?\d*)\s*ar', txt, re.IGNORECASE)
                    if m:
                        try:
                            area_ar = float(m.group(1).replace(',', '.'))
                        except ValueError:
                            pass
                    # Pokušaj m²
                    a = parse_area(txt)
                    if a:
                        area_m2 = a

                # Konvertuj m² u are ako nemamo direktno u arima
                if area_ar is None and area_m2:
                    area_ar = round(area_m2 / 100, 2)

                # Cena po aru
                price_per_ar = None
                if price and area_ar and area_ar > 0:
                    price_per_ar = round(price / area_ar, 0)

                full_url = href if href.startswith('http') else f"https://www.halooglasi.com{href}"

                location_str = 'Surcin / Ledine'
                loc_el = item.select_one('.subtitle-places, [class*="subtitle"]')
                if loc_el:
                    location_str = loc_el.get_text(', ', strip=True)

                # Filter: ukupna cena i cena po aru
                if price and price > max_total:
                    continue
                if price_per_ar and price_per_ar > max_per_ar:
                    continue

                results.append({
                    'id': listing_id,
                    'title': title,
                    'location': location_str,
                    'price': price,
                    'area': area_ar,
                    'price_per_m2': price_per_ar,  # ovde cuvamo cenu/ar
                    'url': full_url,
                    'source': 'Halo Zemljište',
                    'image': halo_image(item),
                    'rooms': f"{area_ar} ari" if area_ar else '',
                })
            except Exception as e:
                logger.debug(f"[Halo Zemljište] oglas greška: {e}")

    except Exception as e:
        logger.error(f"[Halo Zemljište] greška: {e}")

    return results

# ============================================================
# SCRAPER: 4ZIDA.RS (JSON API) — fix: urllib da ne enkodira []
# ============================================================

def scrape_4zida(config):
    """
    Dohvati stanove na prodaju iz 4zida.rs API-ja.
    API ne prihvata filtere (vraća 422) — koristimo ?limit=60&page=N
    i filtriramo u Pythonu po: for==sale, placeNames, pricePerM2.
    """
    results = []
    targets = config.get('target_locations', ['Novi Beograd', 'Zemun', 'Ledine', 'Bezanija'])

    global _four_zida_working_url

    # Keširani URL ide prvi. Ako prestane da radi, odmah se invalidira i u istom
    # run-u probamo ostale poznate endpoint-e.
    url_candidates = list(FOUR_ZIDA_URL_CANDIDATES)
    if _four_zida_working_url in url_candidates:
        url_candidates.remove(_four_zida_working_url)
        url_candidates.insert(0, _four_zida_working_url)

    working_url = None
    first_page_data = None  # čuvamo odgovor iz probe da ne tražimo stranu 1 dva puta
    for candidate in url_candidates:
        logger.info(f"[4zida.rs] Testiram URL: {candidate}")
        try:
            test_data = fetch_json(candidate, extra_headers={
                'Accept': 'application/json, text/plain, */*',
                'Origin': 'https://4zida.rs',
                'Referer': 'https://4zida.rs/',
            })
            # Ostatak scrapera očekuje baš objekat sa ``ads`` listom; generički
            # JSON error objekat ili top-level lista nisu dokaz da endpoint radi.
            if isinstance(test_data, dict) and isinstance(test_data.get('ads'), list):
                working_url = candidate
                _four_zida_working_url = candidate
                first_page_data = test_data
                logger.info(f"[4zida.rs] Radi URL: {candidate}")
                break
        except Exception as e:
            if candidate == _four_zida_working_url:
                _four_zida_working_url = None
            logger.warning(f"[4zida.rs] Ne radi {candidate}: {e}")

    if not working_url:
        logger.error("[4zida.rs] Nijedan URL ne radi!")
        return results

    for page in range(1, 16):  # max 15 strana = 300 oglasa
        # Dodaj paginaciju samo ako base URL radi
        if page == 1:
            api_url = working_url
        else:
            sep = '&' if '?' in working_url else '?'
            api_url = f"{working_url}{sep}page={page}"
        logger.info(f"[4zida.rs] strana {page}: {api_url}")
        try:
            if page == 1 and first_page_data is not None:
                data = first_page_data  # reuse iz probe, bez dodatnog HTTP zahteva
            else:
                data = fetch_json(api_url, extra_headers={
                    'Accept': 'application/json, text/plain, */*',
                    'Origin': 'https://4zida.rs',
                    'Referer': 'https://4zida.rs/',
                })
            ads = data.get('ads', [])
            if not ads:
                logger.info(f"[4zida.rs] strana {page}: nema više oglasa, stajemo")
                break

            logger.info(f"[4zida.rs] strana {page}: {len(ads)} oglasa")

            for ad in ads:
                try:
                    # Samo prodaja
                    if ad.get('for') != 'sale':
                        continue

                    # Lokacija — placeNames je array npr. ["Ledine", "Novi Beograd", "Beograd"]
                    place_names = ad.get('placeNames', [])
                    location_str = ', '.join(place_names) if place_names else 'Beograd'

                    # Proveri da li je u traženim lokacijama.
                    # VAŽNO: koristi is_target_location() (normalizuje dijakritike),
                    # ne sirovi .lower() — inače 'Bežanija' iz API-ja ne matchuje
                    # 'Bezanija' iz config-a i oglas tiho nestane pre main() filtera.
                    # 4zida API vraća celu Srbiju — i Novi Sad ima "Stari Grad",
                    # pa bez provere grada stižu oglasi iz Novog Sada.
                    if 'beograd' not in normalize_text(location_str):
                        continue
                    # all_locations (--cloud, za web stranicu): ceo Beograd;
                    # Telegram i dalje filtrira po target_locations u filter_match().
                    if not config.get('all_locations') and not is_target_location(location_str, targets):
                        continue

                    ad_id = str(ad.get('id', ''))
                    listing_id = f"4zida_{ad_id}"

                    price = ad.get('price')
                    area = ad.get('m2')

                    # API već računa pricePerM2 — koristimo direktno
                    ppm2 = ad.get('pricePerM2') or calc_ppm2(price, area)

                    url_path = ad.get('urlPath', '')
                    full_url = (
                        f"https://4zida.rs{url_path}" if url_path and url_path.startswith('/')
                        else f"https://4zida.rs/{url_path}" if url_path
                        else f"https://4zida.rs/stan-na-prodaju/{ad_id}"
                    )

                    rooms = ad.get('structureName', '') or ''
                    title = ad.get('detailedTitle') or ad.get('title') or f"Stan {area}m² – {place_names[0] if place_names else 'Beograd'}"

                    results.append({
                        'id': listing_id,
                        'title': title,
                        'location': location_str,
                        'price': price,
                        'area': area,
                        'price_per_m2': ppm2,
                        'url': full_url,
                        'source': '4zida.rs',
                        'image': ((ad.get('image') or {}).get('search') or {}).get('380x0_fill_0_jpeg'),
                        'rooms': rooms,
                    })
                except Exception as e:
                    logger.debug(f"[4zida.rs] oglas greška: {e}")

        except Exception as e:
            logger.error(f"[4zida.rs] API greška strana {page}: {e}")
            _four_zida_working_url = None
            break

        time.sleep(1)

    logger.info(f"[4zida.rs] Ukupno u traženim lokacijama: {len(results)}")
    return results

# ============================================================
# SCRAPER: CITY EXPERT (novi API format: ?req=JSON)
# ============================================================

def parse_latlng(value):
    """'44.80348, 20.37917' ili {'latitude': .., 'longitude': ..} -> {'lat', 'lng'} (samo za Beograd i okolinu)."""
    try:
        if isinstance(value, dict):
            lat = value.get('latitude', value.get('lat'))
            lng = value.get('longitude', value.get('lng', value.get('lon')))
        else:
            lat, lng = str(value).split(',')
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError, AttributeError):
        return {}
    if 44.4 < lat < 45.2 and 20.0 < lng < 20.9:
        return {'lat': lat, 'lng': lng}
    return {}


CE_STRUCTURE_WORDS = {
    '0.5': 'garsonjera', '1.0': 'jednosoban', '1.5': 'jednoiposoban', '2.0': 'dvosoban',
    '2.5': 'dvoiposoban', '3.0': 'trosoban', '3.5': 'troiposoban', '4.0': 'cetvorosoban',
    '4.5': 'cetvoroiposoban', '5+': 'petosoban-i-veci', 'OTHER': 'ostalo',
}


def slugify(text):
    text = str(text or '').lower()
    for a, b in (('đ', 'dj'), ('č', 'c'), ('ć', 'c'), ('š', 's'), ('ž', 'z')):
        text = text.replace(a, b)
    return re.sub(r'[^a-z0-9]+', '-', text).strip('-')


def cityexpert_sitemap():
    """{propId: pun URL} iz City Expert sitemapa za prodaju (pravi linkovi oglasa)."""
    import ssl
    ctx = ssl.create_default_context()
    if not SSL_VERIFY:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request('https://cityexpert.rs/sitemap-published-sale.xml', headers=HEADERS)
    try:
        with opener.open(req, timeout=30) as resp:
            xml = resp.read().decode('utf-8', 'replace')
    except Exception as e:
        logger.warning(f"[City Expert] sitemap nedostupan: {e}")
        return {}
    return {pid: url for url, pid in re.findall(
        r'<loc>(https://cityexpert\.rs/prodaja-nekretnina/beograd/(\d+)/[^<]+)</loc>', xml)}


def cityexpert_url(ad, sitemap):
    pid = str(ad.get('propId', ''))
    if pid in sitemap:
        return sitemap[pid]
    word = CE_STRUCTURE_WORDS.get(str(ad.get('structure', '')), 'stan')
    mun = ad.get('municipality')
    mun = mun.get('title', '') if isinstance(mun, dict) else mun
    slug = '-'.join(filter(None, [word, 'stan' if word != 'ostalo' else '', slugify(ad.get('street')), slugify(mun)]))
    return f"https://cityexpert.rs/prodaja-nekretnina/beograd/{pid}/{slug}"


def scrape_cityexpert(config):
    """
    City Expert novi API: GET /api/Search?req={JSON}
    """
    import urllib.parse
    results = []
    MAX_PAGES = 5  # 5 x 60 = 300 najnovijih oglasa, kao 4zida
    sitemap = cityexpert_sitemap()

    for page in range(1, MAX_PAGES + 1):
        req_params = {
            "cityId": 1,
            "rentOrSale": "s",
            "searchSource": "regular",
            "sort": "datedsc",
            "currentPage": page,
            "resultsPerPage": 60,
        }
        req_json = json.dumps(req_params, separators=(',', ':'))
        api_url = f"https://cityexpert.rs/api/Search?req={urllib.parse.quote(req_json)}"
        logger.info(f"[City Expert] strana {page}: {api_url}")

        try:
            data = fetch_json(api_url, extra_headers={
                'Accept': 'application/json, text/plain, */*',
                'Origin': 'https://cityexpert.rs',
                'Referer': 'https://cityexpert.rs/prodaja-nekretnina/beograd',
            })

            ads = data.get('result', data.get('results', data.get('data', [])))
            logger.info(f"[City Expert] strana {page}: {len(ads)} oglasa")
            if not ads:
                break

            for ad in ads:
                try:
                    prop_id = str(ad.get('propId', ad.get('id', '')))
                    listing_id = f"ce_{prop_id}"

                    price = ad.get('price') or ad.get('totalPrice')
                    area = ad.get('size') or ad.get('m2')

                    mun_info = ad.get('municipality', {}) or {}
                    mun_name = mun_info.get('title', '') if isinstance(mun_info, dict) else str(mun_info)
                    micro = ad.get('microlocation', {}) or {}
                    micro_name = micro.get('title', '') if isinstance(micro, dict) else ''
                    street = ad.get('street', '') or ''
                    location_str = ', '.join(filter(None, [mun_name, micro_name, street])) or 'Beograd'

                    structure = str(ad.get('structure', '') or '')
                    full_url = cityexpert_url(ad, sitemap)

                    ppm2 = calc_ppm2(price, area)
                    title = f"Stan {area}m² – {mun_name or 'Beograd'}"

                    results.append({
                        'id': listing_id,
                        'title': title,
                        'location': location_str,
                        'price': price,
                        'area': area,
                        'price_per_m2': ppm2,
                        'url': full_url,
                        'source': 'City Expert',
                        'image': (
                            f"https://img.cityexpert.rs/properties/1280x/{int(prop_id) // 1000 * 1000}/{prop_id}/slike/{ad['coverPhoto']}"
                            if ad.get('coverPhoto') and prop_id.isdigit() else None
                        ),
                        'rooms': structure,
                        **parse_latlng(ad.get('location')),
                    })
                except Exception as e:
                    logger.debug(f"[City Expert] oglas greška: {e}")

        except Exception as e:
            logger.error(f"[City Expert] API greška strana {page}: {e}")
            break

        time.sleep(1)

    logger.info(f"[City Expert] Ukupno: {len(results)} oglasa")
    return results

# ============================================================
# SCRAPER: NEKRETNINE.RS (HTML)
# ============================================================

def scrape_nekretnine(config):
    """
    Scrape nekretnine.rs — podaci su u __NEXT_DATA__ JSON-u unutar HTML-a.
    URL: /prodaja-stanova/beograd/?pag={page}, sortiranje po najnovijem.
    Lokacija: properties[0].location.macrozone / microzone
    """
    results = []
    targets = config.get('target_locations', ['Novi Beograd', 'Zemun', 'Ledine', 'Bezanija'])
    session = requests.Session()
    session.trust_env = False
    # Pun set zaglavlja kao pravi Chrome — od nov. 2026 sajt vraća 403 na
    # "golu" requests sesiju (i lokalno, ne samo na Actions).
    session.headers.update({
        **HEADERS,
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Encoding': 'gzip, deflate',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Sec-Fetch-User': '?1',
        'Sec-Ch-Ua': '"Chromium";v="141", "Not?A_Brand";v="8", "Google Chrome";v="141"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"Windows"',
    })

    # Scrape prvih 5 strana (125 oglasa) sortiranih po najnovijem
    MAX_PAGES = 5

    for page in range(1, MAX_PAGES + 1):
        # DataDome postavi cookie na prvi odgovor; ako ga vratimo na sledećem
        # zahtevu, očekuje JS-rešen challenge i vrati 403. Bez cookieja svaki
        # zahtev prolazi kao "prvi" i dobijamo 200.
        session.cookies.clear()

        if page == 1:
            url = "https://www.nekretnine.rs/prodaja-stanova/beograd/"
        else:
            url = f"https://www.nekretnine.rs/prodaja-stanova/beograd/?pag={page}"

        logger.info(f"[Nekretnine.rs] strana {page}: {url}")
        try:
            # Sajt ume da vrati HTTP 103 (Early Hints) koji novije urllib3 verzije
            # isporuče kao finalni odgovor sa praznim telom. Pokušaj par puta —
            # sledeći pokušaj obično vrati pravi 200 sa sadržajem.
            r = None
            for attempt in range(1, 4):
                session.cookies.clear()
                r = session.get(url, timeout=20, verify=SSL_VERIFY)
                if r.status_code == 200 and r.text:
                    break
                if r.status_code == 403:
                    break  # blokada se ne rešava ponavljanjem — ne gubi vreme
                logger.warning(f"[Nekretnine.rs] status {r.status_code} (pokušaj {attempt}/3), ponavljam...")
                time.sleep(2 * attempt)

            if r is not None and r.status_code == 403:
                snippet = re.sub(r'\s+', ' ', r.text[:200])
                logger.error(f"[Nekretnine.rs] 403 — sajt blokira scraper (anti-bot zaštita). "
                             f"Početak odgovora: {snippet!r}")
                break

            if r is None or not r.text:
                logger.warning("[Nekretnine.rs] prazan odgovor posle 3 pokušaja")
                break

            import re as _re
            m = _re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, _re.DOTALL)
            if not m:
                logger.warning(f"[Nekretnine.rs] Nema __NEXT_DATA__ (status {r.status_code}, "
                               f"{len(r.text)} karaktera) — sajt je verovatno promenio strukturu")
                break

            page_data = json.loads(m.group(1))
            query_data = page_data['props']['pageProps']['dehydratedState']['queries'][0]['state']['data']
            listings_raw = query_data.get('results', [])

            logger.info(f"[Nekretnine.rs] strana {page}: {len(listings_raw)} oglasa")
            if not listings_raw:
                break

            for item in listings_raw:
                try:
                    re_data = item.get('realEstate', {})
                    seo = item.get('seo', {})

                    listing_id = f"nek_{re_data.get('id', '')}"
                    raw_props = re_data.get('properties') or {}
                    props = raw_props[0] if isinstance(raw_props, list) and raw_props else raw_props
                    if not isinstance(props, dict):
                        props = {}
                    location = props.get('location', {})

                    # Lokacija: macrozone + microzone
                    macrozone = location.get('macrozone', '')
                    microzone = location.get('microzone', '')
                    location_str = ', '.join(filter(None, [macrozone, microzone, location.get('city', '')]))

                    # Filter po lokaciji — is_target_location normalizuje dijakritike
                    # (vidi komentar u scrape_4zida)
                    # all_locations (--cloud, za web stranicu): ceo Beograd;
                    # Telegram i dalje filtrira po target_locations u filter_match().
                    if not config.get('all_locations') and not is_target_location(location_str, targets):
                        continue

                    # Površina: "114 m²"
                    surface_str = props.get('surface', '')
                    area = parse_area(surface_str)

                    price = extract_nekretnine_price(item, re_data, props, area)
                    ppm2 = calc_ppm2(price, area)
                    full_url = seo.get('url', f"https://www.nekretnine.rs/oglasi/{re_data.get('id', '')}/")
                    title = seo.get('anchor', props.get('caption', f"Stan – {macrozone}"))

                    results.append({
                        'id': listing_id,
                        'title': title,
                        'location': location_str,
                        'price': price,
                        'area': area,
                        'price_per_m2': ppm2,
                        'url': full_url,
                        'source': 'Nekretnine.rs',
                        'image': ((props.get('photo') or {}).get('urls') or {}).get('large')
                                 or ((props.get('photo') or {}).get('urls') or {}).get('medium'),
                        'rooms': props.get('rooms', ''),
                        **parse_latlng(location),
                    })
                except Exception as e:
                    logger.debug(f"[Nekretnine.rs] oglas greška: {e}")

        except Exception as e:
            logger.error(f"[Nekretnine.rs] greška strana {page}: {e}")
            break

        time.sleep(2)

    logger.info(f"[Nekretnine.rs] Ukupno u traženim lokacijama: {len(results)}")
    return results

# ============================================================
# ZAJEDNIČKI SPISAK SCRAPERA + FILTER (koristi main, --debug i --listen)
# ============================================================

# Halo Oglasi (stanovi) radi lokalno ali GitHub Actions IP dobija 403,
# zato je van SCRAPERS_ACTIONS. --debug i --listen (koji se pokreću lokalno)
# koriste SCRAPERS_ALL i time ga uključuju.
SCRAPERS_ALL = [
    ('Halo Oglasi', scrape_halooglasi),
    ('4zida.rs', scrape_4zida),
    ('City Expert', scrape_cityexpert),
    ('Nekretnine.rs', scrape_nekretnine),
    ('Halo Zemljište', scrape_halooglasi_zemljiste),
]
SCRAPERS_ACTIONS = [s for s in SCRAPERS_ALL if s[0] != 'Halo Oglasi']


class _ErrorCollector(logging.Handler):
    """Hvata ERROR poruke dok radi jedan scraper (scraperi sami hvataju
    izuzetke i vrate [], pa bez ovoga ne razlikujemo '0 oglasa' od '403')."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def run_scrapers_collect(config, scrapers, stats=None):
    """Pokreni listu (naziv, funkcija) scrapera i skupi sve rezultate. Pad jednog ne ruši ostale.
    Ako je prosleđen dict `stats`, upisuje stats[naziv] = (broj_oglasa, [greške])."""
    all_listings = []
    for name, fn in scrapers:
        collector = _ErrorCollector()
        logger.addHandler(collector)
        found = []
        try:
            found = fn(config)
            logger.info(f"✔ {name}: {len(found)} oglasa")
            all_listings.extend(found)
        except Exception as e:
            logger.error(f"✘ {name} pao: {e}")
        finally:
            logger.removeHandler(collector)
        if stats is not None:
            stats[name] = (len(found), collector.messages)
    return all_listings


def run_provera(config):
    """--provera: pokreni sve scrapere jednom, ispiši da li svaki sajt radi
    i pošalji isti izveštaj na Telegram. Ne šalje oglase i ne dira seen fajlove."""
    stats = {}
    run_scrapers_collect(config, SCRAPERS_ALL, stats)

    lines = []
    all_ok = True
    for name, (count, errors) in stats.items():
        if errors:
            all_ok = False
            err = errors[0]
            if '403' in err:
                reason = '403 — sajt blokira zahtev'
            else:
                reason = err[:150]
            lines.append(f"❌ {name}: NE RADI ({reason})")
        elif count == 0:
            all_ok = False
            lines.append(f"⚠️ {name}: 0 oglasa (bez greške — sumnjivo, proveri)")
        else:
            lines.append(f"✅ {name}: {count} oglasa")

    verdict = ("✅ SVE RADI — možeš da pokreneš podesi_automatski.bat"
               if all_ok else "❌ NEŠTO NE RADI — ne pokreći još automatsko, pošalji ovo Claudeu")
    report = "🔎 Provera scrapera sa ovog računara\n\n" + "\n".join(lines) + "\n\n" + verdict

    print("\n" + "=" * 60)
    print(report)
    print("=" * 60)

    token = config.get('telegram_token', '')
    chat_id = config.get('telegram_chat_id', '')
    if token and chat_id:
        ok = send_telegram(token, chat_id, report)
        print("📨 Izveštaj poslat na Telegram." if ok else "❌ Telegram slanje NIJE uspelo — proveri token/chat ID u config.json!")
    else:
        print("❌ Telegram token ili chat ID nisu podešeni u config.json — notifikacije neće stizati!")
    return all_ok


MIN_SANE_FLAT_PRICE = 10_000  # €; ispod ovoga oglas za stan smatramo greškom


def filter_match(listing, targets, max_ppm2, max_total):
    """Da li oglas prolazi lokacijski + cenovni filter.
    max_ppm2=None → cenovni cap po m² se ne primenjuje (koristi se za /sviN komandu).
    Zemljišta su već filtrirana unutar scrapera (price_per_m2 kod njih je cena PO ARU,
    ne po m² — zato se cenovni filteri za stanove ne primenjuju na njih ovde)."""
    loc_ok = is_target_location(listing.get('location', ''), targets)
    if listing.get('source') == 'Halo Zemljište':
        price_ok = True
        total_ok = True
    else:
        price_val = listing.get('price')
        # Cena stana ispod 10.000 € je skoro sigurno greška u oglasu (npr. 4zida
        # "Humska 10, 4.500€, 46m²" = 98 €/m²) ili kirija upisana kao prodaja.
        # Bez ovoga takvi oglasi prolaze filter jer je €/m² "jeftin".
        if price_val is not None and price_val < MIN_SANE_FLAT_PRICE:
            return False
        price_ok = max_ppm2 is None or is_good_price(listing.get('price_per_m2'), max_ppm2)
        total_ok = max_total is None or (price_val is not None and price_val <= max_total)
    return loc_ok and price_ok and total_ok


# ============================================================
# TELEGRAM KOMANDE (/svi, /svi<broj>) — na zahtev, ne čeka se seen.json
# ============================================================

TELEGRAM_CMD_RE = re.compile(r'^/svi(\d+)?\b')
CRITERIA_CMD_RE = re.compile(r'^/(cena|m2|lokacije|kriterijumi|pomoc|pomoć|help|start)(?:@\w+)?\b\s*(.*)$', re.I | re.S)

HELP_TEXT = (
    "🤖 <b>Komande</b>\n"
    "/kriterijumi — trenutni kriterijumi\n"
    "/cena 150000 — max ukupna cena (/cena bez = bez limita)\n"
    "/m2 2000 — max cena po m² (/m2 bez = bez limita)\n"
    "/lokacije Zemun, Novi Beograd — zameni spisak\n"
    "/lokacije +Vračar ili -Zemun — dodaj / izbaci\n"
    "/lokacije sve — ceo Beograd\n"
    "/svi — svi trenutni oglasi po kriterijumima\n"
    "/svi100 — svi do 100.000 €"
)


def format_criteria(config):
    total = config.get('max_total_price')
    ppm2 = config.get('max_price_per_m2')
    locs = config.get('target_locations') or []
    eur = lambda n: f"{n:,.0f} €".replace(',', '.')
    return (
        "📋 <b>Kriterijumi za Telegram</b>\n"
        f"💶 Cena: {'do ' + eur(total) if total else 'bez limita'}\n"
        f"📐 Po m²: {'do ' + eur(ppm2) if ppm2 else 'bez limita'}\n"
        f"📍 Lokacije: {'ceo Beograd' if not locs or '*' in locs else ', '.join(locs)}"
    )


def parse_amount(text):
    """'150000', '150.000', '150k', '150' (= hiljade) → int; 'bez'/'0' → None. Greška → ValueError."""
    t = text.strip().lower().replace('€', '').replace('eur', '').strip()
    if t in ('bez', 'nema', 'sve', '0', 'off', '-'):
        return None
    mult = 1000 if t.endswith('k') else 1
    t = t.rstrip('k').replace('.', '').replace(',', '').replace(' ', '')
    n = int(t) * mult
    if n < 0:
        raise ValueError
    return n


def save_criteria(config):
    data = {k: config.get(k) for k in CRITERIA_KEYS}
    with open(CRITERIA_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def handle_criteria_command(config, text):
    """Obradi /cena, /m2, /lokacije, /kriterijumi, /pomoc. Menja config (i kriterijumi.json).
    Vraća (odgovor, promenjeno) ili None ako tekst nije ova komanda."""
    m = CRITERIA_CMD_RE.match(text.strip())
    if not m:
        return None
    cmd, arg = m.group(1).lower(), m.group(2).strip()
    if cmd in ('pomoc', 'pomoć', 'help', 'start'):
        return HELP_TEXT, False
    if cmd == 'kriterijumi' or not arg:
        return format_criteria(config) + "\n\n/pomoc za komande", False

    if cmd in ('cena', 'm2'):
        try:
            n = parse_amount(arg)
        except ValueError:
            return f"❌ Ne razumem iznos '{arg}'. Primer: /{cmd} {'150000' if cmd == 'cena' else '2000'}", False
        if n is not None and cmd == 'cena' and n < 1000:
            n *= 1000  # /cena 150 → 150.000 €
        key = 'max_total_price' if cmd == 'cena' else 'max_price_per_m2'
        config[key] = n
    else:  # lokacije
        locs = [x for x in (config.get('target_locations') or []) if x != '*']
        if arg.lower() in ('sve', 'ceo beograd', 'beograd', '*'):
            locs = ['*']
        elif arg[0] in '+-':
            for part in re.split(r'\s*,\s*', arg):
                if not part:
                    continue
                name = part[1:].strip() if part[0] in '+-' else part
                sign = part[0] if part[0] in '+-' else '+'
                if not name:
                    continue
                existing = [x for x in locs if normalize_text(x) == normalize_text(name)]
                if sign == '+' and not existing:
                    locs.append(name)
                elif sign == '-':
                    locs = [x for x in locs if x not in existing]
        else:
            locs = [x.strip() for x in re.split(r'\s*,\s*', arg) if x.strip()]
        if not locs:
            return "❌ Spisak lokacija bi bio prazan. Za ceo Beograd: /lokacije sve", False
        config['target_locations'] = locs
    save_criteria(config)
    return "✅ Sačuvano.\n\n" + format_criteria(config), True


def fetch_pending_commands(config):
    """Jednom (bez čekanja) pokupi Telegram poruke: kriterijum-komande obradi odmah
    (da važe već u ovom run-u), a /svi komande vrati da se obrade posle skrejpovanja.
    Vraća listu (chat_id, text) za /svi."""
    token = config.get('telegram_token', '')
    allowed = get_allowed_chat_ids(config)
    if not token or not allowed:
        return []
    updates = get_telegram_updates(token, timeout=0)
    if not updates:
        return []
    svi = []
    for upd in updates:
        msg = upd.get('message') or upd.get('channel_post')
        if not msg:
            continue
        chat_id = str(msg.get('chat', {}).get('id', ''))
        text = (msg.get('text') or '').strip()
        if chat_id not in allowed:
            logger.warning(f"⚠️  Ignorišem poruku od nepoznatog chat_id: {chat_id}")
            continue
        res = handle_criteria_command(config, text)
        if res:
            logger.info(f"📩 Komanda '{text[:60]}' od {chat_id}")
            send_telegram(token, chat_id, res[0])
            RUN_COMMANDS.append(text[:60])
        elif TELEGRAM_CMD_RE.match(text):
            svi.append((chat_id, text))
            RUN_COMMANDS.append(text[:60])
    # Potvrdi Telegram-u da su ovi update-ovi obrađeni
    get_telegram_updates(token, offset=updates[-1]['update_id'] + 1, timeout=0)
    return svi


def answer_svi_commands(config, svi, prefetched):
    token = config.get('telegram_token', '')
    for chat_id, text in svi:
        m = TELEGRAM_CMD_RE.match(text)
        override_total = int(m.group(1)) * 1000 if m.group(1) else None
        logger.info(f"📩 Komanda '{text}' od {chat_id}")
        try:
            handle_svi_command(config, chat_id, token, override_total, prefetched=prefetched)
        except Exception as e:
            logger.error(f"❌ Greška u handle_svi_command: {e}")


def get_telegram_updates(token, offset=None, timeout=30):
    """Long-poll Telegram getUpdates. Vraća listu update objekata.
    Ako Telegram vrati 409 (Conflict), znači da druga instanca već sluša
    (npr. lokalni --listen dok Actions pokušava) — tada tiho vraćamo praznu listu."""
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    params = {'timeout': timeout}
    if offset is not None:
        params['offset'] = offset
    try:
        r = requests.get(url, params=params, timeout=timeout + 10, verify=SSL_VERIFY,
                         proxies=NO_PROXIES)
        if r.status_code == 409:
            logger.info("ℹ️  getUpdates 409 — druga instanca (lokalni listener) već sluša, preskačem.")
            if timeout:
                time.sleep(30)  # listener: ne vrti se u krug dok druga instanca sluša
            return []
        r.raise_for_status()
        return r.json().get('result', [])
    except Exception as e:
        logger.error(f"❌ Greška pri getUpdates: {e}")
        return []


SVI_MAX_CARDS = 25


def handle_svi_command(config, chat_id, telegram_token, override_total=None, prefetched=None):
    """/svi → svi trenutni matches po config filterima (bez seen.json ograničenja).
    /svi<N> → isto, ali max ukupna cena = N*1000 €, bez ppm2 ograničenja (brzi pregled).
    prefetched: već prikupljeni oglasi (main() ih ima posle svog run-a) — tada se
    ne skrejpuje ponovo, odgovor je trenutan."""
    targets = config.get('target_locations', ['Beograd'])
    if override_total is not None:
        max_total = override_total
        ppm2_cap = None
    else:
        max_total = config.get('max_total_price')
        ppm2_cap = config.get('max_price_per_m2', 2000)

    cena_txt = f" do {max_total:,.0f} €".replace(',', '.') if max_total else ""

    if prefetched is not None:
        all_listings = prefetched
    else:
        send_telegram(telegram_token, chat_id, f"🔍 Tražim sve oglase{cena_txt}... (30-60s)")
        all_listings = run_scrapers_collect(config, SCRAPERS_ALL)

    matches = [l for l in all_listings if filter_match(l, targets, ppm2_cap, max_total)]

    if not matches:
        send_telegram(telegram_token, chat_id, "😕 Nema oglasa koji ispunjavaju kriterijume trenutno.")
        return

    matches.sort(key=lambda l: l.get('price') or float('inf'))

    header = f"📋 Nađeno {len(matches)} oglasa{cena_txt}"
    send_telegram(telegram_token, chat_id, header)
    time.sleep(1)

    # Prvih SVI_MAX_CARDS kao pune kartice sa slikom; ostatak (ako ih ima) kompaktno,
    # da /svi300 ne pošalje stotine poruka.
    for l in matches[:SVI_MAX_CARDS]:
        send_listing(telegram_token, chat_id, l)
        time.sleep(1.2)
    matches = matches[SVI_MAX_CARDS:]
    if not matches:
        return
    send_telegram(telegram_token, chat_id, f"➕ Još {len(matches)} oglasa (bez slika):")
    time.sleep(1)

    # Kompaktna lista (ne pun format_message po oglasu — previše poruka za spam).
    # Chunk-uje se da ne pređe Telegram limit od 4096 karaktera po poruci.
    chunk = ""
    for l in matches:
        price = f"{l['price']:,.0f}€".replace(',', '.') if l.get('price') else '?'
        is_land = l.get('source') == 'Halo Zemljište'
        ppm2_val = l.get('price_per_m2')
        ppm2 = f" ({ppm2_val:,.0f}€/{'ar' if is_land else 'm²'})".replace(',', '.') if ppm2_val else ''
        title = (l.get('title') or '')[:45]
        line = f"• <b>{price}</b>{ppm2} | {title} | {l.get('location', '')}\n{l.get('url', '')}\n"
        if len(chunk) + len(line) > 3500:
            send_telegram(telegram_token, chat_id, chunk)
            time.sleep(1)
            chunk = ""
        chunk += line + "\n"
    if chunk:
        send_telegram(telegram_token, chat_id, chunk)


def get_allowed_chat_ids(config):
    """Chat ID-ovi kojima je dozvoljeno da šalju komande (glavni + extra iz config-a)."""
    ids = {str(config.get('telegram_chat_id', ''))}
    ids.update(str(x) for x in config.get('telegram_extra_chat_ids', []))
    ids.discard('')
    return ids


def run_telegram_listener(config):
    """Beskonačna petlja: long-poll Telegram, odgovori na /svi i /svi<N> komande.
    Namenjeno za lokalno pokretanje (Task Scheduler), ne za GitHub Actions."""
    token = config.get('telegram_token', '')
    if not token:
        logger.error("❌ Telegram token nije podešen — ne mogu da pokrenem listener.")
        return

    allowed_chat_ids = get_allowed_chat_ids(config)

    logger.info("🤖 Telegram listener pokrenut — komande: /svi, /svi<broj> (npr. /svi100 = do 100.000€)")
    logger.info(f"   Dozvoljeni chat ID-ovi: {', '.join(allowed_chat_ids) or '(nijedan — proveri config!)'}")

    offset = None
    while True:
        try:
            updates = get_telegram_updates(token, offset=offset, timeout=30)
            for upd in updates:
                offset = upd['update_id'] + 1
                msg = upd.get('message') or upd.get('channel_post')
                if not msg:
                    continue
                chat_id = str(msg.get('chat', {}).get('id', ''))
                text = (msg.get('text') or '').strip()

                if chat_id not in allowed_chat_ids:
                    logger.warning(f"⚠️  Ignorišem poruku od nepoznatog chat_id: {chat_id}")
                    continue

                res = handle_criteria_command(config, text)
                if res:
                    logger.info(f"📩 Komanda '{text[:60]}' od {chat_id}")
                    send_telegram(token, chat_id, res[0])
                    if res[1] and git('rev-parse', '--abbrev-ref', 'HEAD')[1].strip() == WEB_BRANCH:
                        git_sync_push([CRITERIA_FILE], 'chore: kriterijumi iz Telegrama')
                    continue

                m = TELEGRAM_CMD_RE.match(text)
                if not m:
                    continue

                logger.info(f"📩 Komanda '{text}' od {chat_id}")
                override_total = int(m.group(1)) * 1000 if m.group(1) else None
                try:
                    handle_svi_command(config, chat_id, token, override_total)
                except Exception as e:
                    logger.error(f"❌ Greška u handle_svi_command: {e}")
                    send_telegram(token, chat_id, f"❌ Greška pri pretrazi: {e}")
        except KeyboardInterrupt:
            logger.info("🛑 Listener zaustavljen (Ctrl+C).")
            break
        except Exception as e:
            logger.error(f"❌ Listener greška: {e}")
            time.sleep(5)


# ============================================================
# MAIN
# ============================================================

# Lokalni (Task Scheduler) run koristi poseban seen fajl: seen.json je u gitu
# i menja ga GitHub Actions, pa bi deljenje pravilo git konflikte.
SEEN_LOCAL_FILE = BASE_DIR / 'seen_local.json'
SEEN_CLOUD_FILE = BASE_DIR / 'seen_cloud.json'
WEB_LISTINGS_FILE = BASE_DIR / 'web' / 'listings.json'


WEB_HALO_FILE = BASE_DIR / 'web' / 'listings_halo.json'
# Dnevnik run-ova za jutarnji izveštaj (odvojeni fajlovi = bez git konflikata)
RUNS_CLOUD_FILE = BASE_DIR / 'runs_cloud.json'
RUNS_LOCAL_FILE = BASE_DIR / 'runs_local.json'
WEB_STATS_FILE = BASE_DIR / 'web' / 'stats.json'
# Grana koju objavljuje Vercel (stanovi-beograd). Lokalni Halo run pushuje ovde.
WEB_BRANCH = 'claude/twitter-access-messaging-anytjb'
# Na sajt ne idu zemljišta (cena je po aru, meša se sa stanovima) — ostaju samo na Telegramu.
WEB_EXCLUDED_SOURCES = {'Halo Zemljište'}


def git(*args):
    # Na Windowsu bez CREATE_NO_WINDOW svaki git poziv iz pythonw otvori prozor terminala.
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    r = subprocess.run(['git', *args], cwd=BASE_DIR, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=120, creationflags=flags,
                       stdin=subprocess.DEVNULL)
    return r.returncode, (r.stdout + r.stderr).strip()


def git_sync_pull():
    """Lokalni run: povuci najnovije (cloud oglase) pre skrejpovanja. Vraća True ako smo na WEB_BRANCH."""
    code, branch = git('rev-parse', '--abbrev-ref', 'HEAD')
    if code != 0 or branch != WEB_BRANCH:
        logger.warning(f"⚠️  Git: lokalna grana je '{branch}', a ne {WEB_BRANCH} — Halo oglasi neće ići na sajt. "
                       f"Pokreni podesi_automatski.bat ponovo.")
        return False
    code, out = git('pull', '--rebase', '--autostash', 'origin', WEB_BRANCH)
    if code != 0:
        logger.warning(f"⚠️  git pull nije uspeo: {out[-300:]}")
    return True


def git_sync_push(paths, message):
    git('add', *[str(p.relative_to(BASE_DIR)) for p in paths])
    code, _ = git('diff', '--staged', '--quiet')
    if code == 0:
        return
    code, out = git('commit', '-m', message)
    if code != 0:
        logger.warning(f"⚠️  git commit nije uspeo: {out[-300:]}")
        return
    for attempt in range(3):
        code, out = git('push', 'origin', f'HEAD:{WEB_BRANCH}')
        if code == 0:
            logger.info("🌐 Halo oglasi poslati na GitHub (sajt se osvežava)")
            return
        git('pull', '--rebase', '--autostash', 'origin', WEB_BRANCH)
        time.sleep(3 * (attempt + 1))
    logger.warning(f"⚠️  git push nije uspeo: {out[-300:]}")


LOCAL_LOG_FILE = BASE_DIR / 'scraper_log.txt'


class _ErrorCollector(logging.Handler):
    """Pamti greške i upozorenja iz jednog run-a (za dnevni izveštaj)."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.items = []

    def emit(self, record):
        if len(self.items) < 10:
            self.items.append(f"{record.levelname}: {record.getMessage()[:200]}")


RUN_COMMANDS = []  # Telegram komande obrađene u ovom run-u


def append_run_log(path, entry, keep_days=7):
    """Dopiše jedan run u JSON log (lista), čuva poslednjih keep_days dana."""
    try:
        with open(path, encoding='utf-8') as f:
            runs = json.load(f)
    except (OSError, ValueError):
        runs = []
    cutoff = time.time() - keep_days * 86400
    runs = [r for r in runs if r.get('ts', 0) >= cutoff] + [entry]
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(runs, f, ensure_ascii=False, separators=(',', ':'))


def main(scrapers=None, seen_file=None, export_file=None, all_locations=False,
         stats_file=None, dup_check_files=(), run_log_file=None, mode='manual'):
    scrapers = scrapers or SCRAPERS_ACTIONS
    seen_file = seen_file or SEEN_FILE
    started = time.time()
    collector = _ErrorCollector()
    logging.getLogger().addHandler(collector)
    try:
        _main(scrapers, seen_file, export_file, all_locations, stats_file, dup_check_files,
              run_log_file, mode, started, collector)
    finally:
        logging.getLogger().removeHandler(collector)


def _main(scrapers, seen_file, export_file, all_locations, stats_file, dup_check_files,
          run_log_file, mode, started, collector):
    logger.info("=" * 50)
    logger.info("🔍 Pokretanje scrapera za stanove")
    logger.info(f"🕐 {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}")
    logger.info("=" * 50)

    config = load_config()
    if all_locations:
        config['all_locations'] = True
    # Telegram komande: /cena, /m2, /lokacije važe odmah; /svi se odgovara posle skrejpovanja.
    try:
        pending_svi = fetch_pending_commands(config)
    except Exception as e:
        logger.error(f"❌ Greška pri obradi Telegram komandi: {e}")
        pending_svi = []
    # Prvi run sa novim seen fajlom je "tih": samo zapamti sve postojeće oglase,
    # inače bi odjednom stigle desetine notifikacija za stare oglase.
    first_run = not seen_file.exists()
    seen = load_seen(seen_file)
    if first_run:
        logger.info(f"🆕 {seen_file.name} ne postoji — prvi run je tih (samo pamti postojeće oglase)")

    telegram_token = config.get('telegram_token', '')
    telegram_chat_id = config.get('telegram_chat_id', '')
    max_ppm2 = config.get('max_price_per_m2', 2000)
    max_total = config.get('max_total_price', None)
    targets = config.get('target_locations', ['Beograd'])

    if not telegram_token:
        logger.warning("⚠️  Telegram token nije podešen!")
    if not telegram_chat_id:
        logger.warning("⚠️  Telegram chat ID nije podešen!")

    logger.info(f"🎯 Lokacije: {', '.join(targets)}")
    logger.info(f"💶 Max cena/m²: {max_ppm2} €")
    logger.info(f"👁️  Već viđeno: {len(seen)} oglasa")

    all_listings = run_scrapers_collect(config, scrapers)

    logger.info(f"\n📦 Ukupno: {len(all_listings)} oglasa")

    # Ako je pokrenut --listen u pozadini (drugi proces), proveri Telegram komande
    # ovde nije potrebno — main() i listener su odvojeni CLI modovi.

    new_total = 0
    sent_total = 0
    sent_items = []
    drop_items = []

    # Ključevi već poznatih oglasa (svi sajtovi, prethodni run). Novi oglas sa istim
    # ključem je isti stan sa drugog sajta ili ponovo postavljen oglas — bez poruke.
    known_keys = {}
    for f in dup_check_files:
        for it in web_export.load_listings(f):
            if it.get('dup_key'):
                known_keys.setdefault(it['dup_key'], it.get('id'))

    for listing in all_listings:
        lid = listing.get('id')
        if not lid:
            continue

        is_new = lid not in seen
        if not is_new:
            # Osveži timestamp — oglas je i dalje živ u feedu, ne sme da
            # ispadne iz seen.json posle 30 dana pa da stigne duplikat.
            seen[lid] = time.time()
            continue

        new_total += 1

        if first_run:
            seen[lid] = time.time()
            continue

        key = web_export.dup_key({
            'price': listing.get('price'), 'area': listing.get('area'),
            'district': web_export.normalize_district(listing.get('location'))})
        if key and known_keys.get(key) not in (None, lid):
            logger.info(f"🔁 Duplikat (isti stan već viđen kao {known_keys[key]}), bez poruke: {lid}")
            seen[lid] = time.time()
            continue
        if key:
            known_keys.setdefault(key, lid)

        if filter_match(listing, targets, max_ppm2, max_total):
            # 'or 0' a ne default u .get(): ključ postoji sa vrednošću None
            # (npr. zemljište bez cene) → .get(key, 0) vraća None → crash na :.0f
            ppm2 = listing.get('price_per_m2') or 0
            unit = '€/ar' if listing.get('source') == 'Halo Zemljište' else '€/m²'
            logger.info(
                f"🎯 MATCH: [{listing['source']}] {listing['title']} | "
                f"{ppm2:.0f}{unit} | {listing['url']}"
            )
            if telegram_token and telegram_chat_id:
                extra = [str(x) for x in config.get('telegram_extra_chat_ids', [])]
                all_chat_ids = list(dict.fromkeys([str(telegram_chat_id)] + extra))  # deduplikacija
                any_sent = False
                for cid in all_chat_ids:
                    ok = send_listing(telegram_token, cid, listing)
                    if ok:
                        sent_total += 1
                        any_sent = True
                    time.sleep(1.5)
                if any_sent:
                    seen[lid] = time.time()
                    sent_items.append({k: listing.get(k) for k in ('source', 'title', 'location', 'price', 'url')})
                else:
                    # Nijedno slanje nije uspelo — NE upisujemo u seen,
                    # sledeći run će ponovo pokušati da pošalje ovaj match.
                    logger.warning(f"⚠️  Slanje nije uspelo, oglas ostaje za sledeći run: {lid}")
            else:
                seen[lid] = time.time()
        else:
            # Nije match — zapamti da ga ne procenjujemo ponovo.
            # (Napomena: posle labavljenja filtera pokreni --clear-seen)
            seen[lid] = time.time()

    drops_sent = 0
    if export_file:
        web_listings = [l for l in all_listings if l.get('source') not in WEB_EXCLUDED_SOURCES]
        items, drops = web_export.build_items(
            web_listings, web_export.load_listings(export_file),
            lambda l: filter_match(l, targets, max_ppm2, max_total))
        web_export.write_listings(export_file, items, {
            'max_price_per_m2': max_ppm2, 'max_total_price': max_total, 'locations': targets})
        logger.info(f"🌐 {export_file.name}: {len(items)} oglasa ({sum(x['match'] for x in items)} po kriterijumima)")
        if stats_file:
            web_export.update_stats_history(stats_file, items)
        # Pad cene na oglasu koji (sada) prolazi kriterijume → poruka
        for item, old_price in drops:
            logger.info(f"📉 Pojeftinio {old_price:.0f} → {item['price']:.0f} €: {item['url']}")
            if not (item['match'] and telegram_token and telegram_chat_id):
                continue
            msg = web_export.format_drop_message(item, old_price)
            extra = [str(x) for x in config.get('telegram_extra_chat_ids', [])]
            for cid in dict.fromkeys([str(telegram_chat_id)] + extra):
                ok = (item.get('image') and send_telegram_photo(telegram_token, cid, item['image'], msg)) \
                    or send_telegram(telegram_token, cid, msg)
                drops_sent += bool(ok)
                time.sleep(1.5)
            drop_items.append({'title': item.get('title'), 'location': item.get('location'),
                               'old': old_price, 'price': item['price'], 'url': item['url']})

    logger.info(f"\n📊 Rezultati:")
    logger.info(f"   Novi oglasi: {new_total}")
    logger.info(f"   Notifikacije poslate: {sent_total}")
    logger.info(f"   Pojeftinili (poruke): {drops_sent}")

    save_seen(seen, seen_file)

    # Odgovori na eventualne /svi komande poslate dok lokalni listener nije radio.
    # Koristi oglase iz ovog run-a (prefetched) — bez ponovnog skrejpovanja.
    # Greška ovde ne sme da obori ceo run, zato try/except.
    try:
        answer_svi_commands(config, pending_svi, all_listings)
    except Exception as e:
        logger.error(f"❌ Greška pri obradi Telegram komandi: {e}")

    if run_log_file:
        by_source = {}
        for l in all_listings:
            by_source[l.get('source', '?')] = by_source.get(l.get('source', '?'), 0) + 1
        try:
            append_run_log(run_log_file, {
                'ts': int(started), 'duration': int(time.time() - started), 'mode': mode,
                'scraped': by_source, 'new': new_total, 'sent': sent_total,
                'sent_items': sent_items[:20], 'drops': drop_items[:20],
                'commands': RUN_COMMANDS[:10], 'problems': collector.items,
            })
        except Exception as e:
            logger.error(f"❌ Ne mogu da upišem {run_log_file}: {e}")

    logger.info("✅ Scraping završen.\n")


if __name__ == '__main__':
    import sys

    # Fix za Windows konzolu koja ne podržava UTF-8 po defaultu
    # pythonw (Task Scheduler, bez prozora) nema konzolu: stdout/stderr su None
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')

    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ('utf-8', 'utf8'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if sys.stderr.encoding and sys.stderr.encoding.lower() not in ('utf-8', 'utf8'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')

    if '--test-telegram' in sys.argv:
        config = load_config()
        token = config.get('telegram_token', '')
        chat_id = config.get('telegram_chat_id', '')
        print(f"Token: {token[:10]}... | Chat ID: {chat_id}")
        if not token or not chat_id:
            print("❌ Token ili chat ID nisu podešeni u config.json!")
        else:
            ok = send_telegram(token, chat_id, "✅ Test poruka — scraper radi!")
            print("✅ Poruka poslata!" if ok else "❌ Greška pri slanju!")
        sys.exit(0)

    if '--clear-seen' in sys.argv:
        save_seen({})
        print("✅ seen.json je obrisan — sledeći run će poslati sve oglase koji prođu filter.")
        sys.exit(0)

    if '--provera' in sys.argv:
        ok = run_provera(load_config())
        sys.exit(0 if ok else 1)

    if '--local' in sys.argv or '--local-all' in sys.argv:
        # Lokalni automatski run (Task Scheduler, svaki sat) na kućnom računaru.
        # Radi SAMO Halo (stanovi + zemljišta) — ostale sajtove radi cloud run, pa
        # nema duplih poruka. Halo stanovi idu na sajt preko web/listings_halo.json
        # (git push na WEB_BRANCH). --local-all = stari režim, svi sajtovi, bez sajta.
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(LOCAL_LOG_FILE, maxBytes=1_000_000, backupCount=1, encoding='utf-8')
        fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
        logging.getLogger().addHandler(fh)
        try:
            if '--local-all' in sys.argv:
                main(scrapers=SCRAPERS_ALL, seen_file=SEEN_LOCAL_FILE)
            else:
                on_branch = git_sync_pull()
                main(scrapers=[s for s in SCRAPERS_ALL if s[0].startswith('Halo')],
                     seen_file=SEEN_LOCAL_FILE,
                     export_file=WEB_HALO_FILE if on_branch else None,
                     dup_check_files=(WEB_LISTINGS_FILE, WEB_HALO_FILE),
                     run_log_file=RUNS_LOCAL_FILE if on_branch else None, mode='racunar (Halo)')
                if on_branch:
                    git_sync_push([p for p in (WEB_HALO_FILE, CRITERIA_FILE, RUNS_LOCAL_FILE) if p.exists()], 'chore: Halo oglasi za web')
        except Exception:
            logger.exception("❌ Lokalni run pao")
            sys.exit(1)
        sys.exit(0)

    if CLOUD:
        # Satni run u Claude Code cloud sesiji: Halo blokira serverske IP
        # adrese (403), pa samo ostali sajtovi; sopstveni seen fajl koji
        # sesija posle svakog runa commituje na granu.
        try:
            main(scrapers=[s for s in SCRAPERS_ALL if not s[0].startswith('Halo')],
                 seen_file=SEEN_CLOUD_FILE, export_file=WEB_LISTINGS_FILE,
                 all_locations=True, stats_file=WEB_STATS_FILE,
                 dup_check_files=(WEB_LISTINGS_FILE, WEB_HALO_FILE),
                 run_log_file=RUNS_CLOUD_FILE, mode='cloud')
        except Exception:
            logger.exception("❌ Cloud run pao")
            sys.exit(1)
        sys.exit(0)

    if '--listen' in sys.argv:
        # Lokalno radi u pozadini (pythonw, bez prozora) — log ide u fajl.
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(BASE_DIR / 'listener_log.txt', maxBytes=500_000, backupCount=1, encoding='utf-8')
        fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
        logging.getLogger().addHandler(fh)
        config = load_config()
        run_telegram_listener(config)
        sys.exit(0)

    if '--debug' in sys.argv:
        config = load_config()
        max_ppm2 = config.get('max_price_per_m2', 1500)
        max_total = config.get('max_total_price')
        targets = config.get('target_locations', ['Novi Beograd', 'Zemun', 'Ledine', 'Bezanija'])
        all_listings = run_scrapers_collect(config, SCRAPERS_ALL)

        print(f"\n{'='*60}")
        print(f"Ukupno nađeno: {len(all_listings)} oglasa")

        matches = [l for l in all_listings if filter_match(l, targets, max_ppm2, max_total)]
        print(f"Prolazi filter (lokacija + cena ≤ {max_ppm2}€/m² za stanove): {len(matches)}")
        print(f"{'='*60}")
        for l in matches:
            unit = '€/ar' if l.get('source') == 'Halo Zemljište' else '€/m²'
            print(f"  [{l['source']}] {l['title']} | {l.get('price_per_m2') or 0:.0f}{unit} | {l['url']}")
        if not matches:
            print("\nNema oglasa koji prolaze filter. Distribucija cena/m²:")
            loc_listings = [l for l in all_listings if is_target_location(l.get('location', ''), targets)]
            print(f"  Oglasi u tražnim lokacijama: {len(loc_listings)}")
            prices = [l['price_per_m2'] for l in loc_listings if l.get('price_per_m2')]
            if prices:
                print(f"  Min: {min(prices):.0f}€/m² | Max: {max(prices):.0f}€/m² | Prosek: {sum(prices)/len(prices):.0f}€/m²")
        sys.exit(0)

    main()
