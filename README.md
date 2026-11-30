# Monitor de vuelos SCL → Temuco (ida 25 dic, vuelta 30 o 31 dic, 5 pasajeros)

Revisa en Google Flights cada 45 minutos el precio ida y vuelta de 4 vuelos de ida
(Sky 10:26 y LATAM 16:59, 20:01 y 17:50) combinados con **dos fechas de vuelta: 30 y 31 de diciembre**
(8 opciones en total) y te avisa por mail.

**Qué vuelo de vuelta elige:** para cada fecha toma el más barato de la misma aerolínea que salga entre las
07:00 y las 12:30 (ventana `ret_window` en `config.json`); a igual precio, el más cercano a las 10:00.
Los horarios cambian según el día (ej. Sky vuelve a las 10:13 el 30 y a las 9:50 el 31), por eso no se fija una hora.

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
- `config.json`: vuelos a vigilar, fechas de vuelta (`return_dates`), `ret_window` y precios objetivo (`target_clp`, uno por fecha de vuelta) y reglas
- `state/history.csv`: historial de precios de cada lectura (sirve para ver la curva)
- `state/state.json`: último precio, mínimo y últimos avisos
- `tests/`: `pip install pytest && pytest` (26 tests, con textos reales de Google Flights). `tests/test_browser_mock.py` prueba el scraper con Chrome contra una página simulada: `CHROME_PATH=/usr/bin/google-chrome pytest tests/test_browser_mock.py`

## Limitaciones a tener en cuenta

- **Lee la página pública de Google Flights con un navegador automático.** No es una API oficial: si Google cambia el diseño o bloquea las IP de GitHub, el monitor te avisa que no puede leer precios (⚠️), pero deja de servir hasta arreglarlo.
- **El precio de Sky** se lee directo en skyairline.com (tarifa Basic: 5 x (ida + vuelta), sin equipaje de cabina), porque Google no se lo muestra al runner. Si Sky falla, cae a Google. La URL usa `initial-sale.skyairline.com` (la de su venta Black); si deja de funcionar, cambia `SKY_BASE`. Sky cobra distinto por tarifa: Light/Standard/Max Flex suben el precio.
- **Cron de GitHub**: las corridas programadas pueden atrasarse unos minutos en horas de alta carga. Los 45 minutos son exactos en el calendario, no en el reloj de pared.
- **Minutos de Actions**: ~32 corridas/día × ~5 min (8 opciones). En un repo privado el plan gratuito da 2.000 min/mes por cuenta (compartidos con tus otros jobs). En uno público es gratis e ilimitado; aquí no hay nada sensible (los secretos van en *Secrets*).

## Fuentes de precio
1. **skyairline.com** (Sky) y **latamairlines.com** (LATAM): tarifa Basic, total = 5 x (ida + vuelta), sin equipaje de cabina. Son las fuentes principales.
2. **Google Flights** solo como respaldo. Si Google pide captcha ("tráfico inusual"), el monitor deja de usarlo en esa corrida y no intenta saltarlo.
3. Si cambian las URLs: `SKY_BASE` y `LATAM_BASE` (variables de entorno) o `"sky_direct": false` / `"latam_direct": false` en config.json.

## Modo lista de Google (nube)

Por defecto (`google_list_mode: true`) se hace **una** búsqueda de Google por fecha de vuelta y se leen los precios ida+vuelta de todos los vuelos de la lista. Son 2 consultas por corrida en vez de 8+, para no gatillar el bloqueo de Google.
`latam_direct` viene en `false` porque latamairlines.com bloquea las IPs de GitHub; actívalo solo si corres el script desde un computador propio.
