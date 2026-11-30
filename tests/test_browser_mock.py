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


class Handler(BaseHTTPRequestHandler):
    errors_left = 1  # la primera carga devuelve la página de error de Google

    def log_message(self, *a):  # silencio
        pass

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == "/flights":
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


def _run(monkeypatch, only_sky=False, sky_up=True):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_port
    monkeypatch.setenv("GF_BASE", f"http://127.0.0.1:{port}/flights")
    monkeypatch.setenv("SKY_BASE", f"http://127.0.0.1:{port}/{'sky' if sky_up else 'caido'}")
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))
    Handler.errors_left = 1
    opts = m.expand_options(cfg)
    if only_sky:
        opts = [o for o in opts if o["id"].startswith("sky")]
    res = m.scrape(cfg, opts, debug=False)
    srv.shutdown()
    return res


def test_sky_direct(monkeypatch):
    """Sky se lee en skyairline.com: 5 x (ida + vuelta Basic)."""
    res = _run(monkeypatch, only_sky=True)
    assert res["sky-1026@12-30"]["price"] == 5 * (71990 + 40990)   # 564.900; ignora la vuelta de las 20:48
    assert res["sky-1026@12-30"]["ret_time"] == "10:13"
    assert res["sky-1026@12-31"]["price"] == 5 * (71990 + 45990)   # 589.900
    assert res["sky-1026@12-31"]["ret_time"] == "9:50"
    assert all(v["source"].startswith("sky.com") for v in res.values()), res


def test_scrape_against_mock(monkeypatch):
    """Con skyairline.com caído, Sky y LATAM se leen por Google (respaldo)."""
    res = _run(monkeypatch, sky_up=False)
    p = {k: (v["price"], v.get("ret_time")) for k, v in res.items()}
    assert p["sky-1026@12-30"] == (524586, "10:13")      # ventana: ignora la vuelta de las 20:48
    assert p["sky-1026@12-31"] == (365161, "9:50")       # precio no disponible -> página de reserva
    assert p["latam-1659@12-30"] == (755690, "10:06")
    assert p["latam-1659@12-31"] == (499900, "10:06")    # empate de precio -> la más cercana a las 10
    assert p["latam-2001@12-31"] == (499900, "10:06")
    assert p["latam-1750@12-30"] == (755690, "10:06")
    assert all(not v.get("error") for v in res.values()), res
