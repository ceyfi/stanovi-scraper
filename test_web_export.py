import web_export as w


def test_district():
    assert w.normalize_district('Bulbulder, Zvezdara opština, Beograd') == 'Zvezdara'
    assert w.normalize_district('Novi Beograd, Blok 45 - 44, Beograd') == 'Novi Beograd'
    assert w.normalize_district('Blok 65') == 'Novi Beograd'
    assert w.normalize_district('Beograd na vodi, Savski Venac, Beograd') == 'Savski Venac'
    assert w.normalize_district('Vračar, Grčića Milenka') == 'Vračar'
    assert w.normalize_district('Dorćol') == 'Stari Grad'
    assert w.normalize_district('Zemun Polje') == 'Zemun'
    assert w.normalize_district('Beograd') == 'Ostalo'
    assert w.normalize_district('') == 'Ostalo'


def test_rooms():
    assert w.normalize_rooms('3.0') == 3.0
    assert w.normalize_rooms('3') == 3.0
    assert w.normalize_rooms('5+') == 5.0
    assert w.normalize_rooms('Trosoban stan') == 3.0
    assert w.normalize_rooms('', 'Dvoiposoban stan na prodaju') == 2.5
    assert w.normalize_rooms('Garsonjera') == 0.5
    assert w.normalize_rooms('', 'Lep stan') is None


def _l(lid, price, area=50, loc='Zvezdara', src='4zida.rs'):
    return {'id': lid, 'title': 't', 'location': loc, 'price': price, 'area': area,
            'price_per_m2': price / area if price else None, 'source': src, 'url': 'https://x'}


def test_history_and_drops():
    items, drops = w.build_items([_l('a', 100000)], [], lambda l: True, now=1000)
    assert drops == [] and items[0]['price_history'] == [[1000, 100000]]
    items2, drops2 = w.build_items([_l('a', 95000)], items, lambda l: True, now=2000)
    assert items2[0]['first_seen'] == 1000
    assert items2[0]['price_history'] == [[1000, 100000], [2000, 95000]]
    assert len(drops2) == 1 and drops2[0][1] == 100000
    # ista cena -> nema novog unosa ni pada
    items3, drops3 = w.build_items([_l('a', 95000)], items2, lambda l: True, now=3000)
    assert len(items3[0]['price_history']) == 2 and drops3 == []
    # stari fajl bez istorije -> istorija se pravi iz stare cene
    old = [{'id': 'a', 'price': 110000, 'first_seen': 500}]
    items4, drops4 = w.build_items([_l('a', 100000)], old, lambda l: True, now=4000)
    assert items4[0]['price_history'] == [[500, 110000], [4000, 100000]] and len(drops4) == 1


def test_suspicious_and_dup_key():
    items, _ = w.build_items([_l('a', 20000, 50), _l('b', 100000, 50)], [], lambda l: False)
    by = {i['id']: i for i in items}
    assert by['a']['suspicious'] and not by['b']['suspicious']
    assert w.dup_key({'price': 100200, 'area': 50.4, 'district': 'Zvezdara'}) == \
        w.dup_key({'price': 100000, 'area': 50, 'district': 'Zvezdara'})
    assert w.dup_key({'price': None, 'area': 50}) is None


def test_drop_message():
    item = {'price': 95000, 'title': 'Stan', 'location': 'Zvezdara', 'area': 50,
            'price_per_m2': 1900, 'url': 'https://x', 'source': '4zida.rs'}
    msg = w.format_drop_message(item, 100000)
    assert '5.000 €' in msg and '−5%' in msg and '<s>100.000 €</s>' in msg


def test_parse_latlng():
    import scraper
    assert scraper.parse_latlng('44.80348, 20.37917') == {'lat': 44.80348, 'lng': 20.37917}
    assert scraper.parse_latlng({'latitude': 44.8, 'longitude': 20.4}) == {'lat': 44.8, 'lng': 20.4}
    assert scraper.parse_latlng('0, 0') == {}
    assert scraper.parse_latlng(None) == {}


def test_cityexpert_url():
    import scraper
    ad = {'propId': 80232, 'structure': '2.5', 'street': 'Jurija Gagarina', 'municipality': 'Novi Beograd'}
    assert scraper.cityexpert_url(ad, {}) == \
        'https://cityexpert.rs/prodaja-nekretnina/beograd/80232/dvoiposoban-stan-jurija-gagarina-novi-beograd'
    ad = {'propId': 78117, 'structure': '2.0', 'street': 'Ljube Tadića', 'municipality': 'Zvezdara'}
    assert scraper.cityexpert_url(ad, {}).endswith('/78117/dvosoban-stan-ljube-tadica-zvezdara')
    assert scraper.cityexpert_url(ad, {'78117': 'https://x/y'}) == 'https://x/y'


def test_criteria_commands(tmp_path, monkeypatch):
    import scraper
    monkeypatch.setattr(scraper, 'CRITERIA_FILE', tmp_path / 'k.json')
    cfg = {'max_total_price': 250000, 'max_price_per_m2': 2000, 'target_locations': ['Zemun', 'Novi Beograd']}
    h = scraper.handle_criteria_command
    assert h(cfg, 'zdravo') is None
    assert h(cfg, '/svi100') is None
    r, changed = h(cfg, '/cena 150000'); assert changed and cfg['max_total_price'] == 150000 and '150.000 €' in r
    h(cfg, '/cena 120.000'); assert cfg['max_total_price'] == 120000
    h(cfg, '/cena 90'); assert cfg['max_total_price'] == 90000
    h(cfg, '/cena bez'); assert cfg['max_total_price'] is None
    assert h(cfg, '/cena abc')[1] is False
    h(cfg, '/m2 1800'); assert cfg['max_price_per_m2'] == 1800
    h(cfg, '/lokacije +Vračar, -Zemun'); assert cfg['target_locations'] == ['Novi Beograd', 'Vračar']
    h(cfg, '/lokacije sve'); assert cfg['target_locations'] == ['*']
    assert scraper.is_target_location('Bilo gde', cfg['target_locations'])
    h(cfg, '/lokacije Zemun, Stari Grad'); assert cfg['target_locations'] == ['Zemun', 'Stari Grad']
    assert h(cfg, '/kriterijumi')[1] is False
    import json
    saved = json.load(open(tmp_path / 'k.json'))
    assert saved == {'max_total_price': None, 'max_price_per_m2': 1800, 'target_locations': ['Zemun', 'Stari Grad']}


def test_append_run_log(tmp_path):
    import scraper, json, time
    p = tmp_path / 'r.json'
    json.dump([{'ts': 1}, {'ts': int(time.time()) - 100}], open(p, 'w'))
    scraper.append_run_log(p, {'ts': int(time.time()), 'new': 2})
    runs = json.load(open(p))
    assert len(runs) == 2 and runs[-1]['new'] == 2
