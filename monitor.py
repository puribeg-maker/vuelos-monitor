#!/usr/bin/env python3
"""Monitor de precios SCL-ZCO en Google Flights.

- Lee el precio (ida y vuelta, todos los pasajeros) de cada opcion de config.json.
- Guarda historial en state/history.csv y el estado en state/state.json.
- Manda mail (y push opcional por ntfy) cuando el precio baja y cuando hay que comprar si o si.

Uso:
    python monitor.py              # corrida normal
    python monitor.py --dry-run    # lee precios y muestra alertas sin enviar nada
    python monitor.py --test-email # solo prueba el envio de mail
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

ROOT = Path(__file__).parent
STATE_DIR = ROOT / "state"
DEBUG_DIR = ROOT / "debug"
TZ = ZoneInfo("America/Santiago")

# --------------------------------------------------------------------------
# Parser del texto de Google Flights
# --------------------------------------------------------------------------
TIME_PAIR = re.compile(r"(\d{1,2}):(\d{2})\s*[–\-]\s*(\d{1,2}):(\d{2})")
PRICE = re.compile(r"(\d{1,3}(?:\.\d{3})+)\s*CLP")
AIRLINES = {
    "sky": re.compile(r"Sky\s*Airline", re.I),
    "latam": re.compile(r"LATAM", re.I),
    "jetsmart": re.compile(r"JetSMART", re.I),
}
MIN_PLAUSIBLE, MAX_PLAUSIBLE = 100_000, 3_000_000  # CLP por los 5 pasajeros


def norm_time(t: str) -> str:
    h, m = t.split(":")
    return f"{int(h)}:{m}"


def to_int(s: str) -> int:
    return int(s.replace(".", ""))


def parse_results(text: str) -> list[dict]:
    """Devuelve [{dep, arr, airline, price}] a partir del texto visible de la pagina."""
    flat = re.sub(r"\s+", " ", text)
    matches = list(TIME_PAIR.finditer(flat))
    rows = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(flat)
        seg = flat[m.end():end]
        airline = next((k for k, rx in AIRLINES.items() if rx.search(seg[:120])), None)
        pm = PRICE.search(seg)
        price = to_int(pm.group(1)) if pm else None
        if price is not None and not (MIN_PLAUSIBLE <= price <= MAX_PLAUSIBLE):
            price = None
        rows.append({
            "dep": norm_time(f"{m.group(1)}:{m.group(2)}"),
            "arr": norm_time(f"{m.group(3)}:{m.group(4)}"),
            "airline": airline,
            "price": price,
        })
    return rows


def find_row(rows: list[dict], dep: str, airline: str) -> dict | None:
    dep = norm_time(dep)
    for r in rows:
        if r["dep"] == dep and r["airline"] == airline:
            return r
    return None


def _minutes(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def select_return(rows: list[dict], airline: str, window=("07:00", "12:30"),
                  exact: str | None = None) -> dict | None:
    """Elige la vuelta: la hora exacta si se pidió; si no, la más barata dentro de la ventana."""
    if exact:
        return find_row(rows, exact, airline)
    lo, hi = _minutes(window[0]), _minutes(window[1])
    cands = [r for r in rows if r["airline"] == airline and lo <= _minutes(r["dep"]) <= hi]
    if not cands:
        return None
    priced = [r for r in cands if r["price"]]
    if priced:
        return min(priced, key=lambda r: (r["price"], abs(_minutes(r["dep"]) - 600)))
    return min(cands, key=lambda r: _minutes(r["dep"]))  # sin precio: la más temprana


def expand_options(cfg: dict) -> list[dict]:
    """Una opción por (vuelo de ida × fecha de vuelta)."""
    route = cfg["route"]
    dates = route.get("return_dates") or [route["return"]]
    opts = []
    for d in dates:
        for f in cfg["flights"]:
            t = f["target_clp"]
            target = t.get(d, 0) if isinstance(t, dict) else t
            opts.append({**f, "id": f"{f['id']}@{d[5:]}", "base_id": f["id"], "ret_date": d,
                         "label": f"{f['label']} · vuelta {int(d[8:10])}-dic",
                         "target_clp": target})
    return opts


def parse_booking_price(text: str) -> int | None:
    """En la pagina de reserva: '365.161 CLP  Precio total mas bajo'."""
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"(\d{1,3}(?:\.\d{3})+)\s*CLP\s*Precio total más bajo", flat)
    if not m:
        return None
    p = to_int(m.group(1))
    return p if MIN_PLAUSIBLE <= p <= MAX_PLAUSIBLE else None


# --------------------------------------------------------------------------
# Scraping con Playwright
# --------------------------------------------------------------------------
def search_url(route: dict, ret_date: str | None = None) -> str:
    q = (f"Flights from {route['origin']} to {route['dest']} on {route['depart']} "
         f"through {ret_date or route['return']} {route['passengers']} passengers")
    base = os.environ.get("GF_BASE", "https://www.google.com/travel/flights")
    return f"{base}?q={quote(q)}&curr=CLP&hl=es&gl=CL"


def _dump(page, name: str) -> None:
    try:
        DEBUG_DIR.mkdir(exist_ok=True)
        (DEBUG_DIR / f"{name}.txt").write_text(page.inner_text("body"), encoding="utf-8")
        page.screenshot(path=str(DEBUG_DIR / f"{name}.png"), full_page=False)
    except Exception as exc:  # noqa: BLE001
        print(f"  (no pude guardar debug {name}: {exc})")


def _dismiss_consent(page) -> None:
    for name in ("Rechazar todo", "Reject all", "Aceptar todo", "Accept all"):
        try:
            page.get_by_role("button", name=name).first.click(timeout=2000)
            return
        except Exception:  # noqa: BLE001
            continue


class PageError(Exception):
    """Google mostró su página de error ('Vaya, se ha producido un error')."""


class GoogleBlocked(PageError):
    """Google pidió un captcha ('tráfico inusual'): no insistir ni intentar saltarlo."""


GOOGLE_BLOCKED = {"v": False}
LATAM_BLOCKED = {"v": False}
GOOGLE_FAILS = {"n": 0}


def is_latam_block(text: str) -> bool:
    return "no pudimos permitir tu acceso" in text or "cannot grant you access" in text


def is_captcha(text: str) -> bool:
    return "tráfico inusual" in text or "unusual traffic" in text or "No soy un robot" in text


def is_error_page(text: str) -> bool:
    return "se ha producido un error" in text or "No se han devuelto resultados" in text


def _wait_for(page, marker: str, timeout_s: float = 45) -> None:
    """Espera a que aparezca `marker` en el texto de la página.

    No usa wait_for_function: Google exige Trusted Types y bloquea el JS como texto.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            text = page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            text = ""
        if marker in text:
            page.wait_for_timeout(3500)  # deja que carguen todos los precios
            return
        if is_captcha(text):
            raise GoogleBlocked("Google pidió captcha (tráfico inusual)")
        if is_error_page(text):
            raise PageError("Google mostró su página de error")
        page.wait_for_timeout(1000)
    raise TimeoutError(f"no apareció '{marker}' en {timeout_s:.0f}s")


def _wait_search(page, timeout_s: float = 40) -> None:
    """Espera a que la lista de ida traiga resultados CON precios (Google a veces entrega
    una lista parcial: 1 vuelo sin precio mientras sigue cargando)."""
    start = time.time()
    deadline = start + timeout_s
    while time.time() < deadline:
        try:
            text = page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            text = ""
        if is_captcha(text):
            raise GoogleBlocked("Google pidió captcha (tráfico inusual)")
        if is_error_page(text):
            raise PageError("Google mostró su página de error")
        if re.search(r"resultados? devueltos?", text) and re.search(r"\d{2,3}\.\d{3}\s*CLP", text):
            page.wait_for_timeout(3500)  # deja que carguen todos los precios
            return
        if time.time() - start > 15 and re.search(r"\b1 resultado devuelto", text):
            raise TimeoutError("Google entregó una lista parcial (1 vuelo sin precio)")
        page.wait_for_timeout(1000)
    raise TimeoutError(f"la lista de vuelos no cargó con precios en {timeout_s:.0f}s")


def _load_search(page, cfg: dict, opt: dict, tries: int = 3) -> None:
    """Abre la búsqueda y reintenta si Google responde con error o con resultados incompletos."""
    for attempt in range(1, tries + 1):
        page.goto(search_url(cfg["route"], opt["ret_date"]), wait_until="domcontentloaded", timeout=60_000)
        _dismiss_consent(page)
        try:
            _wait_search(page)
            return
        except GoogleBlocked:
            GOOGLE_BLOCKED["v"] = True
            raise
        except (PageError, TimeoutError) as exc:
            print(f"    intento {attempt}/{tries}: {exc}")
            if attempt == tries:
                GOOGLE_FAILS["n"] += 1
                if GOOGLE_FAILS["n"] >= 2:  # Google no está respondiendo: no seguir insistiendo
                    GOOGLE_BLOCKED["v"] = True
                raise
            page.wait_for_timeout(6000 * attempt)


def _click_flight(page, dep: str, airline: str) -> None:
    """Click en la fila VISIBLE del vuelo que sale a `dep` con la aerolínea dada.

    Google deja una copia oculta de cada lista en el DOM, por eso se filtra por :visible
    y se elige la fila más chica que realmente empiece con esa hora.
    """
    dep = norm_time(dep)
    air = {"sky": "Sky", "latam": "LATAM", "jetsmart": "JetSMART"}[airline]
    rows = (page.locator("li:visible")
            .filter(has_text=re.compile(rf"(?<!\d){re.escape(dep)}(?!\d)"))
            .filter(has_text=re.compile(air, re.I)))
    best, best_len = None, 10 ** 9
    for i in range(rows.count()):
        row = rows.nth(i)
        try:
            text = row.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            continue
        parsed = parse_results(text)
        if not parsed or parsed[0]["dep"] != dep or parsed[0]["airline"] != airline:
            continue
        if len(text) < best_len:
            best, best_len = row, len(text)
    if best is None:
        raise RuntimeError(f"no encontré la fila visible {air} {dep}")
    best.scroll_into_view_if_needed(timeout=5000)
    box = best.bounding_box() or {"width": 800, "height": 60}
    best.click(position={"x": min(400.0, box["width"] * 0.4), "y": box["height"] / 2}, timeout=8000)


# --------------------------------------------------------------------------
# Sky directo (skyairline.com): Google no le muestra precio de Sky al runner
# --------------------------------------------------------------------------
SKY_CARD = re.compile(r"(\d{1,2}:\d{2})\s+[A-Z]{3}\s+(?:DIRECTO|\d+\s*ESCALAS?)", re.I)
SKY_PRICE = re.compile(r"CLP\s*(\d{1,3}(?:\.\d{3})+)\s*Precio total por pasajero", re.I)


def sky_url(route: dict, ret_date: str) -> str:
    adults = route.get("adults", 2)
    kids = route.get("children", max(route["passengers"] - adults, 0))
    base = os.environ.get("SKY_BASE", "https://initial-sale.skyairline.com/es/chile")
    return (f"{base}?origin={route['origin']}&destination={route['dest']}"
            f"&departureDate={route['depart']}&arrivalDate={ret_date}&flightType=RT"
            f"&ADT={adults}&CHD={kids}")


def parse_sky(text: str) -> list[dict]:
    """Tarjetas de vuelo de skyairline.com -> [{dep, airline, price}] (precio POR PASAJERO, tarifa Basic)."""
    flat = re.sub(r"\s+", " ", text)
    ms = list(SKY_CARD.finditer(flat))
    rows = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(flat)
        pm = SKY_PRICE.search(flat[m.end():end])
        rows.append({"dep": norm_time(m.group(1)), "airline": "sky",
                     "price": to_int(pm.group(1)) if pm else None})
    return rows


def _wait_text(page, pattern: str, timeout_s: float = 40) -> str:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            text = page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            text = ""
        if re.search(pattern, text):
            return text
        page.wait_for_timeout(1000)
    raise TimeoutError(f"no apareció /{pattern}/ en {timeout_s:.0f}s")


def scrape_sky(page, cfg: dict, f: dict, debug: bool) -> dict:
    """Precio total de los pasajeros leyendo skyairline.com (tarifa Basic, ida + vuelta)."""
    route = cfg["route"]
    pax = route["passengers"]
    page.goto(sky_url(route, f["ret_date"]), wait_until="domcontentloaded", timeout=60_000)
    text = _wait_text(page, r"Precio total por pasajero")
    page.wait_for_timeout(2000)
    text = page.inner_text("body")
    if debug:
        _dump(page, f"{f['id']}-sky-1-ida")
    outs = parse_sky(text)
    idx = next((i for i, r in enumerate(outs) if r["dep"] == norm_time(f["out_time"])), None)
    if idx is None:
        return {"found": False, "price": None, "source": "sky.com: ida no aparece"}
    out = outs[idx]
    if not out["price"]:
        return {"found": False, "price": None, "source": "sky.com: ida sin precio"}

    page.get_by_role("button", name="Elegir vuelo").nth(idx).click(timeout=15_000)
    _wait_text(page, r"BASIC", timeout_s=20)
    page.get_by_role("button", name=re.compile(r"Seleccionar")).first.click(timeout=15_000)  # Basic = la 1a
    try:  # ofrece equipaje de cabina: seguir sin el
        page.get_by_text(re.compile("Acepto restricciones")).first.click(timeout=6000)
    except Exception:  # noqa: BLE001
        pass
    text = _wait_text(page, r"vuelo de vuelta", timeout_s=30)
    page.wait_for_timeout(2500)
    text = page.inner_text("body")
    if debug:
        _dump(page, f"{f['id']}-sky-2-vuelta")
    rets = parse_sky(text)
    ret = select_return(rets, "sky", tuple(f.get("ret_window", ("07:00", "12:30"))), f.get("ret_time"))
    if not ret or not ret["price"]:
        return {"found": False, "price": None, "source": "sky.com: vuelta no aparece"}
    return {"found": True, "price": pax * (out["price"] + ret["price"]), "ret_time": ret["dep"],
            "source": "sky.com (Basic)"}


# --------------------------------------------------------------------------
# LATAM directo (latamairlines.com): evita depender de Google (que pide captcha)
# --------------------------------------------------------------------------
LATAM_CARD = re.compile(r"(\d{1,2}:\d{2})\s+(?:SCL|ZCO)\s+Duraci[oó]n", re.I)
LATAM_PRICE = re.compile(r"CLP\s*(\d{1,3}(?:\.\d{3})+)")


def latam_url(route: dict, ret_date: str) -> str:
    adults = route.get("adults", 2)
    kids = route.get("children", max(route["passengers"] - adults, 0))
    base = os.environ.get("LATAM_BASE", "https://www.latamairlines.com/cl/es/ofertas-vuelos")
    return (f"{base}?origin={route['origin']}&destination={route['dest']}"
            f"&outbound={route['depart']}T12%3A00%3A00.000Z&inbound={ret_date}T12%3A00%3A00.000Z"
            f"&adt={adults}&chd={kids}&inf=0&trip=RT&cabin=Economy&redemption=false&sort=RECOMMENDED")


def parse_latam(text: str) -> list[dict]:
    """Tarjetas de vuelo de latamairlines.com -> [{dep, airline, price}] (precio POR PASAJERO, tarifa Basic)."""
    flat = re.sub(r"\s+", " ", text)
    ms = list(LATAM_CARD.finditer(flat))
    rows = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(flat)
        pm = LATAM_PRICE.search(flat[m.end():end])
        price = to_int(pm.group(1)) if pm else None
        rows.append({"dep": norm_time(m.group(1)), "airline": "latam", "price": price})
    return rows


def _click_first(page, name_rx: str, timeout_ms: int = 1200) -> bool:
    try:
        page.get_by_role("button", name=re.compile(name_rx, re.I)).first.click(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001
        return False


def scrape_latam(page, cfg: dict, f: dict, debug: bool) -> dict:
    """Precio total leyendo latamairlines.com (tarifa Basic): pax x (ida + vuelta)."""
    route = cfg["route"]
    pax = route["passengers"]
    page.goto(latam_url(route, f["ret_date"]), wait_until="domcontentloaded", timeout=60_000)
    deadline = time.time() + 45
    while time.time() < deadline:
        body = page.inner_text("body")
        if is_latam_block(body):
            LATAM_BLOCKED["v"] = True
            raise RuntimeError("latamairlines.com bloquea la IP de este runner")
        if re.search(r"Elige un vuelo de ida[\s\S]*CLP\s*\d", body):
            break
        page.wait_for_timeout(1000)
    else:
        raise TimeoutError("latam.com: la lista no cargó en 45s")
    page.wait_for_timeout(2500)
    text = page.inner_text("body")
    if debug:
        _dump(page, f"{f['id']}-latam-1-ida")
    outs = parse_latam(text)
    h, mi = norm_time(f["out_time"]).split(":")
    hhmm = f"{int(h):02d}:{mi}"
    out = next((r for r in outs if r["dep"] == norm_time(f["out_time"])), None)
    if not out:
        return {"found": False, "price": None, "source": "latam.com: ida no aparece"}
    if not out["price"]:
        return {"found": False, "price": None, "source": "latam.com: ida sin precio"}

    page.get_by_role("button", name=re.compile(rf"Hora de salida {hhmm},")).first.click(timeout=15_000)
    # elegir Basic -> Continuar -> 'Mantener Basic' (cada paso puede o no aparecer)
    for _ in range(5):
        if re.search(r"Elige un vuelo de vuelta", page.inner_text("body")):
            break
        if not (_click_first(page, r"Mantener B") or _click_first(page, r"^Continuar y pasar")
                or _click_first(page, r"Elegir la tarifa BASIC")):
            page.wait_for_timeout(1500)
        page.wait_for_timeout(1500)
    text = _wait_text(page, r"Elige un vuelo de vuelta", timeout_s=30)
    page.wait_for_timeout(2500)
    text = page.inner_text("body")
    if debug:
        _dump(page, f"{f['id']}-latam-2-vuelta")
    rets = parse_latam(text)
    ret = select_return(rets, "latam", tuple(f.get("ret_window", ("07:00", "12:30"))), f.get("ret_time"))
    if not ret or not ret["price"]:
        return {"found": False, "price": None, "source": "latam.com: vuelta no aparece"}
    return {"found": True, "price": pax * (out["price"] + ret["price"]), "ret_time": ret["dep"],
            "source": "latam.com (Basic)"}


GOOGLE_LIST: dict = {}  # fecha de vuelta -> filas de la lista de ida (o la excepción), 1 carga por fecha


def _google_list_rows(page, cfg: dict, f: dict, debug: bool) -> list[dict]:
    """Una sola búsqueda de Google por fecha de vuelta: la lista de ida trae el precio
    ida y vuelta (la vuelta más barata) de TODOS los vuelos. Así se hacen 2 consultas por
    corrida en vez de 8+, para no gatillar el bloqueo de Google."""
    d = f["ret_date"]
    if d not in GOOGLE_LIST:
        try:
            _load_search(page, cfg, f)
            if debug:
                _dump(page, f"google-lista-{d[5:]}")
            GOOGLE_LIST[d] = parse_results(page.inner_text("body"))
        except Exception as exc:  # noqa: BLE001
            GOOGLE_LIST[d] = exc
    got = GOOGLE_LIST[d]
    if isinstance(got, Exception):
        raise got
    return got


def _scrape_google_list(page, cfg: dict, f: dict, debug: bool) -> dict:
    rows = _google_list_rows(page, cfg, f, debug)
    out = find_row(rows, f["out_time"], f["out_airline"])
    if not out:
        return {"found": False, "price": None, "source": "ida no aparece"}
    return {"found": True, "price": out["price"], "ret_time": None,
            "source": "lista de ida (Google, vuelta más barata)"}


def scrape_flight(page, cfg: dict, f: dict, debug: bool) -> dict:
    """Devuelve {'found': bool, 'price': int|None, 'ret_time': str|None, 'source': str}."""
    if f.get("out_airline") == "sky" and cfg.get("sky_direct", True):
        try:
            res = scrape_sky(page, cfg, f, debug)
            if res.get("price"):
                return res
            print(f"    sky.com sin precio ({res['source']}); pruebo con Google")
        except Exception as exc:  # noqa: BLE001
            print(f"    sky.com falló ({str(exc)[:100]}); pruebo con Google")
            _dump(page, f"{f['id']}-sky-error")
    if f.get("out_airline") == "latam" and cfg.get("latam_direct", True) and not LATAM_BLOCKED["v"]:
        try:
            res = scrape_latam(page, cfg, f, debug)
            if res.get("price"):
                return res
            print(f"    latam.com sin precio ({res['source']}); pruebo con Google")
        except Exception as exc:  # noqa: BLE001
            print(f"    latam.com falló ({str(exc)[:100]}); pruebo con Google")
            _dump(page, f"{f['id']}-latam-error")
    if GOOGLE_BLOCKED["v"] and f["ret_date"] not in GOOGLE_LIST:
        return {"found": True, "price": None, "source": "google bloqueado", "error": True}
    if cfg.get("google_list_mode", True):
        return _scrape_google_list(page, cfg, f, debug)
    _load_search(page, cfg, f)
    if debug:
        _dump(page, f"{f['id']}-1-ida")

    outs = parse_results(page.inner_text("body"))
    out = find_row(outs, f["out_time"], f["out_airline"])
    if not out:
        return {"found": False, "price": None, "source": "ida no aparece"}

    _click_flight(page, f["out_time"], f["out_airline"])
    _wait_for(page, "Seleccionar vuelta")
    ret = None
    for _ in range(3):  # los precios pueden demorar en aparecer
        rets = parse_results(page.inner_text("body"))
        ret = select_return(rets, f["ret_airline"], tuple(f.get("ret_window", ("07:00", "12:30"))),
                            f.get("ret_time"))
        if ret and ret["price"]:
            break
        page.wait_for_timeout(4000)
    if debug:
        _dump(page, f"{f['id']}-2-vuelta")
    if not ret:
        return {"found": False, "price": None, "source": "vuelta no aparece"}
    if ret["price"]:
        return {"found": True, "price": ret["price"], "ret_time": ret["dep"],
                "source": "lista de vueltas"}

    # Precio no disponible en la lista: abre la pagina de reserva
    _click_flight(page, ret["dep"], f["ret_airline"])
    _wait_for(page, "Resumen del itinerario")
    if debug:
        _dump(page, f"{f['id']}-3-reserva")
    price = parse_booking_price(page.inner_text("body"))
    return {"found": True, "price": price, "ret_time": ret["dep"], "source": "pagina de reserva"}


def scrape(cfg: dict, opts: list[dict], debug: bool) -> dict[str, dict]:
    from playwright.sync_api import sync_playwright  # import perezoso: los tests no lo necesitan

    results: dict[str, dict] = {}
    GOOGLE_LIST.clear()
    with sync_playwright() as pw:
        exe = os.environ.get("CHROME_PATH")
        browser = pw.chromium.launch(
            headless=True, **({"executable_path": exe, "args": ["--no-sandbox"]} if exe else {}))
        ctx = browser.new_context(
            locale="es-CL", timezone_id="America/Santiago",
            viewport={"width": 1366, "height": 900},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"))
        for f in opts:
            page = ctx.new_page()
            try:
                res = scrape_flight(page, cfg, f, debug)
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, GoogleBlocked):
                    GOOGLE_BLOCKED["v"] = True
                print(f"  ! {f['id']}: error {exc}")
                _dump(page, f"{f['id']}-error")
                res = {"found": True, "price": None, "source": f"error: {str(exc)[:120]}",
                       "error": True}
            finally:
                page.close()
            print(f"  {f['id']}: {res}")
            results[f["id"]] = res
            time.sleep(4)  # no apurar a Google
        browser.close()
    return results


# --------------------------------------------------------------------------
# Reglas de alerta
# --------------------------------------------------------------------------
def clp(n: int | None) -> str:
    if n is None:
        return "—"
    return ("-" if n < 0 else "") + "$" + f"{abs(n):,}".replace(",", ".")


def evaluate(f: dict, res: dict, st: dict, al: dict, today: date) -> list[dict]:
    """Devuelve eventos y actualiza `st` (estado de esa opcion)."""
    events: list[dict] = []
    price = res.get("price")
    prev, mn = st.get("last"), st.get("min")
    label = f["label"]

    if price is None:
        if not res.get("error") and not res.get("found", True):
            st["missing"] = st.get("missing", 0) + 1
            if st["missing"] == 2:
                events.append({"kind": "buy", "id": f["id"], "reason": "gone",
                               "msg": f"{label}: dejó de aparecer en Google Flights "
                                      f"(¿agotado?). Compra otra opción ahora."})
        return events
    st["missing"] = 0

    # Bajadas
    if prev is not None and price <= prev - al["drop_min_clp"]:
        extra = " (nuevo mínimo)" if mn is not None and price < mn else ""
        events.append({"kind": "drop", "id": f["id"], "reason": "drop",
                       "msg": f"{label}: bajó de {clp(prev)} a {clp(price)} "
                              f"({clp(price - prev)}){extra}"})

    # Compra si o si
    if price <= f["target_clp"]:
        events.append({"kind": "buy", "id": f["id"], "reason": "target",
                       "msg": f"{label}: {clp(price)} llegó a tu precio objetivo "
                              f"({clp(f['target_clp'])})."})
    if mn is not None and prev is not None and price > prev \
            and price >= mn * (1 + al["rebound_pct"] / 100):
        events.append({"kind": "buy", "id": f["id"], "reason": "rebound",
                       "msg": f"{label}: está subiendo ({clp(mn)} → {clp(price)}, "
                              f"+{(price / mn - 1) * 100:.0f}% sobre el mínimo). "
                              f"Compra antes de que siga subiendo."})
    deadline = date.fromisoformat(al["buy_by_date"])
    if today >= deadline:
        events.append({"kind": "buy", "id": f["id"], "reason": "deadline",
                       "msg": f"{label}: pasó la fecha límite ({al['buy_by_date']}). "
                              f"Precio actual {clp(price)}."})

    st["last"] = price
    if mn is None or price < mn:
        st["min"], st["min_at"] = price, datetime.now(TZ).isoformat(timespec="minutes")
    return events


def is_throttled(notified: dict, key: str, now: datetime, hours: float) -> bool:
    t = notified.get(key)
    return bool(t) and now - datetime.fromisoformat(t) < timedelta(hours=hours)


# --------------------------------------------------------------------------
# Notificaciones
# --------------------------------------------------------------------------
def build_email(opts: list[dict], route: dict, state: dict, results: dict,
                events: list[dict], now: datetime):
    buys = [e for e in events if e["kind"] == "buy"]
    drops = [e for e in events if e["kind"] == "drop"]
    labels = {o["id"]: o["label"] for o in opts}
    if buys:
        b = buys[0]
        subject = f"🚨 COMPRAR YA — {labels[b['id']]} ({clp(results[b['id']]['price'])})"
    else:
        d = drops[0]
        subject = f"✈️ Bajó el precio — {labels[d['id']]}: {clp(results[d['id']]['price'])}"
    lines = []
    if buys:
        lines += ["🚨 COMPRAR AHORA", *[f"  • {e['msg']}" for e in buys], ""]
    if drops:
        lines += ["📉 Bajadas de precio", *[f"  • {e['msg']}" for e in drops], ""]
    lines.append(f"Estado de las {len(opts)} opciones ({route['passengers']} pasajeros, ida y vuelta):")
    for o in opts:
        st = state["flights"].get(o["id"], {})
        r = results.get(o["id"], {})
        ret = f" vuelta {r['ret_time']}" if r.get("ret_time") else ""
        lines.append(f"  {o['label']:<34} ahora {clp(r.get('price')):>10} | mín {clp(st.get('min')):>10} "
                     f"| objetivo {clp(o['target_clp']):>10} |{ret}")
    dates = route.get("return_dates") or [route["return"]]
    lines.append("")
    for d in dates:
        lines.append(f"Buscar/comprar (vuelta {int(d[8:10])}-dic): {search_url(route, d)}")
    lines += ["Los precios son referenciales: confirma el total en el sitio de la aerolínea o agencia.",
              f"Revisado: {now.strftime('%d-%m-%Y %H:%M')} (Santiago)"]
    return subject, "\n".join(lines)


def send_email(subject: str, body: str) -> bool:
    user, pwd = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    to = os.environ.get("MAIL_TO") or user
    if not (user and pwd and to):
        print("  (sin SMTP_USER/SMTP_PASS/MAIL_TO: no envío mail)")
        return False
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = user, to, subject
    msg.set_content(body)
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as s:
        s.login(user, pwd)
        s.send_message(msg)
    print(f"  mail enviado a {to}: {subject}")
    return True


def send_push(title_ascii: str, body: str, urgent: bool) -> None:
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
        headers={"Title": title_ascii, "Priority": "urgent" if urgent else "default",
                 "Tags": "rotating_light" if urgent else "airplane"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
        print("  push enviado")
    except Exception as exc:  # noqa: BLE001
        print(f"  (push falló: {exc})")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def append_history(now: datetime, results: dict) -> None:
    path = STATE_DIR / "history.csv"
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["timestamp", "id", "price_clp", "source"])
        for fid, r in results.items():
            w.writerow([now.isoformat(timespec="minutes"), fid, r.get("price") or "", r.get("source", "")])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-email", action="store_true")
    ap.add_argument("--debug", action="store_true", help="guarda texto y capturas en debug/")
    args = ap.parse_args()

    cfg = load_json(ROOT / "config.json", None)
    if args.test_email:
        ok = send_email("✈️ Prueba del monitor de vuelos", "Si lees esto, el envío de mail funciona.")
        send_push("Prueba monitor vuelos", "Si lees esto, el push funciona.", False)
        return 0 if ok else 1
    if cfg.get("paused"):
        print("Monitor en pausa (config.json: paused=true). Fin.")
        return 0

    STATE_DIR.mkdir(exist_ok=True)
    state = load_json(STATE_DIR / "state.json", {"flights": {}, "fails": 0, "notified": {}})
    now = datetime.now(TZ)
    al = cfg["alerts"]

    opts = expand_options(cfg)
    print(f"[{now:%Y-%m-%d %H:%M}] revisando {len(opts)} opciones…")
    results = scrape(cfg, opts, debug=args.debug or bool(os.environ.get("MONITOR_DEBUG")))

    got_any = any(r.get("price") for r in results.values())
    if not got_any:
        state["fails"] = state.get("fails", 0) + 1
        print(f"  sin precios (falla consecutiva #{state['fails']})")
        if state["fails"] >= al["fail_alert_after"] and not args.dry_run and not is_throttled(
                state["notified"], "scrape_fail", now, 24):
            run_url = os.environ.get("RUN_URL", "")
            send_email("⚠️ Monitor de vuelos: no logra leer precios",
                       f"{state['fails']} revisiones seguidas sin precios. Puede que Google haya "
                       f"cambiado la página o bloqueado al robot.\nRevisa el log y los artefactos de debug: {run_url}")
            state["notified"]["scrape_fail"] = now.isoformat()
        (STATE_DIR / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False))
        return 0  # no marca el job como fallido para no llenar de correos de GitHub
    state["fails"] = 0

    events: list[dict] = []
    for f in opts:
        st = state["flights"].setdefault(f["id"], {})
        events += evaluate(f, results[f["id"]], st, al, now.date())

    # Anti-spam de alertas de compra
    send_events = []
    for e in events:
        if e["kind"] == "buy":
            key = f"{e['id']}:{e['reason']}"
            if is_throttled(state["notified"], key, now, al["renotify_hours"]):
                continue
            state["notified"][key] = now.isoformat()
        send_events.append(e)

    if send_events:
        subject, body = build_email(opts, cfg["route"], state, results, send_events, now)
        print("\n" + subject + "\n" + body + "\n")
        if not args.dry_run:
            send_email(subject, body)
            send_push(re.sub(r"[^\x20-\x7E]", "", subject).strip(), body,
                      urgent=any(e["kind"] == "buy" for e in send_events))
    else:
        print("  sin cambios relevantes.")

    if not args.dry_run:
        append_history(now, results)
        (STATE_DIR / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
