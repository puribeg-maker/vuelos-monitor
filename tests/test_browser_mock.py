"""Prueba de punta a punta contra una página simulada que imita las trampas de Google Flights:
CSP Trusted Types, lista duplicada oculta, página de error y precio de Sky no disponible.

Se ejecuta solo si hay un Chrome disponible:  CHROME_PATH=/usr/bin/google-chrome pytest tests/test_browser_mock.py
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("playwright")
if not os.environ.get("CHROME_PATH"):
    pytest.skip("define CHROME_PATH para correr la prueba con navegador", allow_module_level=True)

import monitor as m  # noqa: E402

LATAM = "LATAMOperado por Latam Airlines Group"


def row(dep, arr, airline, price, href):
    price_html = f"{price}\u00a0CLP<br>ida y vuelta" if price else "Precio no disponible"
    name = "Sky Airline" if airline == "sky" else LATAM
    return (f'<li class="pIav2d" style="cursor:pointer;list-style:none;padding:12px;border-bottom:1px solid #ccc" '
            f'onclick="location.href=\'{href}\'"><div>{dep}<br>–<br>{arr}</div><div>{name}</div>'
            f'<div>1 h 23 min</div><div>SCL–ZCO</div><div>Directo</div><div>356 kg CO2e</div>'
            f'<div>{price_html}</div></li>')


def page(body):
    return f"<html><body>{body}</body></html>"


OUT = {  # (fecha vuelta) -> filas de ida: (dep, arr, aerolinea, precio)
    "2026-12-30": [("20:01", "21:24", "latam", "762.620"), ("16:59", "18:22", "latam", "755.690"),
                   ("10:26", "11:48", "sky", "524.586"), ("17:50", "19:13", "latam", "939.900")],
    "2026-12-31": [("20:01", "21:24", "latam", "454.900"), ("16:59", "18:22", "latam", "499.900"),
                   ("10:26", "11:48", "sky", None), ("17:50", "19:13", "latam", "629.900")],
}
RET = {
    ("2026-12-30", "sky"): [("10:13", "11:34", "sky", "524.586"), ("20:48", "22:09", "sky", "543.871")],
    ("2026-12-31", "sky"): [("9:50", "11:11", "sky", None)],
    ("2026-12-30", "latam"): [("10:06", "11:28", "latam", "755.690"), ("18:42", "20:04", "latam", "900.000")],
    ("2026-12-31", "latam"): [("8:08", "9:31", "latam", "499.900"), ("10:06", "11:28", "latam", "499.900"),
                              ("20:06", "21:28", "latam", "499.900")],
}


SKY_RET = {"2026-12-30": [("10:13", "11:34", "40.990"), ("20:48", "22:09", "45.990")],
           "2026-12-31": [("09:50", "11:11", "45.990")]}


def sky_page(date):
    rets = "".join(
        f"<article>TEMUCO {d} ZCO DIRECTO 1H 21M SANTIAGO {a} SCL Operado por Sky Airline S.A. "
        f"Desde CLP {p} Precio total por pasajero</article>" for d, a, p in SKY_RET[date])
    return f"""<html><body>
<div id="ida"><h1>Selecciona tu vuelo de ida</h1>
<article>SANTIAGO 10:26 SCL DIRECTO 1H 22M TEMUCO 11:48 ZCO Operado por Sky Airline S.A.
Desde CLP 71.990 Precio total por pasajero <button onclick="fares()">Elegir vuelo</button></article></div>
<div id="fares" style="display:none">BASIC LIGHT STANDARD MAX FLEX
<button>Seleccionar +</button><button>Seleccionar +</button><button>Seleccionar +</button><button>Seleccionar +</button></div>
<div id="modal" style="display:none"><a href="#" id="acc">Acepto restricciones y continuo sin equipaje</a></div>
<div id="vuelta" style="display:none"><h1>Selecciona tu vuelo de vuelta</h1>{rets}</div>
<script>
function fares() {{ document.getElementById('fares').style.display = 'block'; }}
document.querySelectorAll('#fares button').forEach(function (b) {{
  b.onclick = function () {{ document.getElementById('modal').style.display = 'block'; }}; }});
document.getElementById('acc').onclick = function () {{
  document.getElementById('ida').style.display = 'none';
  document.getElementById('fares').style.display = 'none';
  document.getElementById('modal').style.display = 'none';
  document.getElementById('vuelta').style.display = 'block'; }};
</script></body></html>"""


LATAM_OUT = [("16:59", "18:22", "65.954"), ("20:01", "21:24", "66.127"), ("17:50", "19:13", "99.990")]
LATAM_RET = {"2026-12-30": [("10:06", "11:28", "30.000"), ("08:08", "09:31", "31.000"), ("18:42", "20:04", "40.000")],
             "2026-12-31": [("08:08", "09:31", "26.562"), ("10:06", "11:28", "25.991"), ("20:06", "21:28", "26.705")]}


def _lcard(dep, arr, price, dest="ZCO", orig="SCL", attrs=""):
    return (f'<button {attrs} style="display:block;width:100%;text-align:left"><div>{dep}</div><div>{orig}</div>'
            f'<div>Duración</div><div>1 h 23 min</div><div>{arr}</div><div>{dest}</div>'
            f'<div>Por persona desde</div><div>CLP {price}</div><div>Incluye tasas e impuestos</div></button>')


def latam_page(date):
    outs = "".join(_lcard(d, a, p, attrs=f'aria-label="Vuelo recomendado. Hora de salida {d}, desde Santiago" onclick="fares()"')
                   for d, a, p in LATAM_OUT)
    rets = "".join(_lcard(d, a, p, "SCL", "ZCO") for d, a, p in LATAM_RET[date])
    return f"""<html><body>
<div id="ida"><h1>Elige un vuelo de ida</h1>{outs}</div>
<div id="fares" hidden>4 Tarifas disponibles
<button aria-label="Elegir la tarifa BASIC" id="basic">Elegir</button>
<button aria-label="Continuar y pasar al siguiente vuelo" id="cont">Continuar</button></div>
<div id="modal" hidden><button aria-label="Elegir la tarifa BASIC y pasa al siguiente vuelo Mantener Basic" id="keep">Mantener Basic</button></div>
<div id="vuelta" hidden><h1>Elige un vuelo de vuelta</h1>{rets}</div>
<script>
function fares() {{ document.getElementById('fares').hidden = false; }}
document.getElementById('cont').onclick = function () {{ document.getElementById('modal').hidden = false; }};
document.getElementById('keep').onclick = function () {{
  ['ida','fares','modal'].forEach(function (i) {{ document.getElementById(i).hidden = true; }});
  document.getElementById('vuelta').hidden = false; }};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    hits = 0
    errors_left = 1  # la primera carga devuelve la página de error de Google

    def log_message(self, *a):  # silencio
        pass

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == "/flights":
            Handler.hits += 1
            q = qs["q"][0]
            date = "2026-12-30" if "through 2026-12-30" in q else "2026-12-31"
            if Handler.errors_left > 0:
                Handler.errors_left -= 1
                body = page("<h1>Resultados de búsqueda</h1><p>No se han devuelto resultados.</p>"
                            "<p>Vaya, se ha producido un error.</p>")
            else:
                rows = "".join(row(*r, f"/ret?d={date}&a={r[2]}") for r in OUT[date])
                body = page(f"<h1>Resultados de búsqueda</h1><p>9 resultados devueltos.</p><ul>{rows}</ul>"
                            f'<div style="display:none"><ul>{rows}</ul></div>')  # copia oculta
        elif u.path == "/latam":
            body = latam_page("2026-12-30" if "2026-12-30T" in qs["inbound"][0] else "2026-12-31")
        elif u.path == "/sky":
            body = sky_page(qs["arrivalDate"][0])
        elif u.path == "/ret":
            d, a = qs["d"][0], qs["a"][0]
            rows = "".join(row(*r, f"/book?d={d}&a={a}") for r in RET[(d, a)])
            body = page(f"<h1>Seleccionar vuelta a Santiago</h1><ul>{rows}</ul>"
                        f'<div style="display:none"><ul>{rows}</ul></div>')
        elif u.path == "/book":
            body = page("<h1>Resumen del itinerario</h1><p>365.161 CLP</p><p>Precio total más bajo</p>")
        else:
            self.send_response(404); self.end_headers(); return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        # Igual que Google: bloquea JS evaluado como texto (rompe page.wait_for_function)
        self.send_header("Content-Security-Policy", "require-trusted-types-for 'script'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _run(monkeypatch, only=None, sky_up=True, latam_up=True, cfg_over=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_port
    monkeypatch.setenv("GF_BASE", f"http://127.0.0.1:{port}/flights")
    monkeypatch.setenv("SKY_BASE", f"http://127.0.0.1:{port}/{'sky' if sky_up else 'caido'}")
    monkeypatch.setenv("LATAM_BASE", f"http://127.0.0.1:{port}/{'latam' if latam_up else 'caido'}")
    m.GOOGLE_BLOCKED["v"] = False
    m.LATAM_BLOCKED["v"] = False
    m.GOOGLE_FAILS["n"] = 0
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))
    Handler.errors_left = 1
    Handler.hits = 0
    m.GOOGLE_LIST.clear()
    cfg.update(cfg_over or {})
    opts = m.expand_options(cfg)
    if only:
        opts = [o for o in opts if o["id"].startswith(only)]
    res = m.scrape(cfg, opts, debug=False)
    srv.shutdown()
    return res


def test_sky_direct(monkeypatch):
    """Sky se lee en skyairline.com: 5 x (ida + vuelta Basic)."""
    res = _run(monkeypatch, only="sky")
    assert res["sky-1026@12-30"]["price"] == 5 * (71990 + 40990)   # 564.900; ignora la vuelta de las 20:48
    assert res["sky-1026@12-30"]["ret_time"] == "10:13"
    assert res["sky-1026@12-31"]["price"] == 5 * (71990 + 45990)   # 589.900
    assert res["sky-1026@12-31"]["ret_time"] == "9:50"
    assert all(v["source"].startswith("sky.com") for v in res.values()), res


def test_latam_direct(monkeypatch):
    """LATAM se lee en latamairlines.com: 5 x (ida Basic + vuelta más barata en la ventana)."""
    res = _run(monkeypatch, only="latam", cfg_over={"latam_direct": True})
    assert res["latam-1659@12-31"]["price"] == 5 * (65954 + 25991)      # 459.725, vuelta 10:06
    assert res["latam-1659@12-31"]["ret_time"] == "10:06"
    assert res["latam-2001@12-31"]["price"] == 5 * (66127 + 25991)
    assert res["latam-1750@12-31"]["price"] == 5 * (99990 + 25991)
    assert res["latam-1659@12-30"]["price"] == 5 * (65954 + 30000)      # ignora la de las 18:42
    assert all(v["source"].startswith("latam.com") for v in res.values()), res


def test_google_list_mode(monkeypatch):
    """Sin sitios directos, Google se consulta UNA vez por fecha de vuelta (no una por opción)."""
    res = _run(monkeypatch, sky_up=False, latam_up=False, cfg_over={"latam_direct": True})
    assert Handler.hits <= 3, Handler.hits           # 2 fechas (+1 reintento por la página de error inicial)
    p = {k: v["price"] for k, v in res.items()}
    assert p["latam-1659@12-31"] == 499900 and p["latam-2001@12-31"] == 454900
    assert p["latam-1659@12-30"] == 755690 and p["latam-1750@12-30"] == 939900
    assert p["sky-1026@12-30"] == 524586 and p["sky-1026@12-31"] is None   # Sky sin precio en Google
    assert all(not v.get("error") for v in res.values()), res


def test_scrape_against_mock(monkeypatch):
    """Con skyairline.com caído, Sky y LATAM se leen por Google (respaldo)."""
    res = _run(monkeypatch, sky_up=False, latam_up=False, cfg_over={"google_list_mode": False})
    p = {k: (v["price"], v.get("ret_time")) for k, v in res.items()}
    assert p["sky-1026@12-30"] == (524586, "10:13")      # ventana: ignora la vuelta de las 20:48
    assert p["sky-1026@12-31"] == (365161, "9:50")       # precio no disponible -> página de reserva
    assert p["latam-1659@12-30"] == (755690, "10:06")
    assert p["latam-1659@12-31"] == (499900, "10:06")    # empate de precio -> la más cercana a las 10
    assert p["latam-2001@12-31"] == (499900, "10:06")
    assert p["latam-1750@12-30"] == (755690, "10:06")
    assert all(not v.get("error") for v in res.values()), res
