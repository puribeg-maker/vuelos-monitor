import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor as m  # noqa: E402

# Textos reales capturados de Google Flights (29-nov-2026, 5 pasajeros)
OUTBOUND = """Resultados de búsqueda
9 resultados devueltos.
Mejores opciones
Los más bajos
desde 459.165 CLP
Ordenados por vuelos destacados
20:01
–
21:24
LATAMOperado por Latam Airlines Group
1 h 23 min
SCL–ZCO
Directo
356 kg CO2e
Promedio emisiones
459.165 CLP
ida y vuelta
16:59
–
18:22
LATAMOperado por Latam Airlines Group
1 h 23 min
SCL–ZCO
Directo
459.720 CLP
ida y vuelta
10:26
–
11:48
Sky Airline
1 h 22 min
SCL–ZCO
Directo
267 kg CO2e
-26 % de emisiones
554.643 CLP
ida y vuelta
Información sobre precios
Otros vuelos de ida
17:50
–
19:13
LATAMOperado por Latam Airlines Group
1 h 23 min
SCL–ZCO
Directo
629.900 CLP
ida y vuelta
"""

RETURNS = """Seleccionar vuelta a Santiago
10:06
–
11:28
LATAMOperado por Latam Airlines Group
1 h 22 min
ZCO–SCL
Directo
459.720 CLP
ida y vuelta
Otros vuelos de vuelta
8:08
–
9:31
LATAMOperado por Latam Airlines Group
459.720 CLP
ida y vuelta
18:42
–
20:04
LATAMOperado por Latam Airlines Group
637.050 CLP
ida y vuelta
"""

SKY_NO_PRICE = """Seleccionar vuelta a Santiago
9:50
–
11:11
Sky Airline
1 h 21 min
ZCO–SCL
Directo
279 kg CO2e
-26 % de emisiones
Precio no disponible
"""

BOOKING = """Resumen del itinerario
Santiago
Temuco
Ida y vueltaTurista
5 pasajeros
365.161 CLP
Precio total más bajo
Vuelos seleccionados
"""

AL = {"drop_min_clp": 5000, "rebound_pct": 8, "buy_by_date": "2026-12-10",
      "renotify_hours": 6, "fail_alert_after": 4}
F = {"id": "x", "label": "Sky", "target_clp": 380000}
TODAY = date(2026, 11, 29)


def test_parse_outbound():
    rows = m.parse_results(OUTBOUND)
    assert [(r["dep"], r["airline"], r["price"]) for r in rows] == [
        ("20:01", "latam", 459165), ("16:59", "latam", 459720),
        ("10:26", "sky", 554643), ("17:50", "latam", 629900)]
    assert m.find_row(rows, "10:26", "sky")["price"] == 554643


def test_parse_returns_and_unnormalized_time():
    rows = m.parse_results(RETURNS)
    assert m.find_row(rows, "10:06", "latam")["price"] == 459720
    assert m.find_row(rows, "08:08", "latam")["price"] == 459720  # "08:08" == "8:08"


def test_parse_flat_text_single_line():
    flat = "20:01 – 21:24 LATAM 1 h 23 min 459.165 CLP ida y vuelta 10:26 – 11:48 Sky Airline 554.643 CLP ida y vuelta"
    rows = m.parse_results(flat)
    assert [r["price"] for r in rows] == [459165, 554643]


def test_sky_price_unavailable_and_booking_page():
    rows = m.parse_results(SKY_NO_PRICE)
    assert rows[0]["airline"] == "sky" and rows[0]["price"] is None
    assert m.parse_booking_price(BOOKING) == 365161


def test_implausible_price_is_dropped():
    assert m.parse_results("10:00 – 11:00 LATAM 1.500 CLP ida y vuelta")[0]["price"] is None


def ev(price, st, **kw):
    f = {**F, **kw}
    return m.evaluate(f, {"found": True, "price": price}, st, AL, TODAY)


def test_first_reading_no_alert_unless_target():
    st = {}
    assert ev(554643, st) == []
    assert st["last"] == 554643 and st["min"] == 554643


def test_drop_alert_and_new_min():
    st = {"last": 554643, "min": 365161}
    events = ev(500000, st)
    assert [e["reason"] for e in events] == ["drop"]
    assert "nuevo mínimo" not in events[0]["msg"]
    st = {"last": 400000, "min": 400000}
    assert "nuevo mínimo" in ev(390000, st)[0]["msg"]


def test_small_drop_ignored():
    assert ev(397000, {"last": 400000, "min": 400000}) == []


def test_target_triggers_buy():
    events = ev(379000, {"last": 400000, "min": 400000})
    assert {e["reason"] for e in events} == {"drop", "target"}


def test_rebound_triggers_buy_only_when_rising():
    st = {"last": 370000, "min": 365000}
    assert [e["reason"] for e in ev(400000, st)] == ["rebound"]
    st = {"last": 400000, "min": 365000}  # sigue alto pero no sube
    assert ev(400000, st) == []


def test_deadline_triggers_buy():
    st = {"last": 500000, "min": 500000}
    out = m.evaluate(F, {"found": True, "price": 500000}, st, AL, date(2026, 12, 10))
    assert [e["reason"] for e in out] == ["deadline"]


def test_gone_after_two_misses():
    st = {"last": 500000, "min": 500000}
    gone = {"found": False, "price": None}
    assert m.evaluate(F, gone, st, AL, TODAY) == []
    assert [e["reason"] for e in m.evaluate(F, gone, st, AL, TODAY)] == ["gone"]


def test_scrape_error_does_not_count_as_gone():
    st = {"last": 500000, "min": 500000}
    err = {"found": True, "price": None, "error": True}
    for _ in range(3):
        assert m.evaluate(F, err, st, AL, TODAY) == []
    assert st.get("missing", 0) == 0


def test_throttle():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=m.TZ)
    notified = {"k": datetime(2026, 11, 29, 8, 0, tzinfo=m.TZ).isoformat()}
    assert m.is_throttled(notified, "k", now, 6)
    assert not m.is_throttled(notified, "k", now, 3)
    assert not m.is_throttled(notified, "otro", now, 6)


def test_clp_format():
    assert m.clp(459720) == "$459.720" and m.clp(None) == "—"


ROUTE = {"origin": "SCL", "dest": "ZCO", "depart": "2026-12-25",
         "return_dates": ["2026-12-30", "2026-12-31"], "passengers": 5}


def test_email_subject_buy_vs_drop():
    opts = [{"id": "x", "label": "Sky", "target_clp": 380000}]
    state = {"flights": {"x": {"min": 365161}}}
    res = {"x": {"price": 370000, "ret_time": "10:13"}}
    now = datetime(2026, 11, 29, 12, 0, tzinfo=m.TZ)
    s1, b1 = m.build_email(opts, ROUTE, state, res, [{"kind": "buy", "id": "x", "reason": "target", "msg": "Sky: x"}], now)
    s2, _ = m.build_email(opts, ROUTE, state, res, [{"kind": "drop", "id": "x", "reason": "drop", "msg": "Sky: x"}], now)
    assert s1.startswith("🚨 COMPRAR YA") and s2.startswith("✈️ Bajó")
    assert "vuelta 10:13" in b1 and "vuelta 30-dic" in b1 and "vuelta 31-dic" in b1


def test_search_url_uses_return_date():
    u30 = m.search_url(ROUTE, "2026-12-30")
    u31 = m.search_url(ROUTE, "2026-12-31")
    assert "through%202026-12-30" in u30 and "through%202026-12-31" in u31
    assert "5%20passengers" in u30 and "curr=CLP" in u30 and "gl=CL" in u30


def test_expand_options_two_dates():
    cfg = {"route": ROUTE, "flights": [
        {"id": "sky-1026", "label": "Sky 10:26",
         "target_clp": {"2026-12-31": 380000, "2026-12-30": 480000}}]}
    o30, o31 = m.expand_options(cfg)
    assert o30["id"] == "sky-1026@12-30" and o30["target_clp"] == 480000
    assert o31["id"] == "sky-1026@12-31" and o31["target_clp"] == 380000
    assert o31["label"] == "Sky 10:26 · vuelta 31-dic" and o31["ret_date"] == "2026-12-31"


def test_expand_options_scalar_target_and_legacy_return():
    cfg = {"route": {**{k: v for k, v in ROUTE.items() if k != "return_dates"}, "return": "2026-12-31"},
           "flights": [{"id": "a", "label": "A", "target_clp": 100}]}
    (o,) = m.expand_options(cfg)
    assert o["id"] == "a@12-31" and o["target_clp"] == 100


RETS_30 = [
    {"dep": "10:13", "arr": "11:34", "airline": "sky", "price": 524586},
    {"dep": "20:48", "arr": "22:09", "airline": "sky", "price": 543871},
]
RETS_31 = [
    {"dep": "10:06", "arr": "11:28", "airline": "latam", "price": 459720},
    {"dep": "20:06", "arr": "21:28", "airline": "latam", "price": 459720},
    {"dep": "8:08", "arr": "9:31", "airline": "latam", "price": 459720},
    {"dep": "18:42", "arr": "20:04", "airline": "latam", "price": 637050},
]


def test_select_return_window_excludes_evening():
    assert m.select_return(RETS_30, "sky")["dep"] == "10:13"


def test_select_return_tie_prefers_closest_to_10am():
    assert m.select_return(RETS_31, "latam")["dep"] == "10:06"


def test_select_return_cheapest_in_window():
    rets = [{"dep": "8:00", "arr": "9:20", "airline": "latam", "price": 500000},
            {"dep": "11:00", "arr": "12:20", "airline": "latam", "price": 470000}]
    assert m.select_return(rets, "latam")["dep"] == "11:00"


def test_select_return_unpriced_and_none():
    rets = [{"dep": "9:50", "arr": "11:11", "airline": "sky", "price": None}]
    assert m.select_return(rets, "sky")["price"] is None
    assert m.select_return(rets, "latam") is None
    assert m.select_return([{"dep": "20:48", "arr": "22:09", "airline": "sky", "price": 1}], "sky") is None


def test_select_return_exact_time_overrides_window():
    assert m.select_return(RETS_30, "sky", exact="20:48")["price"] == 543871


def test_real_runner_text_from_github_actions():
    """Texto real capturado por el runner de GitHub (US, es-ES): 9 vuelos, Sky sin precio."""
    text = (Path(__file__).parent / "fixtures" / "runner_outbound.txt").read_text(encoding="utf-8")
    rows = m.parse_results(text)
    assert len(rows) == 9
    assert m.find_row(rows, "20:01", "latam")["price"] == 454900
    assert m.find_row(rows, "16:59", "latam")["price"] == 499900
    assert m.find_row(rows, "10:26", "sky")["price"] is None


def test_error_page_detection():
    assert m.is_error_page("No se han devuelto resultados.\nVaya, se ha producido un error.")
    assert not m.is_error_page("9 resultados devueltos.")


def test_parse_sky_real_card_text():
    # texto real de skyairline.com (tarjeta de ida y de vuelta)
    ida = "SCL 10:26 SCL DIRECTO 1H 22M ZCO 11:48 ZCO Operado por Sky Airline S.A. Desde CLP 71.990 Precio total por pasajero"
    vuelta = "TEMUCO 09:50 ZCO DIRECTO 1H 21M SANTIAGO 11:11 SCL Operado por Sky Airline S.A. Desde CLP 45.990 Precio total por pasajero"
    assert m.parse_sky(ida) == [{"dep": "10:26", "airline": "sky", "price": 71990}]
    assert m.parse_sky(vuelta) == [{"dep": "9:50", "airline": "sky", "price": 45990}]
    # sin precio (agotado) -> price None; no se mezcla con la tarjeta siguiente
    mix = ida.replace("Desde CLP 71.990 Precio total por pasajero", "Agotado") + " " + vuelta
    assert [r["price"] for r in m.parse_sky(mix)] == [None, 45990]


def test_sky_url():
    route = {"origin": "SCL", "dest": "ZCO", "depart": "2026-12-25", "passengers": 5, "adults": 2, "children": 3}
    u = m.sky_url(route, "2026-12-30")
    assert "departureDate=2026-12-25" in u and "arrivalDate=2026-12-30" in u
    assert "ADT=2" in u and "CHD=3" in u and "flightType=RT" in u


def test_captcha_detection():
    txt = "Nuestros sistemas han detectado tráfico inusual procedente de tu red. No soy un robot"
    assert m.is_captcha(txt) and not m.is_captcha("9 resultados devueltos. 454.900 CLP")


def test_parse_latam_cards():
    txt = ("Elige un vuelo de ida 16:59 SCL Duración 1 h 23 min 18:22 ZCO Por persona desde CLP 65.954 "
           "Incluye tasas e impuestos Directo 10:41 SCL Duración 1 h 24 min 12:05 ZCO Por persona desde "
           "CLP 73.990 Últimos asientos 09:44 SCL Duración 1 h 24 min 11:08 ZCO Agotado")
    rows = m.parse_latam(txt)
    assert [(r["dep"], r["price"]) for r in rows] == [("16:59", 65954), ("10:41", 73990), ("9:44", None)]
    ret = "Elige un vuelo de vuelta 10:06 ZCO Duración 1 h 22 min 11:28 SCL Por persona desde CLP 25.991"
    assert m.parse_latam(ret) == [{"dep": "10:06", "airline": "latam", "price": 25991}]


def test_latam_url():
    route = {"origin": "SCL", "dest": "ZCO", "depart": "2026-12-25", "passengers": 5, "adults": 2, "children": 3}
    u = m.latam_url(route, "2026-12-31")
    assert "outbound=2026-12-25T12" in u and "inbound=2026-12-31T12" in u and "adt=2&chd=3" in u


def test_latam_block_detection():
    assert m.is_latam_block("Por motivos de seguridad, no pudimos permitir tu acceso al sitio.")
    assert not m.is_latam_block("Elige un vuelo de ida 16:59 SCL")
