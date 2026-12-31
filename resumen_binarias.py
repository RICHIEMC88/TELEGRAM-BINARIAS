#!/usr/bin/env python3
"""Resumen de metricas por fuente a partir del log JSONL datos/binarias_quotex.jsonl."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def _new_bucket() -> dict[str, Any]:
    return {
        "dry_open": 0,
        "opened": 0,
        "wait_confirm": 0,
        "scheduled_wait": 0,
        "scheduled_skip": 0,
        "cooldown_skip": 0,
        "parse_skip": 0,
        "buy_error": 0,
        "wins": 0,
        "losses": 0,
        "draws": 0,
        "sin_resultado": 0,
        "pnl": 0.0,
        "staked_closed": 0.0,
        "win_payout_ratios": [],
        "latencies_ms": [],
        "results_seq": [],
        "skip_reasons": Counter(),
        "errors_by_asset": Counter(),
    }


def _max_loss_streak(seq: list[str]) -> int:
    best = 0
    cur = 0
    for outcome in seq:
        if outcome == "loss":
            cur += 1
            best = max(best, cur)
        elif outcome in ("win", "draw"):
            cur = 0
    return best


def summarize(log_path: Path) -> dict[str, dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    if not log_path.is_file():
        raise SystemExit(f"No existe el archivo de log: {log_path}")

    with log_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            etype = ev.get("event")
            fuente = ev.get("fuente") or "SIN_FUENTE"
            if etype in ("quotex_connected", "quotex_connect_error", "po_connected", "po_connect_error"):
                continue

            b = buckets[fuente]
            lat = ev.get("latency_ms")
            if isinstance(lat, (int, float)) and etype in ("dry_open", "opened"):
                b["latencies_ms"].append(float(lat))

            if etype == "dry_open":
                b["dry_open"] += 1
            elif etype == "opened":
                b["opened"] += 1
            elif etype == "wait_confirm":
                b["wait_confirm"] += 1
            elif etype == "scheduled_wait":
                b["scheduled_wait"] += 1
            elif etype == "scheduled_skip":
                b["scheduled_skip"] += 1
            elif etype == "cooldown_skip":
                b["cooldown_skip"] += 1
            elif etype == "parse_skip":
                b["parse_skip"] += 1
                reason = ev.get("reason") or "unknown"
                b["skip_reasons"][reason] += 1
            elif etype == "buy_error":
                b["buy_error"] += 1
                asset = ev.get("broker_asset") or ev.get("asset") or "?"
                b["errors_by_asset"][asset] += 1
            elif etype == "result":
                outcome = (ev.get("outcome") or "sin_resultado").lower()
                stake = float(ev.get("stake") or 0.0)
                profit = ev.get("profit")
                b["results_seq"].append(outcome)
                if outcome == "win":
                    b["wins"] += 1
                    if isinstance(profit, (int, float)):
                        b["pnl"] += float(profit)
                        if stake > 0:
                            b["staked_closed"] += stake
                            b["win_payout_ratios"].append(float(profit) / stake)
                elif outcome == "loss":
                    b["losses"] += 1
                    if isinstance(profit, (int, float)):
                        b["pnl"] += float(profit)
                    elif stake > 0:
                        b["pnl"] -= stake
                    if stake > 0:
                        b["staked_closed"] += stake
                elif outcome == "draw":
                    b["draws"] += 1
                else:
                    b["sin_resultado"] += 1

    return dict(buckets)


def print_report(buckets: dict[str, dict[str, Any]]) -> None:
    if not buckets:
        print("No hay eventos de senales todavia.")
        return

    for fuente in sorted(buckets.keys()):
        b = buckets[fuente]
        parsed = b["dry_open"] + b["opened"] + b["cooldown_skip"] + b["buy_error"]
        received = parsed + b["parse_skip"]
        parse_rate = (parsed / received * 100.0) if received else 0.0
        decided = b["wins"] + b["losses"]
        win_rate = (b["wins"] / decided * 100.0) if decided else 0.0
        pnl_per_100 = (b["pnl"] / b["staked_closed"] * 100.0) if b["staked_closed"] > 0 else 0.0
        avg_payout = (
            sum(b["win_payout_ratios"]) / len(b["win_payout_ratios"])
            if b["win_payout_ratios"]
            else None
        )
        breakeven = (1.0 / (1.0 + avg_payout) * 100.0) if avg_payout and avg_payout > 0 else None
        avg_lat = (
            sum(b["latencies_ms"]) / len(b["latencies_ms"])
            if b["latencies_ms"]
            else None
        )
        worst_streak = _max_loss_streak(b["results_seq"])

        print(f"\n=== Fuente: {fuente} ===")
        print(f"  Recibidas:        {received} | Parseadas: {parsed} ({parse_rate:.1f}%)")
        print(
            f"  DRY_OPEN:         {b['dry_open']} | Abiertas demo: {b['opened']} | "
            f"Wait confirm: {b['wait_confirm']} | Cooldown skips: {b['cooldown_skip']}"
        )
        if b["scheduled_wait"] or b["scheduled_skip"]:
            print(
                f"  Programadas:      {b['scheduled_wait']} en espera | "
                f"{b['scheduled_skip']} omitidas"
            )
        print(f"  Resultados:       {b['wins']} W / {b['losses']} L / {b['draws']} D / {b['sin_resultado']} sin_resultado")
        print(f"  Acierto:          {win_rate:.1f}% (peor racha perdedora: {worst_streak})")
        print(f"  P&L demo:         ${b['pnl']:.2f} (por $100 invertidos: ${pnl_per_100:.2f})")
        if avg_payout is not None and breakeven is not None:
            print(f"  Payout medio:     {avg_payout * 100:.1f}% | Breakeven requerido: {breakeven:.1f}%")
        if avg_lat is not None:
            print(f"  Latencia media:   {avg_lat:.0f} ms")
        if b["buy_error"]:
            print(f"  Errores apertura: {b['buy_error']} -> {dict(b['errors_by_asset'])}")
        if b["parse_skip"]:
            print(f"  Parse skips:      {b['parse_skip']} -> {dict(b['skip_reasons'])}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Calcula metricas por fuente desde el log JSONL.")
    parser.add_argument("--log", default="datos/binarias_quotex.jsonl", help="Ruta al archivo JSONL.")
    args = parser.parse_args()
    buckets = summarize(Path(args.log))
    print_report(buckets)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
