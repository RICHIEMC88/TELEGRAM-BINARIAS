# Bot de Opciones Binarias — Telegram → Quotex DEMO

Bot **independiente** del flujo de Deriv: escucha canales nuevos de Telegram dedicados a opciones binarias, parsea señales (`activo`, `direccion`, `expiracion`, `stake` opcional), aplica protecciones y abre operaciones **solo en Quotex DEMO**.

> **Importante:** en esta versión `BIN_MODE` está bloqueado a `demo`. Si se configura cualquier otro valor, el bot se niega a arrancar. `pyquotex` es una librería comunitaria no oficial sobre WebSocket; úsala siempre en demo primero y nunca subas credenciales ni sesiones al repositorio.

## Archivos

| Archivo | Función |
| --- | --- |
| `bot_binarias_quotex.py` | Bot principal (parser + adaptador `QuotexDemo` + listener Telethon + log JSONL) |
| `requirements_binarias.txt` | Dependencias (`telethon`, `websockets`, `pyquotex` desde GitHub) |
| `.env.binarias.example` | Plantilla de variables de entorno (sin secretos) |
| `listar_canales.py` | Helper para obtener los IDs `-100...` y `@usuario` de tus canales |
| `resumen_binarias.py` | Calcula métricas por fuente desde `datos/binarias_quotex.jsonl` |
| `test_parser.py` | Pruebas unitarias del parser y filtros sin red |

## Requisitos

- Python **3.12+** (requerido por `pyquotex`)
- `git` instalado (para instalar `pyquotex` desde GitHub)
- Cuenta Quotex **DEMO**
- **Sesión Telegram separada** (`TG_BIN_SESSION`) — **NO** reutilices la sesión de tu bot de Deriv si corren a la vez, o Telegram puede invalidarla (`AuthKeyDuplicatedError`).

## Instalación

```bash
pip install -r requirements_binarias.txt
```

Verifica importaciones:

```bash
python -c "from pyquotex.stable_api import Quotex; print('OK Quotex')"
python -c "from telethon import TelegramClient; print('OK Telethon')"
```

## Prueba rápida del parser (sin red)

```bash
python bot_binarias_quotex.py --test-parse "EURUSD CALL 5 minutes"
python bot_binarias_quotex.py --test-parse "Pair: GBPUSD_otc | Direction: PUT | Expiry: 1 minute"
python bot_binarias_quotex.py --test-parse "XAUUSD UP, 30 seconds"
python -m unittest test_parser.py -v
```

## Configuración

1. Copia `.env.binarias.example` a `.env.binarias` (está ignorado en `.gitignore`).
2. Completa `TG_API_ID`, `TG_API_HASH`, `TG_BIN_SESSION` (sesión separada) y `BIN_LISTEN_CHATS`.
   - Si no sabes el ID `-100...` de un canal privado, corre `python listar_canales.py`.
3. Opcional: asigna etiquetas legibles en `BIN_CHAT_LABELS=-100111=BIN1,-100222=BIN2`.
4. Para operar en demo (Fase 2), completa `QUOTEX_EMAIL` y `QUOTEX_PASSWORD` (cuenta DEMO). Si el dominio `qxbroker.com` falla en tu red, prueba `quotex.com`, `qxbroker.io` o `quotex.io` en `QUOTEX_HOST`.

## Fuentes configuradas (6)

> Independientes de Damaris / Deriv. No mezclar sesiones (`TG_BIN_SESSION` propia).

| Etiqueta | Canal / Bot | ID | Tipo de entrada |
| --- | --- | --- | --- |
| `BIN1_BOS` | BINARY OPTIONS SIGNAL | `-1001396201652` | 2 pasos (`WAIT CONFIRM` → `Go`) |
| `BIN2_BRUNO` | Bruno Trader - Señales Gratis | `-1002030196886` | Hora programada (`UTC-03`) |
| `BIN3_TOPBIN` | Top Binary Signals | `-1001442002876` | 2 pasos (`WAIT FOR MY GO` → `GO`) + OCR de imagen |
| `BIN4_SIGAI` | Signal AI Americas *(bot)* | `8084146742` | Inmediata *(dar `/start` al bot)* |
| `BIN5_MAGICO` | SEÑALES TRADER MAGICO *(SCAM badge en TG)* | `-1001803023509` | Hora programada (`UTC-3` default, expiración inferida 5m) |
| `BIN6_DREAM` | Dream Señales - GRUPO LIBRE | `-1001723712580` | Hora programada (`UTC -3`) |

## Flujo recomendado por fases

### Fase 1 — Escucha en seco (`DRY_RUN=1`)

Con `DRY_RUN=1` el bot no conecta ni opera en Quotex; solo parsea, prueba el OCR (si `tesseract-ocr` está instalado), programa esperas y registra eventos:

```bash
python bot_binarias_quotex.py
```

Deja pasar 20–50 señales reales y revisa:

```bash
python resumen_binarias.py
```

### Fase 2 — Operando en Quotex DEMO (`DRY_RUN=0`)

Solo después de validar que el parser entiende tus canales:

- `BIN_MODE=demo`
- `DRY_RUN=0`
- `BIN_STAKE=2`
- `BIN_STAKE_MAX=5`

> Si Quotex pide código 2FA en el primer inicio de sesión, corre el primer arranque en una terminal local interactiva para que se cree `session.json` (no subas `session.json` al repo).

### Ver log y métricas

```bash
tail -f datos/binarias_quotex.jsonl
python resumen_binarias.py
```

Eventos registrados: `quotex_connected`, `quotex_connect_error`, `dry_open`, `wait_confirm`, `scheduled_wait`, `scheduled_skip`, `opened`, `result`, `buy_error`, `cooldown_skip`, `parse_skip`.

## Despliegue en Railway (servicio separado)

Este repo incluye un `Dockerfile` con **Python 3.12**, `git` (para `pyquotex`), `tesseract-ocr` (para el OCR de `BIN3_TOPBIN`) y `PYTHONUNBUFFERED=1` para ver logs en vivo. Railway lo detecta automáticamente.

1. En Railway, crea un **servicio nuevo** separado del bot de Damaris/Deriv → *Deploy from GitHub repo* → `RICHIEMC88/TELEGRAM-BINARIAS` (rama `main`).
2. En **Variables**, agrega (sin subir secretos al repo):
   - `TG_API_ID`
   - `TG_API_HASH`
   - `TG_BIN_SESSION` *(sesión NUEVA, distinta a la de Damaris)*
   - `BIN_LISTEN_CHATS=-1001396201652,-1002030196886,-1001442002876,8084146742,-1001803023509,-1001723712580`
   - `BIN_CHAT_LABELS=-1001396201652=BIN1_BOS,-1002030196886=BIN2_BRUNO,-1001442002876=BIN3_TOPBIN,8084146742=BIN4_SIGAI,-1001803023509=BIN5_MAGICO,-1001723712580=BIN6_DREAM`
   - `BIN_MODE=demo`
   - `DRY_RUN=1` *(Fase 1)*
   - `BIN_STAKE=2`, `BIN_STAKE_MAX=5`
   - `BIN_ENABLE_OCR=1`
   - `BIN_SCHEDULED_WAIT=1`, `BIN_DEFAULT_UTC_OFFSET_HOURS=-3`
   - Opcional: `BIN_REPORT_CHAT_ID`
3. *(Opcional)* Para que `datos/binarias_quotex.jsonl` no se borre al redesplegar, monta un **Volume** en `/app/datos`.
4. Cuando Fase 1 (`DRY_RUN=1`) parsee bien 20–50 señales en los **Deploy Logs**, agrega `QUOTEX_EMAIL` y `QUOTEX_PASSWORD` (cuenta **DEMO**) y cambia `DRY_RUN=0` (manteniendo `BIN_MODE=demo`).
