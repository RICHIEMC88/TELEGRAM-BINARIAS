#!/usr/bin/env python3
"""
Bot de opciones binarias para Telegram -> Quotex DEMO.

Flujo:
  Canales nuevos de Telegram (BIN_LISTEN_CHATS)
    -> parser de senales (activo, direccion, expiracion, stake)
    -> filtros de seguridad (BIN_MODE=demo, tope BIN_STAKE_MAX, dedupe, cooldown)
    -> Quotex DEMO (pyquotex, solo si DRY_RUN=0)
    -> log JSONL (datos/binarias_quotex.jsonl) + reporte opcional por Telegram

IMPORTANTE:
  - Este bot es completamente independiente de cualquier bot de Deriv.
  - En esta version el modo live esta bloqueado: solo permite BIN_MODE=demo.
  - Usa siempre una sesion Telegram separada (TG_BIN_SESSION).
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import re
import sys
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional


# ------------------------------------------------------------------------------
# Carga minima de archivo .env sin dependencias externas
# ------------------------------------------------------------------------------

def load_env_file(path: Optional[str] = None) -> Optional[Path]:
    """Carga variables desde .env.binarias (o .env) sin pisar el entorno actual."""
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path))
    else:
        env_override = os.getenv("ENV_FILE")
        if env_override:
            candidates.append(Path(env_override))
        candidates.extend([Path(".env.binarias"), Path(".env")])

    for candidate in candidates:
        if not candidate.is_file():
            continue
        for raw_line in candidate.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            os.environ.setdefault(key, val)
        return candidate
    return None


# ------------------------------------------------------------------------------
# Configuracion
# ------------------------------------------------------------------------------

def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


@dataclass
class Config:
    tg_api_id: int
    tg_api_hash: str
    tg_bin_session: str
    listen_chats: list[str]
    chat_labels: dict[str, str]
    report_chat_id: str
    quotex_email: str
    quotex_password: str
    quotex_host: str
    quotex_lang: str
    mode: str
    dry_run: bool
    stake: float
    stake_max: float
    require_expiry: bool
    default_expiry_sec: int
    force_otc: bool
    cooldown_sec: int
    log_path: Path
    log_skips: bool
    result_buffer_sec: int
    confirm_ttl_sec: int
    enable_ocr: bool
    scheduled_wait: bool
    scheduled_max_wait_sec: int
    scheduled_late_tolerance_sec: int
    scheduled_lead_sec: float
    default_utc_offset_hours: float
    broker: str = "quotex"
    po_ssid: str = ""


def parse_chat_labels(raw: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item or "=" not in item:
            continue
        chat_key, label = item.split("=", 1)
        chat_key = chat_key.strip()
        label = label.strip()
        if chat_key and label:
            labels[chat_key] = label
            labels[chat_key.lower()] = label
    return labels


def load_config(require_telegram: bool = True, require_quotex: bool = False) -> Config:
    mode = os.getenv("BIN_MODE", "demo").strip().lower() or "demo"
    if mode != "demo":
        raise SystemExit(
            f"BLOQUEO DE SEGURIDAD: BIN_MODE='{mode}' no esta permitido. "
            "Esta version solo acepta BIN_MODE=demo."
        )

    dry_run = _env_bool("DRY_RUN", True)
    stake_max = _env_float("BIN_STAKE_MAX", 5.0)
    if stake_max <= 0:
        raise SystemExit("BIN_STAKE_MAX debe ser mayor que 0.")
    stake = _env_float("BIN_STAKE", 2.0)
    if stake <= 0:
        raise SystemExit("BIN_STAKE debe ser mayor que 0.")
    if stake > stake_max:
        print(
            f"[AVISO] BIN_STAKE ({stake}) supera BIN_STAKE_MAX ({stake_max}); "
            f"se recortara a {stake_max}."
        )
        stake = stake_max

    tg_api_id_raw = os.getenv("TG_API_ID", "").strip()
    tg_api_id = int(tg_api_id_raw) if tg_api_id_raw.isdigit() else 0
    tg_api_hash = os.getenv("TG_API_HASH", "").strip()
    tg_bin_session = os.getenv("TG_BIN_SESSION", "").strip()

    listen_chats = [
        item.strip()
        for item in os.getenv("BIN_LISTEN_CHATS", "").split(",")
        if item.strip()
    ]
    chat_labels = parse_chat_labels(os.getenv("BIN_CHAT_LABELS", ""))
    report_chat_id = os.getenv("BIN_REPORT_CHAT_ID", "").strip()

    broker = os.getenv("BIN_BROKER", "quotex").strip().lower() or "quotex"
    if broker not in ("quotex", "pocketoption"):
        raise SystemExit(
            f"BIN_BROKER='{broker}' invalido. Usa 'quotex' o 'pocketoption'."
        )
    po_ssid = os.getenv("PO_SSID", "").strip()

    quotex_email = os.getenv("QUOTEX_EMAIL", "").strip()
    quotex_password = os.getenv("QUOTEX_PASSWORD", "").strip()
    quotex_host = os.getenv("QUOTEX_HOST", "qxbroker.com").strip() or "qxbroker.com"
    quotex_lang = os.getenv("QUOTEX_LANG", "es").strip() or "es"

    if require_telegram:
        missing = []
        if not tg_api_id:
            missing.append("TG_API_ID")
        if not tg_api_hash:
            missing.append("TG_API_HASH")
        if not tg_bin_session:
            missing.append("TG_BIN_SESSION")
        if not listen_chats:
            missing.append("BIN_LISTEN_CHATS")
        if missing:
            raise SystemExit(
                f"Faltan variables obligatorias de Telegram: {', '.join(missing)}. "
                "Revisa .env.binarias.example."
            )

    if require_quotex and not dry_run and broker == "quotex":
        missing_qx = []
        if not quotex_email:
            missing_qx.append("QUOTEX_EMAIL")
        if not quotex_password:
            missing_qx.append("QUOTEX_PASSWORD")
        if missing_qx:
            raise SystemExit(
                f"DRY_RUN=0 con BIN_BROKER=quotex requiere credenciales DEMO: {', '.join(missing_qx)}."
            )

    return Config(
        tg_api_id=tg_api_id,
        tg_api_hash=tg_api_hash,
        tg_bin_session=tg_bin_session,
        listen_chats=listen_chats,
        chat_labels=chat_labels,
        report_chat_id=report_chat_id,
        quotex_email=quotex_email,
        quotex_password=quotex_password,
        quotex_host=quotex_host,
        quotex_lang=quotex_lang,
        mode=mode,
        dry_run=dry_run,
        stake=stake,
        stake_max=stake_max,
        require_expiry=_env_bool("BIN_REQUIRE_EXPIRY", True),
        default_expiry_sec=max(0, _env_int("BIN_DEFAULT_EXPIRY_SEC", 0)),
        force_otc=_env_bool("BIN_FORCE_OTC", True),
        cooldown_sec=max(0, _env_int("BIN_COOLDOWN_SEC", 15)),
        log_path=Path(os.getenv("BIN_LOG", "datos/binarias_quotex.jsonl").strip() or "datos/binarias_quotex.jsonl"),
        log_skips=_env_bool("BIN_LOG_SKIPS", True),
        result_buffer_sec=max(1, _env_int("BIN_RESULT_BUFFER_SEC", 5)),
        confirm_ttl_sec=max(10, _env_int("BIN_CONFIRM_TTL_SEC", 180)),
        enable_ocr=_env_bool("BIN_ENABLE_OCR", True),
        scheduled_wait=_env_bool("BIN_SCHEDULED_WAIT", True),
        scheduled_max_wait_sec=max(30, _env_int("BIN_SCHEDULED_MAX_WAIT_SEC", 900)),
        scheduled_late_tolerance_sec=max(0, _env_int("BIN_SCHEDULED_LATE_TOLERANCE_SEC", 15)),
        scheduled_lead_sec=max(0.0, _env_float("BIN_SCHEDULED_LEAD_SEC", 0.0)),
        default_utc_offset_hours=_env_float("BIN_DEFAULT_UTC_OFFSET_HOURS", -3.0),
        broker=broker,
        po_ssid=po_ssid,
    )


# ------------------------------------------------------------------------------
# Log JSONL
# ------------------------------------------------------------------------------

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_event(log_path: Path, event: str, **fields: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ts": utc_now_iso(),
        "event": event,
        **fields,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return payload


# ------------------------------------------------------------------------------
# Parser de senales (sin red, testeable de forma aislada)
# ------------------------------------------------------------------------------

FIAT_CODES = {
    "EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD",
    "BRL", "MXN", "TRY", "ZAR", "INR", "PKR", "PHP", "IDR",
    "EGP", "NGN", "ARS", "COP", "BDT", "DZD", "CNY", "CNH",
    "HKD", "SGD", "NOK", "SEK", "PLN", "CZK", "HUF", "RUB",
    "SAR", "QAR", "AED", "KWD", "BHD", "OMR", "JOD", "ILS",
    "KRW", "TWD", "THB", "MYR", "VND", "CLP", "PEN", "UYU",
    "RON", "BGN", "UAH", "KZT", "KES", "MAD", "TND", "GHS",
}
METAL_CODES = {"XAU", "XAG", "XPT", "XPD"}
CRYPTO_CODES = {
    "BTC", "ETH", "LTC", "XRP", "SOL", "ADA", "DOGE", "DOT",
    "BNB", "TRX", "SHIB", "AVAX", "LINK", "MATIC", "BCH", "EOS",
    "USDT", "USDC",
}
ALL_ASSET_CODES = FIAT_CODES | METAL_CODES | CRYPTO_CODES

ASSET_ALIASES = {
    "GOLD": "XAUUSD",
    "ORO": "XAUUSD",
    "SILVER": "XAGUSD",
    "PLATA": "XAGUSD",
}

ASSET_LABEL_RE = re.compile(
    r"(?:pair|asset|par|activo|symbol|s[ií]mbolo)\s*[:=\-]\s*([^\n|;,]+)",
    re.IGNORECASE,
)
ASSET_SLASH_RE = re.compile(
    r"\b([A-Za-z]{3,5})\s*/\s*([A-Za-z]{3,4})(?:[\s_\-]*\(?otc\)?)?\b",
    re.IGNORECASE,
)
ASSET_SPACE_RE = re.compile(
    r"\b([A-Za-z]{3})\s+([A-Za-z]{3})(?:[\s_\-]*\(?otc\)?)?\b",
    re.IGNORECASE,
)
ASSET_EXPLICIT_OTC_RE = re.compile(
    r"\b([A-Za-z]{3,6})(?:[\s_\-]+|\s*\()otc\)?\b",
    re.IGNORECASE,
)
ASSET_PLAIN_PAIR_RE = re.compile(
    r"\b([A-Za-z]{6,7})\b"
)
ASSET_ALIAS_RE = re.compile(
    r"\b(GOLD|ORO|SILVER|PLATA)(?:[\s_\-]*\(?otc\)?)?\b",
    re.IGNORECASE,
)

WAIT_CONFIRM_RE = re.compile(
    r"\b(?:wait\s+(?:for\s+)?(?:my\s+)?(?:confirm(?:ation)?|go)|"
    r"espera(?:r)?\s+(?:mi\s+)?(?:confirmaci[oó]n|go|aviso|se[nñ]al)|"
    r"stand\s*by|get\s+ready|prep[aá]r(?:ense|ate|ar)|pre[\s\-]?alert)\b",
    re.IGNORECASE,
)
CONFIRM_TRIGGER_RE = re.compile(
    r"^\s*(?:go+|enter|now|entry|entrar|entrada|vamos|ahora|ejecutar|ya|fire|confirmed?|confirmad[oa])[\s!.🔥🚀✅👉⚡]*$",
    re.IGNORECASE,
)
RESULT_NOISE_RE = re.compile(
    r"\b(?:win\s+option|direct\s+win|mtg\s*\d?\s*(?:win|loss)|sure\s*shot\s*win|"
    r"loss\s+option|itms?|otms?|refund|"
    r"(?:victoria|ganada|perdida|derrota)\s+(?:con|en|sin)\s+martingal[ae]|"
    r"(?:victoria|derrota)\s+directa|"
    r"(?:win|loss)\s+en\s+gale|win\s+directo|"
    r"gale\s*\d?\s*(?:win|loss))\b",
    re.IGNORECASE,
)

DIRECTION_LABEL_RE = re.compile(
    r"(?:direction|direcci[oó]n|action|acci[oó]n|side|signal|se[nñ]al|type|tipo)[ \t]*[:=\-][ \t]*([^\n|;,]+)",
    re.IGNORECASE,
)
CALL_WORD_RE = re.compile(
    r"\b(?:CALL|BUY|LONG|UP|RISE|HIGHER|ABOVE|COMPRA|COMPRAR|ARRIBA|SUBE|ALZA|ALCISTA)\b",
    re.IGNORECASE,
)
PUT_WORD_RE = re.compile(
    r"\b(?:PUT|SELL|SHORT|DOWN|FALL|LOWER|BELOW|VENTA|VENDER|ABAJO|BAJA|BAJISTA)\b",
    re.IGNORECASE,
)
CALL_ARROW_TOKENS = ("▲", "△", "↑", "⬆", "🔼", "↗", "📈")
PUT_ARROW_TOKENS = ("▼", "▽", "↓", "⬇", "🔽", "↘", "📉")
CALL_EMOJI_FALLBACK = ("🟢", "🟩")
PUT_EMOJI_FALLBACK = ("🔴", "🟥")

EXPIRY_LABEL_RE = re.compile(
    r"(?:expiry(?:[ \t]+time)?|expiration|expira(?:ci[oó]n)?|vence|vencimiento|duration|duraci[oó]n|timeframe|time[ \t]*frame|tf|tiempo)[ \t]*[:=\-]?[ \t]*([^\n|;,]+)",
    re.IGNORECASE,
)
HOURS_RE = re.compile(r"\b(\d{1,2})\s*(?:hours?|horas?|hrs?|h)\b", re.IGNORECASE)
MINUTES_RE = re.compile(r"\b(\d{1,3})\s*(?:[- ]\s*)?(?:minutes?|minutos?|mints?|mins?|m)\b", re.IGNORECASE)
SECONDS_RE = re.compile(r"\b(\d{1,4})\s*(?:[- ]\s*)?(?:seconds?|segundos?|secs?|segs?|s)\b", re.IGNORECASE)
TIMEFRAME_PREFIX_RE = re.compile(r"\b([MSH])(\d{1,3})\b", re.IGNORECASE)
MMSS_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")

STAKE_LABEL_RE = re.compile(
    r"(?:stake|monto|apuesta|amount|importe|inversi[oó]n|inversion|entrada(?:[ \t]*de)?|entry[ \t]*amount)[ \t]*[:=\-]?[ \t]*(?:US\$|\$|USD[ \t]*)?(\d+(?:[.,]\d{1,2})?)",
    re.IGNORECASE,
)


@dataclass
class ParsedSignal:
    asset: str
    broker_asset: str
    direction: str
    expiry_sec: int
    stake: float
    original_stake: Optional[float]
    stake_clamped: bool
    stake_from_signal: bool
    expiry_from_signal: bool
    fuente: str
    chat_id: Optional[int]
    message_id: Optional[int]
    raw_text: str
    needs_confirm: bool = False
    asset_source: str = "text"
    scheduled_entry_utc: Optional[str] = None


@dataclass
class ParseResult:
    signal: Optional[ParsedSignal]
    reason: Optional[str] = None
    partial: Optional[dict[str, Any]] = None


def _has_otc_marker(snippet: str) -> bool:
    return bool(re.search(r"(?:^|[\s_\-(])otc(?:\)|$|\b)", snippet, re.IGNORECASE))


def _is_valid_pair_codes(base: str, quote: str) -> bool:
    return base in ALL_ASSET_CODES and quote in ALL_ASSET_CODES and base != quote


def _extract_asset_from_chunk(chunk: str) -> Optional[str]:
    if not chunk:
        return None

    # 1) Pares con barra: EUR/USD, GBP/USD OTC, BTC/USD
    for match in ASSET_SLASH_RE.finditer(chunk):
        base, quote = match.group(1).upper(), match.group(2).upper()
        if _is_valid_pair_codes(base, quote):
            suffix = "_otc" if _has_otc_marker(match.group(0)) else ""
            return f"{base}{quote}{suffix}"

    # 2) Alias de metales con o sin OTC: GOLD, GOLD_otc, ORO
    match_alias = ASSET_ALIAS_RE.search(chunk)
    if match_alias:
        mapped = ASSET_ALIASES[match_alias.group(1).upper()]
        suffix = "_otc" if _has_otc_marker(match_alias.group(0)) else ""
        return f"{mapped}{suffix}"

    # 3) Pares explicitamente marcados con _otc / -otc / (OTC) / OTC
    for match in ASSET_EXPLICIT_OTC_RE.finditer(chunk):
        token = match.group(1).upper()
        if token in ASSET_ALIASES:
            return f"{ASSET_ALIASES[token]}_otc"
        if len(token) == 6 and _is_valid_pair_codes(token[:3], token[3:]):
            return f"{token}_otc"
        if len(token) == 7 and token.endswith("USD") and token[:4] in CRYPTO_CODES:
            return f"{token}_otc"

    # 4) Pares de 6 o 7 letras sin separador: EURUSD, XAUUSD, DOGEUSD
    for match in ASSET_PLAIN_PAIR_RE.finditer(chunk):
        token = match.group(1).upper()
        if len(token) == 6 and _is_valid_pair_codes(token[:3], token[3:]):
            return token
        if len(token) == 7:
            if token[:4] in CRYPTO_CODES and token[4:] in ALL_ASSET_CODES:
                return token
            if token[:3] in CRYPTO_CODES and token[3:] == "USDT":
                return token

    # 5) Pares separados por espacio: AUD USD, EUR USD OTC, XAU USD
    for match in ASSET_SPACE_RE.finditer(chunk):
        base, quote = match.group(1).upper(), match.group(2).upper()
        if _is_valid_pair_codes(base, quote):
            suffix = "_otc" if _has_otc_marker(match.group(0)) else ""
            return f"{base}{quote}{suffix}"

    return None


def parse_asset(text: str) -> Optional[str]:
    """Extrae el activo desde el texto de la senal."""
    if not text:
        return None

    for label_match in ASSET_LABEL_RE.finditer(text):
        asset = _extract_asset_from_chunk(label_match.group(1))
        if asset:
            return asset

    return _extract_asset_from_chunk(text)


def to_quotex_asset(asset: str, force_otc: bool = True) -> str:
    """Convierte el activo parseado al formato esperado por Quotex."""
    cleaned = asset.strip()
    if cleaned.lower().endswith("_otc"):
        return f"{cleaned[:-4].upper()}_otc"

    upper = cleaned.upper()
    if upper in ASSET_ALIASES:
        upper = ASSET_ALIASES[upper]

    if not force_otc:
        return upper

    # Divisas fiat y metales: forzar _otc (evita falso positivo de 'USDC' con USDCHF/USDCAD/USDCOP)
    if len(upper) == 6 and upper[:3] in (FIAT_CODES | METAL_CODES) and upper[3:] in (FIAT_CODES | METAL_CODES):
        return f"{upper}_otc"

    return upper


def _detect_direction_in_chunk(chunk: str) -> tuple[Optional[str], bool]:
    """Retorna (direccion, es_ambiguo) dentro de un fragmento."""
    has_call_word = bool(CALL_WORD_RE.search(chunk))
    has_put_word = bool(PUT_WORD_RE.search(chunk))
    if has_call_word and has_put_word:
        return None, True
    if has_call_word:
        return "call", False
    if has_put_word:
        return "put", False

    has_call_arrow = any(tok in chunk for tok in CALL_ARROW_TOKENS)
    has_put_arrow = any(tok in chunk for tok in PUT_ARROW_TOKENS)
    if has_call_arrow and has_put_arrow:
        return None, True
    if has_call_arrow:
        return "call", False
    if has_put_arrow:
        return "put", False

    has_call_emoji = any(tok in chunk for tok in CALL_EMOJI_FALLBACK)
    has_put_emoji = any(tok in chunk for tok in PUT_EMOJI_FALLBACK)
    if has_call_emoji and has_put_emoji:
        return None, True
    if has_call_emoji:
        return "call", False
    if has_put_emoji:
        return "put", False

    return None, False


def parse_direction(text: str) -> Optional[str]:
    """Extrae 'call' o 'put'. Retorna None si falta o es ambigua."""
    direction, _ = _parse_direction_detailed(text)
    return direction


def _parse_direction_detailed(text: str) -> tuple[Optional[str], bool]:
    if not text:
        return None, False

    for label_match in DIRECTION_LABEL_RE.finditer(text):
        direction, ambiguous = _detect_direction_in_chunk(label_match.group(1))
        if direction or ambiguous:
            return direction, ambiguous

    return _detect_direction_in_chunk(text)


def _extract_expiry_from_chunk(chunk: str, allow_mmss: bool = False) -> Optional[int]:
    if not chunk:
        return None

    # 1) Minutos explicitos (ej. "5 minutes", "2 min", "1m", "1-min")
    match_min = MINUTES_RE.search(chunk)
    if match_min:
        val = int(match_min.group(1))
        if val > 0:
            sec = val * 60
            if 5 <= sec <= 86400:
                return sec

    # 2) Notacion compacta (M1, M5, M15, H1, S30)
    match_tf = TIMEFRAME_PREFIX_RE.search(chunk)
    if match_tf:
        unit = match_tf.group(1).upper()
        val = int(match_tf.group(2))
        if val > 0:
            mult = {"S": 1, "M": 60, "H": 3600}[unit]
            sec = val * mult
            if 5 <= sec <= 86400:
                return sec

    # 3) Horas explicitas
    match_hr = HOURS_RE.search(chunk)
    if match_hr:
        val = int(match_hr.group(1))
        if val > 0:
            sec = val * 3600
            if 5 <= sec <= 86400:
                return sec

    # 4) Segundos explicitos
    match_sec = SECONDS_RE.search(chunk)
    if match_sec:
        val = int(match_sec.group(1))
        if 5 <= val <= 86400:
            return val

    # 5) MM:SS solo dentro de campos etiquetados como expiracion
    if allow_mmss:
        match_mmss = MMSS_RE.search(chunk)
        if match_mmss:
            mm, ss = int(match_mmss.group(1)), int(match_mmss.group(2))
            if mm <= 60 and ss < 60:
                sec = mm * 60 + ss
                if 5 <= sec <= 86400:
                    return sec

    return None


def parse_expiry(text: str) -> Optional[int]:
    """Extrae la expiracion en segundos."""
    if not text:
        return None

    # Prioridad 1: campo etiquetado (expiry, expira, vence, duration, etc.)
    for label_match in EXPIRY_LABEL_RE.finditer(text):
        sec = _extract_expiry_from_chunk(label_match.group(1), allow_mmss=True)
        if sec is not None:
            return sec

    # Prioridad 2: minutos explicitos en el cuerpo
    match_min = MINUTES_RE.search(text)
    if match_min:
        val = int(match_min.group(1))
        if val > 0 and 5 <= val * 60 <= 86400:
            return val * 60

    # Prioridad 3: M5 / M15 / H1 / S30
    match_tf = TIMEFRAME_PREFIX_RE.search(text)
    if match_tf:
        unit = match_tf.group(1).upper()
        val = int(match_tf.group(2))
        if val > 0:
            sec = val * {"S": 1, "M": 60, "H": 3600}[unit]
            if 5 <= sec <= 86400:
                return sec

    # Prioridad 4: segundos explicitos
    match_sec = SECONDS_RE.search(text)
    if match_sec:
        val = int(match_sec.group(1))
        if 5 <= val <= 86400:
            return val

    # Prioridad 5: horas explicitas
    match_hr = HOURS_RE.search(text)
    if match_hr:
        val = int(match_hr.group(1))
        if val > 0 and 5 <= val * 3600 <= 86400:
            return val * 3600

    # Prioridad 6: inferir expiracion desde intervalos consecutivos de HORA / GALE (ej. 17:15 -> 17:20 -> 17:25 = 5m)
    return _infer_expiry_from_gale_times(text)


GALE_TIME_RE = re.compile(
    r"(?:gale|hora)[^\n\d]{0,16}(\d{1,2}):(\d{2})",
    re.IGNORECASE,
)


def _infer_expiry_from_gale_times(text: str) -> Optional[int]:
    if not re.search(r"\bgale\b", text, re.IGNORECASE):
        return None
    mins_list: list[int] = []
    for match in GALE_TIME_RE.finditer(text):
        hh, mm = int(match.group(1)), int(match.group(2))
        if 0 <= hh < 24 and 0 <= mm < 60:
            total = hh * 60 + mm
            if not mins_list or mins_list[-1] != total:
                mins_list.append(total)
    if len(mins_list) < 2:
        return None
    deltas: list[int] = []
    for prev_m, cur_m in zip(mins_list, mins_list[1:]):
        diff = (cur_m - prev_m) % 1440
        if 1 <= diff <= 60:
            deltas.append(diff)
    if not deltas:
        return None
    # Acepta el intervalo solo si es consistente (todos iguales)
    if len(set(deltas)) == 1:
        return deltas[0] * 60
    return None


def parse_stake(text: str) -> Optional[float]:
    """Extrae el stake opcional si viene etiquetado en la senal."""
    if not text:
        return None
    match = STAKE_LABEL_RE.search(text)
    if not match:
        return None
    raw_num = match.group(1).replace(",", ".")
    try:
        value = float(raw_num)
    except ValueError:
        return None
    return value if value > 0 else None


UTC_OFFSET_RE = re.compile(
    r"\b(?:UTC|GMT)[ \t]*([+-])[ \t]*(\d{1,2})(?::(\d{2}))?\b",
    re.IGNORECASE,
)
SEMI_TIME_RE = re.compile(r";[ \t]*(\d{1,2}):(\d{2})[ \t]*;")
NON_ENTRY_LINE_RE = re.compile(r"\b(?:gale|hora\s+l[ií]mite|hora\s*:)\b", re.IGNORECASE)
EXPLICIT_SCHED_MARKER_RE = re.compile(
    r"\b(?:gale|hora\s+l[ií]mite|zona\s+horaria)\b",
    re.IGNORECASE,
)


def parse_utc_offset_minutes(text: str) -> Optional[int]:
    match = UTC_OFFSET_RE.search(text or "")
    if not match:
        return None
    sign = 1 if match.group(1) == "+" else -1
    hours = int(match.group(2))
    mins = int(match.group(3) or 0)
    if hours > 14 or mins >= 60:
        return None
    return sign * (hours * 60 + mins)


def parse_scheduled_entry_utc(
    text: str,
    reference_utc: Optional[datetime] = None,
    default_tz_offset_hours: float = -3.0,
) -> Optional[datetime]:
    """
    Extrae la hora de entrada programada en UTC para formatos como:
      - Bruno Trader:  '• 02:47 [M1] UTC-03'
      - Trader Magico: 'USD/CHF;17:10;PUT ... 1.º GALE —HORA: 17:20'
      - Dream Senales: 'Zona horaria: UTC -3 ... AUD/JPY (OTC) 19:15 ARRIBA ... HORA LIMITE 19:20'
    Retorna None si la senal no parece programada (inmediata o WAIT CONFIRM).
    """
    if not text:
        return None

    tz_offset_min = parse_utc_offset_minutes(text)
    semi_match = SEMI_TIME_RE.search(text)
    has_sched_marker = bool(EXPLICIT_SCHED_MARKER_RE.search(text))

    # Solo tratar como programada si hay zona horaria explicita, formato ;HH:MM;, o bloque GALE/HORA LIMITE
    if tz_offset_min is None and semi_match is None and not has_sched_marker:
        return None

    hh: Optional[int] = None
    mm: Optional[int] = None

    # Prioridad 1: formato 'USD/CHF;17:10;PUT'
    if semi_match:
        cand_h, cand_m = int(semi_match.group(1)), int(semi_match.group(2))
        if 0 <= cand_h < 24 and 0 <= cand_m < 60:
            hh, mm = cand_h, cand_m

    # Prioridad 2: HH:MM en linea que NO sea GALE / HORA LIMITE / HORA:
    if hh is None:
        for line in text.splitlines():
            if NON_ENTRY_LINE_RE.search(line):
                continue
            m = MMSS_RE.search(line)
            if m:
                cand_h, cand_m = int(m.group(1)), int(m.group(2))
                if 0 <= cand_h < 24 and 0 <= cand_m < 60:
                    hh, mm = cand_h, cand_m
                    break

    if hh is None or mm is None:
        return None

    offset_minutes = (
        tz_offset_min if tz_offset_min is not None else int(round(default_tz_offset_hours * 60))
    )
    tz = timezone(timedelta(minutes=offset_minutes))
    ref_utc = reference_utc if reference_utc is not None else datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    ref_local = ref_utc.astimezone(tz)
    candidate_local = ref_local.replace(hour=hh, minute=mm, second=0, microsecond=0)

    # Ajustar cruce de medianoche (ventana +/-12h alrededor del mensaje)
    diff_sec = (candidate_local - ref_local).total_seconds()
    if diff_sec < -43200:
        candidate_local += timedelta(days=1)
    elif diff_sec > 43200:
        candidate_local -= timedelta(days=1)

    return candidate_local.astimezone(timezone.utc)


def parse_signal_detailed(
    texto: str,
    fuente: str = "TEST",
    chat_id: Optional[int] = None,
    message_id: Optional[int] = None,
    *,
    default_stake: Optional[float] = None,
    stake_max: Optional[float] = None,
    require_expiry: Optional[bool] = None,
    default_expiry_sec: Optional[int] = None,
    force_otc: Optional[bool] = None,
    reference_utc: Optional[datetime] = None,
    default_tz_offset_hours: Optional[float] = None,
) -> ParseResult:
    """Parsea una senal y devuelve tanto el objeto como la razon si se descarto."""
    if default_stake is None:
        default_stake = _env_float("BIN_STAKE", 2.0)
    if stake_max is None:
        stake_max = _env_float("BIN_STAKE_MAX", 5.0)
    if require_expiry is None:
        require_expiry = _env_bool("BIN_REQUIRE_EXPIRY", True)
    if default_expiry_sec is None:
        default_expiry_sec = max(0, _env_int("BIN_DEFAULT_EXPIRY_SEC", 0))
    if force_otc is None:
        force_otc = _env_bool("BIN_FORCE_OTC", True)
    if default_tz_offset_hours is None:
        default_tz_offset_hours = _env_float("BIN_DEFAULT_UTC_OFFSET_HOURS", -3.0)

    text = (texto or "").strip()
    if not text:
        return ParseResult(signal=None, reason="empty")
    if RESULT_NOISE_RE.search(text):
        return ParseResult(signal=None, reason="result_message")

    asset = parse_asset(text)
    direction, ambiguous = _parse_direction_detailed(text)
    expiry_sec = parse_expiry(text)
    raw_stake = parse_stake(text)

    if not asset:
        return ParseResult(signal=None, reason="no_asset")
    if ambiguous:
        return ParseResult(
            signal=None,
            reason="ambiguous_direction",
            partial={"asset": asset, "expiry_sec": expiry_sec},
        )
    if not direction:
        return ParseResult(
            signal=None,
            reason="no_direction",
            partial={"asset": asset, "expiry_sec": expiry_sec},
        )

    expiry_from_signal = expiry_sec is not None
    if expiry_sec is None:
        if default_expiry_sec > 0:
            expiry_sec = default_expiry_sec
        elif require_expiry:
            return ParseResult(
                signal=None,
                reason="no_expiry",
                partial={"asset": asset, "direction": direction},
            )
        else:
            expiry_sec = 60

    stake_from_signal = raw_stake is not None
    chosen_stake = raw_stake if raw_stake is not None else default_stake
    original_stake: Optional[float] = None
    stake_clamped = False
    if chosen_stake > stake_max:
        original_stake = chosen_stake
        chosen_stake = stake_max
        stake_clamped = True

    broker_asset = to_quotex_asset(asset, force_otc=force_otc)
    needs_confirm = bool(WAIT_CONFIRM_RE.search(text))
    scheduled_dt = (
        None
        if needs_confirm
        else parse_scheduled_entry_utc(
            text,
            reference_utc=reference_utc,
            default_tz_offset_hours=default_tz_offset_hours,
        )
    )

    return ParseResult(
        signal=ParsedSignal(
            asset=asset,
            broker_asset=broker_asset,
            direction=direction,
            expiry_sec=expiry_sec,
            stake=chosen_stake,
            original_stake=original_stake,
            stake_clamped=stake_clamped,
            stake_from_signal=stake_from_signal,
            expiry_from_signal=expiry_from_signal,
            fuente=fuente,
            chat_id=chat_id,
            message_id=message_id,
            raw_text=text,
            needs_confirm=needs_confirm,
            scheduled_entry_utc=scheduled_dt.isoformat() if scheduled_dt else None,
        )
    )


def is_confirm_trigger(text: str) -> bool:
    """Detecta mensajes cortos de confirmacion como 'Go', 'GO!', 'ENTER' o 'NOW'."""
    return bool(CONFIRM_TRIGGER_RE.match((text or "").strip()))


_OCR_MISSING_WARNED = False


def _message_has_image(message: Any) -> bool:
    if getattr(message, "photo", None) is not None:
        return True
    doc = getattr(message, "document", None)
    mime = getattr(doc, "mime_type", "") or ""
    return mime.startswith("image/")


def extract_asset_from_image_bytes(image_bytes: bytes) -> tuple[Optional[str], str]:
    """
    Intenta extraer un par valido (ej. EUR/CAD -> EURCAD) desde los bytes de una imagen.
    Usa OCR multi-pasada (texto original + mascara de texto blanco invertido) si Pillow/Tesseract
    estan disponibles. Retorna (activo_o_None, texto_ocr_preview).
    """
    global _OCR_MISSING_WARNED
    if not image_bytes:
        return None, ""
    try:
        from io import BytesIO
        from PIL import Image, ImageOps
        import pytesseract
    except ImportError:
        if not _OCR_MISSING_WARNED:
            _OCR_MISSING_WARNED = True
            print(
                "[AVISO] OCR desactivado: instala 'pillow' y 'pytesseract' "
                "(y el binario del sistema 'tesseract-ocr') para leer pares en imagenes."
            )
        return None, ""

    try:
        img = Image.open(BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return None, ""

    # Escalar imagenes pequenas para mejorar lectura de pares tipo EUR/CAD sobre banderas
    w, h = img.size
    if w < 900 and w > 0:
        scale = 2 if w >= 400 else 3
        img = img.resize((w * scale, h * scale), Image.Resampling.LANCZOS)

    gray = ImageOps.grayscale(img)
    high_contrast = ImageOps.autocontrast(gray)
    # Mascaras para texto blanco/claro sobre fondo de color (banderas, banners)
    white_mask_200 = high_contrast.point(lambda p: 0 if p >= 200 else 255)
    white_mask_170 = high_contrast.point(lambda p: 0 if p >= 170 else 255)

    # Priorizamos zona central/completa donde suelen ir los pares
    variants = [white_mask_200, white_mask_170, high_contrast]
    last_preview = ""
    ocr_cfg = "--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz/ _-"
    try:
        for variant in variants:
            raw_text = pytesseract.image_to_string(variant, config=ocr_cfg) or ""
            cleaned = " ".join(raw_text.split())
            if cleaned:
                last_preview = cleaned[:120]
            asset = parse_asset(raw_text)
            if asset:
                return asset, last_preview
    except Exception as exc:
        if not _OCR_MISSING_WARNED:
            _OCR_MISSING_WARNED = True
            print(f"[AVISO] Tesseract OCR fallo ({exc}); verifica que 'tesseract-ocr' este instalado.")
        return None, ""

    return None, last_preview


def parse_signal(
    texto: str,
    fuente: str = "TEST",
    chat_id: Optional[int] = None,
    message_id: Optional[int] = None,
) -> Optional[ParsedSignal]:
    """Interfaz publica simple compatible con el knowhow."""
    return parse_signal_detailed(texto, fuente=fuente, chat_id=chat_id, message_id=message_id).signal


# ------------------------------------------------------------------------------
# Helper sync/async para tolerar diferencias entre versiones de pyquotex
# ------------------------------------------------------------------------------

async def maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _extract_order_id(info: Any) -> Optional[str]:
    if info is None:
        return None
    if isinstance(info, dict):
        for key in ("id", "order_id", "trade_id", "deal_id"):
            val = info.get(key)
            if val is not None and str(val).strip():
                return str(val)
        return None
    if isinstance(info, (str, int)):
        return str(info)
    for attr in ("id", "order_id"):
        val = getattr(info, attr, None)
        if val is not None and str(val).strip():
            return str(val)
    return None


def _normalize_outcome(raw_status: Any, profit: Optional[float]) -> str:
    if isinstance(raw_status, str):
        low = raw_status.strip().lower()
        if low in ("win", "won", "profit"):
            return "win"
        if low in ("loss", "lost", "lose"):
            return "loss"
        if low in ("draw", "tie", "equal", "refund"):
            return "draw"
    if isinstance(raw_status, bool):
        return "win" if raw_status else "loss"
    if profit is not None:
        if profit > 0:
            return "win"
        if profit < 0:
            return "loss"
    return "sin_resultado"


# ------------------------------------------------------------------------------
# Adaptador Quotex DEMO
# ------------------------------------------------------------------------------

class QuotexDemo:
    """Wrapper seguro para operar UNICAMENTE en cuenta DEMO/PRACTICE de Quotex."""

    def __init__(self, cfg: Config) -> None:
        if cfg.mode != "demo":
            raise RuntimeError("QuotexDemo solo puede ejecutarse con BIN_MODE=demo.")
        self.cfg = cfg
        self.client: Any = None
        self.connected: bool = False
        self.balance: Optional[float] = None
        self._buy_lock = asyncio.Lock()

    async def connect(self) -> tuple[bool, Any]:
        # Workaround bug en pyquotex (login.py usa home.reason_phrase sobre curl_cffi.Response)
        try:
            from curl_cffi import requests as _cffi_requests
            if not hasattr(_cffi_requests.Response, "reason_phrase"):
                _cffi_requests.Response.reason_phrase = property(  # type: ignore[attr-defined]
                    lambda self: (
                        getattr(self, "reason", None)
                        or f"HTTP {getattr(self, 'status_code', '?')}"
                    )
                )
        except Exception:
            pass

        try:
            from pyquotex.stable_api import Quotex
        except ImportError as exc:
            raise SystemExit(
                "No se pudo importar pyquotex. Instala dependencias con:\n"
                "  pip install -r requirements_binarias.txt"
            ) from exc

        kwargs: dict[str, Any] = {
            "email": self.cfg.quotex_email,
            "password": self.cfg.quotex_password,
            "host": self.cfg.quotex_host,
        }
        sig = inspect.signature(Quotex.__init__)
        if "lang" in sig.parameters:
            kwargs["lang"] = self.cfg.quotex_lang

        self.client = Quotex(**kwargs)

        # Forzar modo practica/demo antes de conectar (si la libreria lo soporta)
        if hasattr(self.client, "set_account_mode"):
            await maybe_await(self.client.set_account_mode("PRACTICE"))
        if hasattr(self.client, "account_is_demo"):
            self.client.account_is_demo = 1

        if not sys.stdin.isatty():
            print(
                "[AVISO] Sin TTY interactiva: si Quotex pide codigo 2FA por primera vez, "
                "genera session.json primero corriendo en consola local."
            )

        try:
            res = await maybe_await(self.client.connect())
        except Exception as exc:
            self.connected = False
            reason = f"{type(exc).__name__}: {exc}"
            log_event(
                self.cfg.log_path,
                "quotex_connect_error",
                host=self.cfg.quotex_host,
                reason=reason,
            )
            return False, reason

        if isinstance(res, tuple):
            ok, reason = bool(res[0]), res[1] if len(res) > 1 else ""
        else:
            ok, reason = bool(res), ""

        if not ok:
            self.connected = False
            log_event(
                self.cfg.log_path,
                "quotex_connect_error",
                host=self.cfg.quotex_host,
                reason=str(reason),
            )
            return False, reason

        # Reafirmar modo DEMO despues de conectar
        await self._ensure_demo_mode()

        if hasattr(self.client, "get_balance"):
            try:
                bal = await maybe_await(self.client.get_balance())
                self.balance = float(bal) if bal is not None else None
            except Exception as exc:
                print(f"[AVISO] No se pudo leer balance demo: {exc}")

        self.connected = True
        log_event(
            self.cfg.log_path,
            "quotex_connected",
            mode="demo",
            host=self.cfg.quotex_host,
            balance=self.balance,
        )
        return True, reason

    async def _ensure_demo_mode(self) -> None:
        if self.client is None:
            return
        if hasattr(self.client, "change_account"):
            demo_arg: Any = "PRACTICE"
            try:
                from pyquotex.utils.account_type import AccountType
                demo_arg = AccountType.DEMO
            except ImportError:
                demo_arg = "PRACTICE"
            try:
                await maybe_await(self.client.change_account(demo_arg))
            except Exception:
                # Fallback por si la version espera string "PRACTICE"
                if demo_arg != "PRACTICE":
                    await maybe_await(self.client.change_account("PRACTICE"))
        if hasattr(self.client, "account_is_demo"):
            self.client.account_is_demo = 1

    async def get_payout(self, broker_asset: str) -> Optional[float]:
        if self.client is None or not hasattr(self.client, "get_payout_by_asset"):
            return None
        try:
            payout = await maybe_await(self.client.get_payout_by_asset(broker_asset))
            if payout is not None:
                return float(payout)
        except Exception:
            return None
        return None

    async def buy(self, sig: ParsedSignal) -> dict[str, Any]:
        if not self.connected or self.client is None:
            return {"ok": False, "error": "not_connected", "raw": None}

        # Doble candado de seguridad antes de cada envio
        if self.cfg.mode != "demo":
            return {"ok": False, "error": "live_blocked", "raw": None}
        if sig.stake > self.cfg.stake_max:
            return {"ok": False, "error": "stake_exceeds_max", "raw": None}

        async with self._buy_lock:
            payout_est = await self.get_payout(sig.broker_asset)

            try:
                res = await maybe_await(
                    self.client.buy(sig.stake, sig.broker_asset, sig.direction, sig.expiry_sec)
                )
            except Exception as exc:
                return {"ok": False, "error": str(exc), "raw": None, "payout_est": payout_est}

        if isinstance(res, tuple) and len(res) >= 2:
            status, info = bool(res[0]), res[1]
        elif isinstance(res, tuple) and len(res) == 1:
            status, info = bool(res[0]), None
        else:
            status, info = bool(res), res

        order_id = _extract_order_id(info)
        if not status:
            return {
                "ok": False,
                "error": "broker_rejected",
                "order_id": order_id,
                "raw": str(info),
                "payout_est": payout_est,
            }

        return {
            "ok": True,
            "order_id": order_id,
            "raw": info,
            "payout_est": payout_est,
        }

    async def check_result(self, order_id: str, duration_sec: int) -> dict[str, Any]:
        if not self.connected or self.client is None:
            return {"outcome": "sin_resultado", "profit": None, "raw": "not_connected"}

        if not hasattr(self.client, "check_win"):
            return {"outcome": "sin_resultado", "profit": None, "raw": "check_win_missing"}

        try:
            sig = inspect.signature(self.client.check_win)
            params = list(sig.parameters.values())
            positional_count = sum(
                1
                for p in params
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
            if positional_count >= 2:
                res = await maybe_await(self.client.check_win(order_id, duration_sec))
            else:
                res = await maybe_await(self.client.check_win(order_id))
        except Exception as exc:
            return {"outcome": "sin_resultado", "profit": None, "raw": str(exc)}

        raw_status: Any = res
        profit: Optional[float] = None
        if isinstance(res, tuple):
            raw_status = res[0]
            if len(res) >= 2 and res[1] is not None:
                try:
                    profit = float(res[1])
                except (TypeError, ValueError):
                    profit = None

        # pyquotex v1.1.0 devuelve ("loss", 0.0) cuando agota timeout de 300s;
        # confirmar con get_result(order_id) si esta disponible.
        if profit == 0.0 and hasattr(self.client, "get_result"):
            try:
                hist = await maybe_await(self.client.get_result(order_id))
                if isinstance(hist, tuple) and len(hist) >= 2:
                    raw_status = hist[0]
                    profit = float(hist[1]) if hist[1] is not None else profit
                elif isinstance(hist, dict):
                    raw_status = hist.get("result", hist.get("status", raw_status))
                    if hist.get("profit") is not None:
                        profit = float(hist["profit"])
                elif hist is not None:
                    raw_status = hist
            except Exception:
                pass

        outcome = _normalize_outcome(raw_status, profit)
        # Si llego ("loss", 0.0) incluso tras confirmar, marcar sin_resultado para no sesgar metricas
        if outcome == "loss" and profit == 0.0:
            outcome = "sin_resultado"

        return {
            "outcome": outcome,
            "profit": profit,
            "raw": str(res),
        }

    async def close(self) -> None:
        if self.client is not None and hasattr(self.client, "close"):
            try:
                await maybe_await(self.client.close())
            except Exception:
                pass
        self.connected = False


# ------------------------------------------------------------------------------
# Adaptador Pocket Option DEMO (BinaryOptionsToolsV2)
# ------------------------------------------------------------------------------

class PocketOptionDemo:
    """Wrapper seguro para operar UNICAMENTE en cuenta DEMO de Pocket Option."""

    def __init__(self, cfg: Config) -> None:
        if cfg.mode != "demo":
            raise RuntimeError("PocketOptionDemo solo puede ejecutarse con BIN_MODE=demo.")
        self.cfg = cfg
        self.client: Any = None
        self.connected: bool = False
        self.balance: Optional[float] = None
        self.guest_demo: bool = False
        self._buy_lock = asyncio.Lock()

    async def connect(self) -> tuple[bool, Any]:
        try:
            from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
        except ImportError as exc:
            raise SystemExit(
                "No se pudo importar BinaryOptionsToolsV2. Instala dependencias con:\n"
                "  pip install -r requirements_binarias.txt"
            ) from exc

        try:
            if self.cfg.po_ssid:
                self.guest_demo = False
                self.client = PocketOptionAsync(self.cfg.po_ssid)
            else:
                self.guest_demo = True
                print("[INFO] Sin PO_SSID: conectando en cuenta DEMO invitada (try_demo)...")
                self.client = await PocketOptionAsync.try_demo()

            if hasattr(self.client, "wait_for_assets"):
                await maybe_await(self.client.wait_for_assets(timeout=60.0))

            # Candado duro: is_demo() es sincrono en BinaryOptionsToolsV2
            if hasattr(self.client, "is_demo") and not bool(self.client.is_demo()):
                await self.close()
                reason = "BLOQUEO: PO_SSID corresponde a cuenta REAL, no DEMO."
                log_event(
                    self.cfg.log_path,
                    "po_connect_error",
                    mode="demo",
                    reason=reason,
                )
                return False, reason

            if hasattr(self.client, "balance"):
                try:
                    bal = await maybe_await(self.client.balance())
                    self.balance = float(bal) if bal is not None else None
                except Exception as exc:
                    print(f"[AVISO] No se pudo leer balance PO demo: {exc}")
        except Exception as exc:
            self.connected = False
            reason = f"{type(exc).__name__}: {exc}"
            log_event(
                self.cfg.log_path,
                "po_connect_error",
                mode="demo",
                guest_demo=self.guest_demo,
                reason=reason,
            )
            return False, reason

        self.connected = True
        log_event(
            self.cfg.log_path,
            "po_connected",
            mode="demo",
            guest_demo=self.guest_demo,
            balance=self.balance,
        )
        return True, "ok"

    async def buy(self, sig: ParsedSignal) -> dict[str, Any]:
        if not self.connected or self.client is None:
            return {"ok": False, "error": "not_connected", "raw": None}
        if self.cfg.mode != "demo":
            return {"ok": False, "error": "live_blocked", "raw": None}
        if hasattr(self.client, "is_demo") and not bool(self.client.is_demo()):
            return {"ok": False, "error": "real_account_blocked", "raw": None}
        if sig.stake > self.cfg.stake_max:
            return {"ok": False, "error": "stake_exceeds_max", "raw": None}

        async with self._buy_lock:
            payout_est: Optional[float] = None
            if hasattr(self.client, "payout"):
                try:
                    raw_p = await maybe_await(self.client.payout(sig.broker_asset, timeout=5))
                    if raw_p is not None:
                        payout_est = float(raw_p)
                except Exception:
                    payout_est = None

            try:
                if sig.direction == "call":
                    res = await maybe_await(
                        self.client.buy(sig.broker_asset, sig.stake, sig.expiry_sec, check_win=False)
                    )
                else:
                    res = await maybe_await(
                        self.client.sell(sig.broker_asset, sig.stake, sig.expiry_sec, check_win=False)
                    )
            except Exception as exc:
                return {"ok": False, "error": str(exc), "raw": None, "payout_est": payout_est}

        order_id: Optional[str] = None
        info: Any = res
        if isinstance(res, tuple) and len(res) >= 2:
            order_id = str(res[0]) if res[0] is not None else None
            info = res[1]
        else:
            order_id = _extract_order_id(res)

        if not order_id:
            return {
                "ok": False,
                "error": "broker_rejected",
                "order_id": None,
                "raw": str(info),
                "payout_est": payout_est,
            }

        return {
            "ok": True,
            "order_id": order_id,
            "raw": str(info),
            "payout_est": payout_est,
        }

    async def check_result(self, order_id: str, duration_sec: int) -> dict[str, Any]:
        if not self.connected or self.client is None:
            return {"outcome": "sin_resultado", "profit": None, "raw": "not_connected"}
        try:
            settled = await maybe_await(
                self.client.check_win(order_id, timeout_seconds=duration_sec + 30)
            )
        except Exception as exc:
            return {"outcome": "sin_resultado", "profit": None, "raw": str(exc)}

        raw_result: Any = None
        profit: Optional[float] = None
        if isinstance(settled, dict):
            raw_result = settled.get("result")
            if settled.get("profit") is not None:
                profit = float(settled["profit"])
        else:
            raw_result = getattr(settled, "result", None)
            raw_profit = getattr(settled, "profit", None)
            if raw_profit is not None:
                try:
                    profit = float(raw_profit)
                except (TypeError, ValueError):
                    profit = None
            if raw_result is None:
                if getattr(settled, "is_win", False):
                    raw_result = "win"
                elif getattr(settled, "is_loss", False):
                    raw_result = "loss"
                elif getattr(settled, "is_draw", False):
                    raw_result = "draw"

        outcome = _normalize_outcome(raw_result, profit)
        return {
            "outcome": outcome,
            "profit": profit,
            "raw": str(settled),
        }

    async def close(self) -> None:
        if self.client is not None and hasattr(self.client, "shutdown"):
            try:
                await maybe_await(self.client.shutdown())
            except Exception:
                pass
        self.connected = False


# ------------------------------------------------------------------------------
# Deduplicacion y cooldown
# ------------------------------------------------------------------------------

class SignalGuard:
    """Anti-duplicados por (chat_id, message_id) y cooldown por canal+activo+direccion."""

    def __init__(self, cooldown_sec: int, max_seen: int = 5000, confirm_ttl_sec: int = 180) -> None:
        self.cooldown_sec = cooldown_sec
        self.max_seen = max_seen
        self.confirm_ttl_sec = confirm_ttl_sec
        self._seen: OrderedDict[tuple[int, int], float] = OrderedDict()
        self._last_open: dict[tuple[str, str, str], float] = {}
        self._pending: dict[int, list[tuple[ParsedSignal, float]]] = {}

    def seen_before(self, chat_id: int, message_id: int) -> bool:
        key = (chat_id, message_id)
        if key in self._seen:
            return True
        self._seen[key] = time.monotonic()
        while len(self._seen) > self.max_seen:
            self._seen.popitem(last=False)
        return False

    def store_pending(self, chat_id: int, sig: ParsedSignal) -> None:
        now = time.monotonic()
        expires_at = now + self.confirm_ttl_sec
        items = [pair for pair in self._pending.get(chat_id, []) if pair[1] > now]
        items.append((sig, expires_at))
        self._pending[chat_id] = items[-5:]

    def pop_pending(self, chat_id: int, reply_to_msg_id: Optional[int] = None) -> Optional[ParsedSignal]:
        now = time.monotonic()
        items = [pair for pair in self._pending.get(chat_id, []) if pair[1] > now]
        if not items:
            self._pending.pop(chat_id, None)
            return None
        chosen_idx: Optional[int] = None
        if reply_to_msg_id is not None:
            for idx, (sig, _) in enumerate(items):
                if sig.message_id == reply_to_msg_id:
                    chosen_idx = idx
                    break
        if chosen_idx is None:
            chosen_idx = len(items) - 1
        sig, _ = items.pop(chosen_idx)
        if items:
            self._pending[chat_id] = items
        else:
            self._pending.pop(chat_id, None)
        return sig

    def check_cooldown(self, fuente: str, asset: str, direction: str) -> Optional[float]:
        """Retorna segundos restantes si esta en cooldown, o None si puede operar."""
        if self.cooldown_sec <= 0:
            return None
        key = (fuente, asset.upper(), direction.lower())
        last = self._last_open.get(key)
        if last is None:
            return None
        elapsed = time.monotonic() - last
        if elapsed < self.cooldown_sec:
            return round(self.cooldown_sec - elapsed, 2)
        return None

    def mark_opened(self, fuente: str, asset: str, direction: str) -> None:
        key = (fuente, asset.upper(), direction.lower())
        self._last_open[key] = time.monotonic()


# ------------------------------------------------------------------------------
# Listener Telegram
# ------------------------------------------------------------------------------

def _parse_chat_target(raw: str) -> int | str:
    s = raw.strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


def _resolve_label(cfg: Config, chat_id: int, username: Optional[str], fallback_title: str) -> str:
    for key in (str(chat_id), username or "", f"@{username}" if username else ""):
        if not key:
            continue
        if key in cfg.chat_labels:
            return cfg.chat_labels[key]
        if key.lower() in cfg.chat_labels:
            return cfg.chat_labels[key.lower()]
    if username:
        return f"@{username}"
    return fallback_title or str(chat_id)


async def _send_report(client: Any, cfg: Config, text: str) -> None:
    if not cfg.report_chat_id:
        return
    try:
        await client.send_message(_parse_chat_target(cfg.report_chat_id), text)
    except Exception as exc:
        print(f"[AVISO] No se pudo enviar reporte a {cfg.report_chat_id}: {exc}")


async def _watch_result(
    broker: QuotexDemo,
    tg_client: Any,
    cfg: Config,
    sig: ParsedSignal,
    order_id: str,
) -> None:
    # Esperar un pequeno margen al vencimiento antes de consultar check_win
    wait_before = max(0, sig.expiry_sec - 2) if sig.expiry_sec > 10 else 0
    if wait_before:
        await asyncio.sleep(wait_before)

    result = await broker.check_result(order_id, sig.expiry_sec + cfg.result_buffer_sec)
    outcome = result["outcome"]
    profit = result["profit"]
    log_event(
        cfg.log_path,
        "result",
        mode=cfg.mode,
        fuente=sig.fuente,
        chat_id=sig.chat_id,
        message_id=sig.message_id,
        order_id=order_id,
        asset=sig.asset,
        broker_asset=sig.broker_asset,
        direction=sig.direction,
        expiry_sec=sig.expiry_sec,
        stake=sig.stake,
        outcome=outcome,
        profit=profit,
        raw=result["raw"],
    )
    print(
        f"[RESULT] {sig.fuente} {sig.broker_asset} {sig.direction.upper()} "
        f"id={order_id} -> {outcome} profit={profit}"
    )
    await _send_report(
        tg_client,
        cfg,
        f"[BIN DEMO RESULT] {sig.fuente} | {sig.broker_asset} {sig.direction.upper()} "
        f"| {outcome.upper()} | profit={profit} | id={order_id}",
    )


async def run_bot(cfg: Config) -> None:
    try:
        from telethon import TelegramClient, events
        from telethon.sessions import StringSession
    except ImportError as exc:
        raise SystemExit(
            "Falta telethon. Instala dependencias con:\n"
            "  pip install -r requirements_binarias.txt"
        ) from exc

    guard = SignalGuard(cooldown_sec=cfg.cooldown_sec, confirm_ttl_sec=cfg.confirm_ttl_sec)
    broker: Any = None
    background_tasks: set[asyncio.Task[Any]] = set()

    if not cfg.dry_run:
        if cfg.broker == "pocketoption":
            broker = PocketOptionDemo(cfg)
            ok, reason = await broker.connect()
            if not ok:
                raise SystemExit(f"Pocket Option no conecto: {reason}")
            acct_kind = "guest try_demo" if broker.guest_demo else "PO_SSID demo"
            print(
                f"[OK] Pocket Option DEMO conectado ({acct_kind}) | "
                f"balance={broker.balance} | stake={cfg.stake} (max {cfg.stake_max})"
            )
        else:
            broker = QuotexDemo(cfg)
            ok, reason = await broker.connect()
            if not ok:
                raise SystemExit(f"Quotex no conecto: {reason}")
            print(
                f"[OK] Quotex DEMO conectado ({cfg.quotex_host}) | "
                f"balance={broker.balance} | stake={cfg.stake} (max {cfg.stake_max})"
            )
    else:
        print(
            f"[DRY_RUN=1] Escucha en seco activada | broker={cfg.broker} | NO opera | "
            f"stake={cfg.stake} (max {cfg.stake_max})"
        )

    tg_client = TelegramClient(StringSession(cfg.tg_bin_session), cfg.tg_api_id, cfg.tg_api_hash)
    await tg_client.connect()
    if not await tg_client.is_user_authorized():
        if broker is not None:
            await broker.close()
        await tg_client.disconnect()
        raise SystemExit(
            "Sesion Telegram no autorizada. Regenera TG_BIN_SESSION en tu PC "
            "(sesion SEPARADA del bot de Deriv)."
        )

    # Precargar dialogos para poblar el cache de entidades en StringSession nueva
    # (necesario para resolver IDs numericos de bots/usuarios como BIN4_SIGAI).
    await tg_client.get_dialogs()

    targets: list[Any] = []
    chat_label_map: dict[int, str] = {}
    for raw_target in cfg.listen_chats:
        parsed_target = _parse_chat_target(raw_target)
        try:
            entity = await tg_client.get_entity(parsed_target)
            full_id = await tg_client.get_peer_id(entity)
            username = getattr(entity, "username", None)
            title = getattr(entity, "title", None) or getattr(entity, "first_name", "") or raw_target
            label = _resolve_label(cfg, full_id, username, title)
            chat_label_map[full_id] = label
            targets.append(entity)
            print(f"[CANAL] {label} -> id={full_id} (origen={raw_target})")
        except Exception as exc:
            raise SystemExit(f"No se pudo resolver el canal '{raw_target}': {exc}") from exc

    scheduled_keys: set[tuple[str, str, str, str]] = set()

    async def _execute_signal(
        sig: ParsedSignal,
        msg_dt: Optional[datetime],
        msg_ts: float,
        latency_ms: float,
    ) -> None:
        rem = guard.check_cooldown(sig.fuente, sig.asset, sig.direction)
        if rem is not None:
            log_event(
                cfg.log_path,
                "cooldown_skip",
                fuente=sig.fuente,
                chat_id=sig.chat_id,
                message_id=sig.message_id,
                asset=sig.asset,
                broker_asset=sig.broker_asset,
                asset_source=sig.asset_source,
                direction=sig.direction,
                expiry_sec=sig.expiry_sec,
                scheduled_entry_utc=sig.scheduled_entry_utc,
                remaining_sec=rem,
                latency_ms=latency_ms,
            )
            print(f"[COOLDOWN] {sig.fuente} {sig.broker_asset} {sig.direction} ({rem}s restantes)")
            return

        if cfg.dry_run or broker is None:
            guard.mark_opened(sig.fuente, sig.asset, sig.direction)
            log_event(
                cfg.log_path,
                "dry_open",
                mode=cfg.mode,
                fuente=sig.fuente,
                chat_id=sig.chat_id,
                message_id=sig.message_id,
                asset=sig.asset,
                broker_asset=sig.broker_asset,
                asset_source=sig.asset_source,
                direction=sig.direction,
                expiry_sec=sig.expiry_sec,
                stake=sig.stake,
                original_stake=sig.original_stake,
                stake_clamped=sig.stake_clamped,
                scheduled_entry_utc=sig.scheduled_entry_utc,
                latency_ms=latency_ms,
                msg_ts=msg_dt.isoformat() if msg_dt else None,
            )
            print(
                f"[DRY_OPEN] {sig.fuente} | {sig.broker_asset} ({sig.asset_source}) "
                f"{sig.direction.upper()} {sig.expiry_sec}s stake=${sig.stake}"
                + (" (recortado)" if sig.stake_clamped else "")
                + (f" sched={sig.scheduled_entry_utc}" if sig.scheduled_entry_utc else "")
            )
            return

        buy_res = await broker.buy(sig)
        open_latency_ms = round(max(0.0, (time.time() - msg_ts) * 1000.0), 1)

        if not buy_res.get("ok"):
            log_event(
                cfg.log_path,
                "buy_error",
                mode=cfg.mode,
                fuente=sig.fuente,
                chat_id=sig.chat_id,
                message_id=sig.message_id,
                asset=sig.asset,
                broker_asset=sig.broker_asset,
                asset_source=sig.asset_source,
                direction=sig.direction,
                expiry_sec=sig.expiry_sec,
                stake=sig.stake,
                payout_est=buy_res.get("payout_est"),
                scheduled_entry_utc=sig.scheduled_entry_utc,
                error=buy_res.get("error"),
                raw=buy_res.get("raw"),
                latency_ms=open_latency_ms,
            )
            print(
                f"[BUY_ERROR] {sig.fuente} | {sig.broker_asset} {sig.direction.upper()} "
                f"error={buy_res.get('error')} raw={buy_res.get('raw')}"
            )
            await _send_report(
                tg_client,
                cfg,
                f"[BIN DEMO ERROR] {sig.fuente} | {sig.broker_asset} {sig.direction.upper()} "
                f"| {buy_res.get('error')}",
            )
            return

        guard.mark_opened(sig.fuente, sig.asset, sig.direction)
        order_id = buy_res.get("order_id") or ""
        log_event(
            cfg.log_path,
            "opened",
            mode=cfg.mode,
            fuente=sig.fuente,
            chat_id=sig.chat_id,
            message_id=sig.message_id,
            order_id=order_id,
            asset=sig.asset,
            broker_asset=sig.broker_asset,
            asset_source=sig.asset_source,
            direction=sig.direction,
            expiry_sec=sig.expiry_sec,
            stake=sig.stake,
            original_stake=sig.original_stake,
            stake_clamped=sig.stake_clamped,
            payout_est=buy_res.get("payout_est"),
            scheduled_entry_utc=sig.scheduled_entry_utc,
            latency_ms=open_latency_ms,
            msg_ts=msg_dt.isoformat() if msg_dt else None,
        )
        print(
            f"[OPENED] {sig.fuente} | {sig.broker_asset} ({sig.asset_source}) "
            f"{sig.direction.upper()} {sig.expiry_sec}s stake=${sig.stake} id={order_id}"
        )
        await _send_report(
            tg_client,
            cfg,
            f"[BIN DEMO OPEN] {sig.fuente} | {sig.broker_asset} {sig.direction.upper()} "
            f"{sig.expiry_sec}s | ${sig.stake} | id={order_id}",
        )

        if order_id:
            task = asyncio.create_task(_watch_result(broker, tg_client, cfg, sig, order_id))
            background_tasks.add(task)
            task.add_done_callback(background_tasks.discard)

    async def _run_scheduled(
        delay_sec: float,
        sched_key: tuple[str, str, str, str],
        sig: ParsedSignal,
        msg_dt: Optional[datetime],
        msg_ts: float,
        latency_ms: float,
    ) -> None:
        try:
            await asyncio.sleep(delay_sec)
            await _execute_signal(sig, msg_dt, msg_ts, latency_ms)
        finally:
            scheduled_keys.discard(sched_key)

    @tg_client.on(events.NewMessage(chats=targets))
    async def on_new_message(event: Any) -> None:
        received_ts = time.time()
        msg_dt = event.message.date
        msg_ts = msg_dt.timestamp() if msg_dt else received_ts
        latency_ms = round(max(0.0, (received_ts - msg_ts) * 1000.0), 1)

        chat_id = int(event.chat_id)
        message_id = int(event.message.id)
        fuente = chat_label_map.get(chat_id, str(chat_id))
        text = event.raw_text or ""

        if guard.seen_before(chat_id, message_id):
            return

        sig: Optional[ParsedSignal] = None
        if is_confirm_trigger(text):
            reply_to = getattr(event.message, "reply_to_msg_id", None)
            pending_sig = guard.pop_pending(chat_id, reply_to_msg_id=reply_to)
            if pending_sig is None:
                if cfg.log_skips:
                    log_event(
                        cfg.log_path,
                        "parse_skip",
                        fuente=fuente,
                        chat_id=chat_id,
                        message_id=message_id,
                        reason="confirm_no_pending",
                        latency_ms=latency_ms,
                        preview=text.strip()[:80],
                    )
                return
            sig = pending_sig
            print(
                f"[CONFIRM] {sig.fuente} '{text.strip()}' activa {sig.broker_asset} "
                f"{sig.direction.upper()} {sig.expiry_sec}s (senal msg={sig.message_id})"
            )
        else:
            ref_utc = msg_dt.astimezone(timezone.utc) if msg_dt else datetime.now(timezone.utc)
            result = parse_signal_detailed(
                text,
                fuente=fuente,
                chat_id=chat_id,
                message_id=message_id,
                default_stake=cfg.stake,
                stake_max=cfg.stake_max,
                require_expiry=cfg.require_expiry,
                default_expiry_sec=cfg.default_expiry_sec,
                force_otc=cfg.force_otc,
                reference_utc=ref_utc,
                default_tz_offset_hours=cfg.default_utc_offset_hours,
            )

            ocr_preview = ""
            if (
                result.signal is None
                and result.reason == "no_asset"
                and cfg.enable_ocr
                and _message_has_image(event.message)
                and parse_direction(text) is not None
            ):
                try:
                    img_bytes = await event.message.download_media(file=bytes)
                except Exception as exc:
                    img_bytes = None
                    ocr_preview = f"download_error:{exc}"
                if img_bytes:
                    ocr_asset, ocr_preview = await asyncio.to_thread(
                        extract_asset_from_image_bytes, img_bytes
                    )
                    if ocr_asset:
                        result = parse_signal_detailed(
                            f"{ocr_asset}\n{text}",
                            fuente=fuente,
                            chat_id=chat_id,
                            message_id=message_id,
                            default_stake=cfg.stake,
                            stake_max=cfg.stake_max,
                            require_expiry=cfg.require_expiry,
                            default_expiry_sec=cfg.default_expiry_sec,
                            force_otc=cfg.force_otc,
                            reference_utc=ref_utc,
                            default_tz_offset_hours=cfg.default_utc_offset_hours,
                        )
                        if result.signal is not None:
                            result.signal.asset_source = "ocr"
                            print(
                                f"[OCR] {fuente} leyo '{ocr_asset}' desde la imagen "
                                f"(msg={message_id})"
                            )

            if result.signal is None:
                if cfg.log_skips:
                    preview = " ".join(text.split())[:160]
                    skip_fields: dict[str, Any] = {
                        "fuente": fuente,
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "reason": result.reason,
                        "partial": result.partial,
                        "latency_ms": latency_ms,
                        "preview": preview,
                    }
                    if ocr_preview:
                        skip_fields["ocr_preview"] = ocr_preview
                    log_event(cfg.log_path, "parse_skip", **skip_fields)
                return

            sig = result.signal
            if sig.needs_confirm:
                guard.store_pending(chat_id, sig)
                log_event(
                    cfg.log_path,
                    "wait_confirm",
                    fuente=sig.fuente,
                    chat_id=sig.chat_id,
                    message_id=sig.message_id,
                    asset=sig.asset,
                    broker_asset=sig.broker_asset,
                    asset_source=sig.asset_source,
                    direction=sig.direction,
                    expiry_sec=sig.expiry_sec,
                    stake=sig.stake,
                    ttl_sec=cfg.confirm_ttl_sec,
                    latency_ms=latency_ms,
                )
                print(
                    f"[WAIT_CONFIRM] {sig.fuente} | {sig.broker_asset} ({sig.asset_source}) "
                    f"{sig.direction.upper()} {sig.expiry_sec}s esperando 'Go' (TTL {cfg.confirm_ttl_sec}s)"
                )
                return

            if cfg.scheduled_wait and sig.scheduled_entry_utc:
                entry_dt = datetime.fromisoformat(sig.scheduled_entry_utc)
                now_utc = datetime.now(timezone.utc)
                delay_sec = (entry_dt - now_utc).total_seconds() - cfg.scheduled_lead_sec
                if delay_sec < -cfg.scheduled_late_tolerance_sec:
                    log_event(
                        cfg.log_path,
                        "scheduled_skip",
                        fuente=sig.fuente,
                        chat_id=sig.chat_id,
                        message_id=sig.message_id,
                        asset=sig.asset,
                        broker_asset=sig.broker_asset,
                        direction=sig.direction,
                        scheduled_entry_utc=sig.scheduled_entry_utc,
                        reason="scheduled_expired",
                        delay_sec=round(delay_sec, 1),
                    )
                    print(
                        f"[SCHED_SKIP] {sig.fuente} {sig.broker_asset} expirada "
                        f"({round(delay_sec, 1)}s)"
                    )
                    return
                if delay_sec > cfg.scheduled_max_wait_sec:
                    log_event(
                        cfg.log_path,
                        "scheduled_skip",
                        fuente=sig.fuente,
                        chat_id=sig.chat_id,
                        message_id=sig.message_id,
                        asset=sig.asset,
                        broker_asset=sig.broker_asset,
                        direction=sig.direction,
                        scheduled_entry_utc=sig.scheduled_entry_utc,
                        reason="scheduled_too_far",
                        delay_sec=round(delay_sec, 1),
                    )
                    print(
                        f"[SCHED_SKIP] {sig.fuente} {sig.broker_asset} muy lejos "
                        f"({round(delay_sec, 1)}s > {cfg.scheduled_max_wait_sec}s)"
                    )
                    return
                if delay_sec > 0.5:
                    sched_key = (sig.fuente, sig.asset, sig.direction, sig.scheduled_entry_utc)
                    if sched_key in scheduled_keys:
                        log_event(
                            cfg.log_path,
                            "scheduled_skip",
                            fuente=sig.fuente,
                            chat_id=sig.chat_id,
                            message_id=sig.message_id,
                            asset=sig.asset,
                            broker_asset=sig.broker_asset,
                            direction=sig.direction,
                            scheduled_entry_utc=sig.scheduled_entry_utc,
                            reason="scheduled_duplicate",
                        )
                        return
                    scheduled_keys.add(sched_key)
                    log_event(
                        cfg.log_path,
                        "scheduled_wait",
                        fuente=sig.fuente,
                        chat_id=sig.chat_id,
                        message_id=sig.message_id,
                        asset=sig.asset,
                        broker_asset=sig.broker_asset,
                        asset_source=sig.asset_source,
                        direction=sig.direction,
                        expiry_sec=sig.expiry_sec,
                        stake=sig.stake,
                        scheduled_entry_utc=sig.scheduled_entry_utc,
                        wait_sec=round(delay_sec, 1),
                        latency_ms=latency_ms,
                    )
                    print(
                        f"[SCHEDULED] {sig.fuente} | {sig.broker_asset} {sig.direction.upper()} "
                        f"{sig.expiry_sec}s en {round(delay_sec, 1)}s ({sig.scheduled_entry_utc})"
                    )
                    task = asyncio.create_task(
                        _run_scheduled(delay_sec, sched_key, sig, msg_dt, msg_ts, latency_ms)
                    )
                    background_tasks.add(task)
                    task.add_done_callback(background_tasks.discard)
                    return

        await _execute_signal(sig, msg_dt, msg_ts, latency_ms)

    print(f"[LISTO] Escuchando {len(targets)} canal(es). Log: {cfg.log_path}")
    try:
        await tg_client.run_until_disconnected()
    finally:
        for task in list(background_tasks):
            task.cancel()
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        await tg_client.disconnect()
        if broker is not None:
            await broker.close()


# ------------------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bot de opciones binarias: Telegram -> parser -> Quotex DEMO"
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Ruta opcional a un archivo .env (por defecto busca .env.binarias o .env).",
    )
    parser.add_argument(
        "--test-parse",
        default=None,
        metavar="TEXTO",
        help="Prueba el parser de senales sin conectar a Telegram ni Quotex.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    load_env_file(args.env_file)

    if args.test_parse is not None:
        cfg = load_config(require_telegram=False, require_quotex=False)
        res = parse_signal_detailed(
            args.test_parse,
            fuente="TEST",
            default_stake=cfg.stake,
            stake_max=cfg.stake_max,
            require_expiry=cfg.require_expiry,
            default_expiry_sec=cfg.default_expiry_sec,
            force_otc=cfg.force_otc,
        )
        if res.signal is None:
            print(
                json.dumps(
                    {"ok": False, "reason": res.reason, "partial": res.partial},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        print(json.dumps(asdict(res.signal), ensure_ascii=False, indent=2))
        return 0

    cfg = load_config(require_telegram=True, require_quotex=True)
    try:
        asyncio.run(run_bot(cfg))
    except KeyboardInterrupt:
        print("\n[SALIDA] Bot detenido por el usuario.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
