# Monitor de vuelos SCL → Temuco (25–31 dic, 5 pasajeros)

Revisa en Google Flights cada 45 minutos el precio ida y vuelta de 4 opciones
(Sky 10:26/9:50, LATAM 16:59, 20:01 y 17:50 con vuelta 10:06) y te avisa por mail.

## Qué te avisa

| Alerta | Cuándo |
|---|---|
| ✈️ **Bajó el precio** | Una opción baja al menos `drop_min_clp` ($5.000) respecto de la lectura anterior |
| 🚨 **COMPRAR YA** (objetivo) | Una opción llega a su `target_clp` |
| 🚨 **COMPRAR YA** (tendencia) | Una opción sube `rebound_pct` (8%) sobre su mínimo y sigue subiendo |
| 🚨 **COMPRAR YA** (fecha límite) | Llega `buy_by_date` (10-dic): te avisa el precio de las 4 |
| 🚨 **COMPRAR YA** (agotado) | Una opción deja de aparecer 2 lecturas seguidas |
| ⚠️ Monitor roto | 4 lecturas seguidas sin ningún precio (Google cambió la página o bloqueó) |

Las alertas de compra se repiten como máximo cada 6 h por motivo. Todo se ajusta en `config.json`.

## Puesta en marcha (10 min)

1. Crea un repo **público** (ver nota de minutos abajo) y sube todo este contenido.
2. En el repo: *Settings → Secrets and variables → Actions → New repository secret*:
   - `SMTP_USER`: tu Gmail, ej. `tu@gmail.com`
   - `SMTP_PASS`: una **contraseña de aplicación** de Google (cuenta Google → Seguridad → Verificación en 2 pasos → Contraseñas de aplicaciones). No uses tu contraseña normal.
   - `MAIL_TO`: a qué correo quieres las alertas (si no lo pones, usa `SMTP_USER`)
   - `NTFY_TOPIC` *(opcional)*: un nombre largo e impredecible; instala la app **ntfy** en el celular y suscríbete a ese topic para recibir push.
3. *Settings → Actions → General → Workflow permissions → Read and write permissions*.
4. *Actions → Monitor vuelos SCL-ZCO → Run workflow*:
   1. `test-email`: confirma que llega el mail de prueba.
   2. `debug`: primera lectura real. Mira el log y baja el artefacto **debug** (capturas + texto de cada página). Si ves los 4 precios, quedó listo.
5. Desde ahí corre solo, cada 45 minutos.

## Cuando compres

Pon `"paused": true` en `config.json` (o deshabilita el workflow) para que deje de avisar.

## Archivos

- `monitor.py`: lectura de precios, reglas y avisos
- `config.json`: opciones a vigilar, precios objetivo y reglas
- `state/history.csv`: historial de precios de cada lectura (sirve para ver la curva)
- `state/state.json`: último precio, mínimo y últimos avisos
- `tests/`: `pip install pytest && pytest` (17 tests, con textos reales de Google Flights)

## Limitaciones a tener en cuenta

- **Lee la página pública de Google Flights con un navegador automático.** No es una API oficial: si Google cambia el diseño o bloquea las IP de GitHub, el monitor te avisa que no puede leer precios (⚠️), pero deja de servir hasta arreglarlo.
- **El precio de Sky** a veces aparece como "no disponible" en la lista; en ese caso el script abre la página de reserva y toma el precio total más bajo. Puede ser el de una agencia (kiss&fly, Booking), no necesariamente el del sitio de Sky. Confirma el precio final antes de pagar.
- **Cron de GitHub**: las corridas programadas pueden atrasarse unos minutos en horas de alta carga. Los 45 minutos son exactos en el calendario, no en el reloj de pared.
- **Minutos de Actions**: ~32 corridas/día × ~2–3 min. En un repo privado el plan gratuito da 2.000 min/mes por cuenta (compartidos con tus otros jobs). En uno público es gratis e ilimitado; aquí no hay nada sensible (los secretos van en *Secrets*).
