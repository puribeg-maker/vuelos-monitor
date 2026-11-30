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


def test_scrape_against_mock(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("GF_BASE", f"http://127.0.0.1:{srv.server_port}/flights")
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))
    Handler.errors_left = 1
    res = m.scrape(cfg, m.expand_options(cfg), debug=False)
    srv.shutdown()

    p = {k: (v["price"], v.get("ret_time")) for k, v in res.items()}
    assert p["sky-1026@12-30"] == (524586, "10:13")      # ventana: ignora la vuelta de las 20:48
    assert p["sky-1026@12-31"] == (365161, "9:50")       # precio no disponible -> página de reserva
    assert p["latam-1659@12-30"] == (755690, "10:06")
    assert p["latam-1659@12-31"] == (499900, "10:06")    # empate de precio -> la más cercana a las 10
    assert p["latam-2001@12-31"] == (499900, "10:06")
    assert p["latam-1750@12-30"] == (755690, "10:06")
    assert all(not v.get("error") for v in res.values()), res
