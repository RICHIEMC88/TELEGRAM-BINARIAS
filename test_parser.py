#!/usr/bin/env python3
"""Pruebas unitarias aisladas del parser y guardrails (sin red)."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import unittest

from bot_binarias_quotex import (
    Config,
    PocketOptionDemo,
    QuotexDemo,
    SignalGuard,
    is_confirm_trigger,
    parse_asset,
    parse_direction,
    parse_expiry,
    parse_scheduled_entry_utc,
    parse_signal_detailed,
    parse_stake,
    to_quotex_asset,
)


class TestSignalParser(unittest.TestCase):
    def test_knowhow_examples(self):
        cases = [
            ("EURUSD CALL 5 minutes", "EURUSD", "EURUSD_otc", "call", 300, 2.0),
            (
                "Pair: GBPUSD_otc | Direction: PUT | Expiry: 1 minute",
                "GBPUSD_otc",
                "GBPUSD_otc",
                "put",
                60,
                2.0,
            ),
            ("XAUUSD UP, 30 seconds", "XAUUSD", "XAUUSD_otc", "call", 30, 2.0),
            ("AUDUSD_otc ▼ M1", "AUDUSD_otc", "AUDUSD_otc", "put", 60, 2.0),
            ("EURUSD BUY NOW stake $3 expiry 2 min", "EURUSD", "EURUSD_otc", "call", 120, 3.0),
            ("EURJPY ▼ 1m", "EURJPY", "EURJPY_otc", "put", 60, 2.0),
            ("USDJPY SELL stake $3 2 minutes", "USDJPY", "USDJPY_otc", "put", 120, 3.0),
            ("Pair: AUDUSD | Direction: CALL | Expiry: 30 seconds", "AUDUSD", "AUDUSD_otc", "call", 30, 2.0),
            ("XAUUSD UP, M5", "XAUUSD", "XAUUSD_otc", "call", 300, 2.0),
            ("EURUSD 1-min arriba", "EURUSD", "EURUSD_otc", "call", 60, 2.0),
        ]
        for text, asset, broker_asset, direction, expiry, stake in cases:
            with self.subTest(text=text):
                res = parse_signal_detailed(
                    text,
                    default_stake=2.0,
                    stake_max=5.0,
                    require_expiry=True,
                    default_expiry_sec=0,
                    force_otc=True,
                )
                self.assertIsNotNone(res.signal, msg=f"No parseo '{text}': {res.reason}")
                sig = res.signal
                self.assertEqual(sig.asset, asset)
                self.assertEqual(sig.broker_asset, broker_asset)
                self.assertEqual(sig.direction, direction)
                self.assertEqual(sig.expiry_sec, expiry)
                self.assertEqual(sig.stake, stake)

    def test_missing_expiry_ignored_when_required(self):
        res = parse_signal_detailed(
            "EURUSD CALL",
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNone(res.signal)
        self.assertEqual(res.reason, "no_expiry")

    def test_missing_expiry_uses_default_when_configured(self):
        res = parse_signal_detailed(
            "EURUSD CALL",
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=300,
            force_otc=True,
        )
        self.assertIsNotNone(res.signal)
        self.assertEqual(res.signal.expiry_sec, 300)
        self.assertFalse(res.signal.expiry_from_signal)

    def test_ambiguous_direction_ignored(self):
        res = parse_signal_detailed(
            "EURUSD CALL or PUT 5 minutes",
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNone(res.signal)
        self.assertEqual(res.reason, "ambiguous_direction")

    def test_labeled_direction_priority(self):
        text = "🟢 Signal Ready\nPair: EUR/USD\nDirection: PUT\nExpiry: 5 minutes"
        res = parse_signal_detailed(
            text,
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNotNone(res.signal)
        self.assertEqual(res.signal.asset, "EURUSD")
        self.assertEqual(res.signal.direction, "put")
        self.assertEqual(res.signal.expiry_sec, 300)

    def test_stake_clamped_to_max(self):
        res = parse_signal_detailed(
            "EURUSD CALL 5 minutes stake $25",
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNotNone(res.signal)
        self.assertEqual(res.signal.stake, 5.0)
        self.assertEqual(res.signal.original_stake, 25.0)
        self.assertTrue(res.signal.stake_clamped)

    def test_gold_and_crypto_otc_rules(self):
        self.assertEqual(parse_asset("GOLD BUY M5"), "XAUUSD")
        self.assertEqual(to_quotex_asset("XAUUSD", force_otc=True), "XAUUSD_otc")
        self.assertEqual(to_quotex_asset("XAUUSD", force_otc=False), "XAUUSD")
        self.assertEqual(to_quotex_asset("USDCHF", force_otc=True), "USDCHF_otc")
        self.assertEqual(to_quotex_asset("USDCAD", force_otc=True), "USDCAD_otc")
        self.assertEqual(to_quotex_asset("BTCUSD", force_otc=True), "BTCUSD")
        self.assertEqual(to_quotex_asset("ETHUSD", force_otc=True), "ETHUSD")
        self.assertEqual(to_quotex_asset("GBPUSD_OTC", force_otc=False), "GBPUSD_otc")

    def test_expiry_label_priority_and_clock_time_safety(self):
        self.assertEqual(parse_expiry("Time: 14:35 | Duration: 2 minutes"), 120)
        self.assertEqual(parse_expiry("EURUSD M15 Expiry: 5 minutes"), 300)
        self.assertEqual(parse_expiry("EURUSD CALL 01:30"), None)
        self.assertEqual(parse_expiry("EURUSD CALL Expiry: 01:30"), 90)

    def test_noise_words_not_parsed_as_assets(self):
        self.assertIsNone(parse_asset("SIGNAL EXPIRY MINUTE SECOND MARKET CLOSED"))
        self.assertIsNone(parse_direction("EURUSD 5 minutes"))
        self.assertEqual(parse_stake("Monto: $4.50"), 4.5)

    def test_guard_dedupe_and_cooldown(self):
        guard = SignalGuard(cooldown_sec=15)
        self.assertFalse(guard.seen_before(-1001, 10))
        self.assertTrue(guard.seen_before(-1001, 10))
        self.assertIsNone(guard.check_cooldown("BIN1", "EURUSD", "call"))
        guard.mark_opened("BIN1", "EURUSD", "call")
        self.assertIsNotNone(guard.check_cooldown("BIN1", "EURUSD", "call"))
        self.assertIsNone(guard.check_cooldown("BIN1", "EURUSD", "put"))
        self.assertIsNone(guard.check_cooldown("BIN2", "EURUSD", "call"))

    def test_binary_options_signal_wait_confirm_and_go(self):
        text = "AUD USD ⬇️ 5 MIN WAIT CONFIRM"
        res = parse_signal_detailed(
            text,
            fuente="BIN1",
            chat_id=-1001396201652,
            message_id=42,
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNotNone(res.signal)
        sig = res.signal
        self.assertEqual(sig.asset, "AUDUSD")
        self.assertEqual(sig.broker_asset, "AUDUSD_otc")
        self.assertEqual(sig.direction, "put")
        self.assertEqual(sig.expiry_sec, 300)
        self.assertTrue(sig.needs_confirm)

        self.assertTrue(is_confirm_trigger("Go"))
        self.assertTrue(is_confirm_trigger("GO!"))
        self.assertTrue(is_confirm_trigger("ENTER"))
        self.assertFalse(is_confirm_trigger("We will start soon! After 30 mint"))
        self.assertFalse(is_confirm_trigger("WIN OPTION"))

        guard = SignalGuard(cooldown_sec=15, confirm_ttl_sec=180)
        guard.store_pending(-1001396201652, sig)
        popped = guard.pop_pending(-1001396201652)
        self.assertIsNotNone(popped)
        self.assertEqual(popped.broker_asset, "AUDUSD_otc")
        self.assertIsNone(guard.pop_pending(-1001396201652))

    def test_result_and_promo_ignored(self):
        for msg in (
            "WIN OPTION",
            "AUD USD ⬇️ 5 MIN WAIT CONFIRM\nWIN OPTION",
            "Hello Traders! SIGNAL\nWe will start soon! After 30 mint",
            "¡Victoria con Martingala 2! 💙",
            "Ganada con Martingala 2! 💙",
        ):
            with self.subTest(msg=msg):
                res = parse_signal_detailed(msg, require_expiry=True, default_expiry_sec=0)
                self.assertIsNone(res.signal)

    def test_bruno_trader_signals(self):
        msg1 = (
            "💙 Bruno Trader - Señales Gratis 💙\n\n"
            "• USDSAR-OTC BAJA 🔴\n"
            "• 02:47 [M1] UTC-03\n\n"
            "• ¡Máximo 2 martingalas!\n\n"
            "💻 ¿No sabes operar? Haz clic aquí\n"
            "👉 Haz clic aquí para abrir el Broker"
        )
        msg2 = (
            "💙 Bruno Trader - Señales Gratis 💙\n\n"
            "• GBPCHF-OTC BAJA 🔴\n"
            "• 02:56 [M1] UTC-03\n\n"
            "• ¡Máximo 2 martingalas!"
        )
        for text, expected_asset in ((msg1, "USDSAR_otc"), (msg2, "GBPCHF_otc")):
            with self.subTest(expected_asset=expected_asset):
                res = parse_signal_detailed(
                    text,
                    fuente="BIN2",
                    chat_id=-1002030196886,
                    default_stake=2.0,
                    stake_max=5.0,
                    require_expiry=True,
                    default_expiry_sec=0,
                    force_otc=True,
                )
                self.assertIsNotNone(res.signal, msg=f"No parseo {expected_asset}: {res.reason}")
                sig = res.signal
                self.assertEqual(sig.asset, expected_asset)
                self.assertEqual(sig.broker_asset, expected_asset)
                self.assertEqual(sig.direction, "put")
                self.assertEqual(sig.expiry_sec, 60)
                self.assertFalse(sig.needs_confirm)

    def test_top_binary_signals_ocr_flow(self):
        caption = (
            "⬇️SELL\n"
            "⏱EXPIRY TIME 5 MINUTES\n"
            "🔄WAIT FOR MY GO\n\n"
            "All Copyright © Reserved.."
        )
        # Sin OCR: falta activo (pero si detecta direccion para disparar OCR)
        res_no_ocr = parse_signal_detailed(
            caption,
            fuente="BIN3",
            chat_id=-1001442002876,
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNone(res_no_ocr.signal)
        self.assertEqual(res_no_ocr.reason, "no_asset")
        self.assertEqual(parse_direction(caption), "put")

        # Con activo extraido por OCR desde el banner 'EUR/CAD'
        res_ocr = parse_signal_detailed(
            f"EURCAD\n{caption}",
            fuente="BIN3",
            chat_id=-1001442002876,
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNotNone(res_ocr.signal)
        sig = res_ocr.signal
        self.assertEqual(sig.asset, "EURCAD")
        self.assertEqual(sig.broker_asset, "EURCAD_otc")
        self.assertEqual(sig.direction, "put")
        self.assertEqual(sig.expiry_sec, 300)
        self.assertTrue(sig.needs_confirm)
        self.assertTrue(is_confirm_trigger("GO"))

        # Mensaje de resultado debe ignorarse
        self.assertIsNone(parse_signal_detailed("ITM ( WIN ) ✅✅✅").signal)

    def test_signal_ai_americas(self):
        msg = (
            "🎯 SEÑAL GRATUITA\n\n"
            "📊 Par: USD/JPY\n"
            "📈 Dirección: ⬇️ ABAJO (VENTA)\n"
            "💪 Fuerza de tendencia: 100%\n"
            "🎯 Precisión estimada: 96%\n"
            "⏱ Expiración: 3 min.\n\n"
            "⚡ Entra ahora, la señal es válida por pocos minutos."
        )
        res = parse_signal_detailed(
            msg,
            fuente="BIN4_SIGAI",
            chat_id=8084146742,
            default_stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
        )
        self.assertIsNotNone(res.signal, msg=f"No parseo Signal AI: {res.reason}")
        sig = res.signal
        self.assertEqual(sig.asset, "USDJPY")
        self.assertEqual(sig.broker_asset, "USDJPY_otc")
        self.assertEqual(sig.direction, "put")
        self.assertEqual(sig.expiry_sec, 180)
        self.assertFalse(sig.needs_confirm)

        # Pre-alerta y promo deben ignorarse
        for noise in (
            "🤖 La IA está analizando el mercado\nTu señal gratuita llega en 10 minutos.\n¡Prepara tu cuenta para no perderla!",
            "🌙 La sesión de la noche está en marcha\nHoy todavía puedes cerrar el día en positivo. Es tu turno 🚀",
        ):
            with self.subTest(noise=noise):
                self.assertIsNone(parse_signal_detailed(noise, require_expiry=True, default_expiry_sec=0).signal)

    def test_senales_trader_magico(self):
        msg1 = (
            "USD/CHF;17:10;PUT 🟥\n\n"
            "🕐HORA: 17:15\n\n"
            "1.º GALE —HORA: 17:20\n"
            "2.º GALE —>HORA: 17:25\n\n"
            "📲 Haz clic para abrir el broker\n"
            "💡 ¿Aún no sabes cómo operar? HAZ CLIC AQUÍ"
        )
        msg2 = (
            "USD/PHP;17:25;PUT 🟥\n\n"
            "🕐HORA: 17:30\n\n"
            "1.º GALE —HORA: 17:35\n"
            "2.º GALE —>HORA: 17:40"
        )
        for text, expected_asset in ((msg1, "USDCHF"), (msg2, "USDPHP")):
            with self.subTest(expected_asset=expected_asset):
                res = parse_signal_detailed(
                    text,
                    fuente="BIN5_MAGICO",
                    chat_id=-1001803023509,
                    default_stake=2.0,
                    stake_max=5.0,
                    require_expiry=True,
                    default_expiry_sec=0,
                    force_otc=True,
                )
                self.assertIsNotNone(res.signal, msg=f"No parseo {expected_asset}: {res.reason}")
                sig = res.signal
                self.assertEqual(sig.asset, expected_asset)
                self.assertEqual(sig.broker_asset, f"{expected_asset}_otc")
                self.assertEqual(sig.direction, "put")
                self.assertEqual(sig.expiry_sec, 300)
                self.assertFalse(sig.needs_confirm)

        # Resultado WIN EN GALE debe ignorarse
        self.assertIsNone(parse_signal_detailed("WIN EN GALE ✅").signal)

    def test_dream_senales(self):
        msg1 = (
            "🌍 Zona horaria: UTC -3\n"
            "⌛ 5 minutos hasta expiración\n"
            "AUD/JPY (OTC) 19:15 ARRIBA 🟢\n\n"
            "⏰ HORA LÍMITE 19:20\n\n"
            "1º GALE 👉 HORA LÍMITE 19:25\n"
            "2º GALE 👉 HORA LÍMITE 19:30"
        )
        msg2 = (
            "🌍 Zona horaria: UTC -3\n"
            "⌛ 5 minutos hasta expiración\n"
            "AUD/CAD (OTC) 19:30 ARRIBA 🟢\n\n"
            "⏰ HORA LÍMITE 19:35\n\n"
            "1º GALE 👉 HORA LÍMITE 19:40\n"
            "2º GALE 👉 HORA LÍMITE 19:45"
        )
        for text, expected_asset in ((msg1, "AUDJPY_otc"), (msg2, "AUDCAD_otc")):
            with self.subTest(expected_asset=expected_asset):
                res = parse_signal_detailed(
                    text,
                    fuente="BIN6_DREAM",
                    chat_id=-1001723712580,
                    default_stake=2.0,
                    stake_max=5.0,
                    require_expiry=True,
                    default_expiry_sec=0,
                    force_otc=True,
                )
                self.assertIsNotNone(res.signal, msg=f"No parseo {expected_asset}: {res.reason}")
                sig = res.signal
                self.assertEqual(sig.asset, expected_asset)
                self.assertEqual(sig.broker_asset, expected_asset)
                self.assertEqual(sig.direction, "call")
                self.assertEqual(sig.expiry_sec, 300)
                self.assertFalse(sig.needs_confirm)

        for noise in (
            "✅ WIN ✅ - Victoria directa.",
            "✅ WIN ✅ - Victoria en Martingale 1.",
        ):
            with self.subTest(noise=noise):
                self.assertIsNone(parse_signal_detailed(noise, require_expiry=True, default_expiry_sec=0).signal)

    def test_scheduled_entry_utc_parsing(self):
        # Bruno: posted 02:44 UTC-3 = 05:44 UTC -> entry 02:47 UTC-3 = 05:47 UTC
        ref_bruno = datetime(2026, 12, 31, 5, 44, 0, tzinfo=timezone.utc)
        dt_bruno = parse_scheduled_entry_utc(
            "• USDSAR-OTC BAJA 🔴\n• 02:47 [M1] UTC-03\n• ¡Máximo 2 martingalas!",
            reference_utc=ref_bruno,
        )
        self.assertEqual(dt_bruno, datetime(2026, 12, 31, 5, 47, 0, tzinfo=timezone.utc))

        # Magico: posted 17:08 UTC-3 = 20:08 UTC (no explicit UTC text) -> uses default -3 -> 17:10 UTC-3 = 20:10 UTC
        ref_magico = datetime(2026, 12, 30, 20, 8, 0, tzinfo=timezone.utc)
        dt_magico = parse_scheduled_entry_utc(
            "USD/CHF;17:10;PUT 🟥\n🕐HORA: 17:15\n1.º GALE —HORA: 17:20\n2.º GALE —>HORA: 17:25",
            reference_utc=ref_magico,
            default_tz_offset_hours=-3.0,
        )
        self.assertEqual(dt_magico, datetime(2026, 12, 30, 20, 10, 0, tzinfo=timezone.utc))

        # Dream: posted 19:12 UTC-3 = 22:12 UTC -> entry 19:15 UTC-3 = 22:15 UTC
        ref_dream = datetime(2026, 12, 30, 22, 12, 0, tzinfo=timezone.utc)
        dt_dream = parse_scheduled_entry_utc(
            "🌍 Zona horaria: UTC -3\n⌛ 5 minutos hasta expiración\nAUD/JPY (OTC) 19:15 ARRIBA 🟢\n⏰ HORA LÍMITE 19:20",
            reference_utc=ref_dream,
        )
        self.assertEqual(dt_dream, datetime(2026, 12, 30, 22, 15, 0, tzinfo=timezone.utc))

        # Cruce de medianoche: mensaje 23:58 UTC-3 (02:58 UTC) -> entrada 00:02 UTC-3 (03:02 UTC)
        ref_mid = datetime(2026, 12, 31, 2, 58, 0, tzinfo=timezone.utc)
        dt_mid = parse_scheduled_entry_utc(
            "• EURUSD-OTC BAJA\n• 00:02 [M1] UTC-03",
            reference_utc=ref_mid,
        )
        self.assertEqual(dt_mid, datetime(2026, 12, 31, 3, 2, 0, tzinfo=timezone.utc))

        # Canales inmediatos o WAIT CONFIRM no deben programarse
        self.assertIsNone(parse_scheduled_entry_utc("EURUSD CALL 5 minutes", reference_utc=ref_bruno))
        self.assertIsNone(
            parse_scheduled_entry_utc(
                "Par: USD/JPY\nDirección: ABAJO\nExpiración: 3 min.",
                reference_utc=ref_bruno,
            )
        )
        self.assertIsNone(parse_scheduled_entry_utc("EURUSD CALL Expiry: 01:30", reference_utc=ref_bruno))

    def test_quotex_buy_lock_serializes_concurrent_orders(self):
        events_order: list[str] = []

        class SlowFakeClient:
            def __init__(self):
                self.in_flight = 0
                self.max_in_flight = 0

            def get_payout_by_asset(self, asset):
                return 85

            async def buy(self, amount, asset, direction, duration):
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
                events_order.append(f"start:{asset}")
                await asyncio.sleep(0.03)
                events_order.append(f"end:{asset}")
                self.in_flight -= 1
                return (True, {"id": f"id-{asset}"})

        cfg = Config(
            tg_api_id=0,
            tg_api_hash="",
            tg_bin_session="",
            listen_chats=[],
            chat_labels={},
            report_chat_id="",
            quotex_email="demo@example.com",
            quotex_password="x",
            quotex_host="qxbroker.com",
            quotex_lang="es",
            mode="demo",
            dry_run=False,
            stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=True,
            cooldown_sec=15,
            log_path=Path("datos/tmp.jsonl"),
            log_skips=True,
            result_buffer_sec=5,
            confirm_ttl_sec=180,
            enable_ocr=False,
            scheduled_wait=True,
            scheduled_max_wait_sec=900,
            scheduled_late_tolerance_sec=15,
            scheduled_lead_sec=0.0,
            default_utc_offset_hours=-3.0,
        )

        async def run():
            qx = QuotexDemo(cfg)
            fake = SlowFakeClient()
            qx.client = fake
            qx.connected = True
            sig1 = parse_signal_detailed("EURUSD CALL 1 minute", fuente="BIN1").signal
            sig2 = parse_signal_detailed("GBPUSD PUT 1 minute", fuente="BIN2").signal
            r1, r2 = await asyncio.gather(qx.buy(sig1), qx.buy(sig2))
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertEqual(fake.max_in_flight, 1)
            self.assertEqual(len(events_order), 4)
            # Primer buy debe terminar antes de que arranque el segundo
            self.assertTrue(events_order[0].startswith("start:"))
            self.assertTrue(events_order[1].startswith("end:"))

        asyncio.run(run())

    def test_pocketoption_demo_adapter(self):
        class FakeTrade:
            def __init__(self, result, profit):
                self.result = result
                self.profit = profit
                self.is_win = result == "win"
                self.is_loss = result == "loss"
                self.is_draw = result == "draw"

        class FakePOClient:
            def __init__(self, demo=True):
                self._demo = demo
                self.calls = []

            def is_demo(self):
                return self._demo

            async def payout(self, asset, timeout=5):
                return 88

            async def buy(self, asset, amount, time, check_win=False):
                self.calls.append(("buy", asset, amount, time))
                return ("po-call-1", {"id": "po-call-1"})

            async def sell(self, asset, amount, time, check_win=False):
                self.calls.append(("sell", asset, amount, time))
                return ("po-put-1", {"id": "po-put-1"})

            async def check_win(self, trade_id, timeout_seconds=None):
                return FakeTrade("win", 1.76)

        cfg = Config(
            tg_api_id=0,
            tg_api_hash="",
            tg_bin_session="",
            listen_chats=[],
            chat_labels={},
            report_chat_id="",
            quotex_email="",
            quotex_password="",
            quotex_host="qxbroker.com",
            quotex_lang="es",
            mode="demo",
            dry_run=False,
            stake=2.0,
            stake_max=5.0,
            require_expiry=True,
            default_expiry_sec=0,
            force_otc=False,
            cooldown_sec=15,
            log_path=Path("datos/tmp.jsonl"),
            log_skips=True,
            result_buffer_sec=5,
            confirm_ttl_sec=180,
            enable_ocr=False,
            scheduled_wait=True,
            scheduled_max_wait_sec=900,
            scheduled_late_tolerance_sec=15,
            scheduled_lead_sec=0.0,
            default_utc_offset_hours=-3.0,
            broker="pocketoption",
            po_ssid="",
        )

        async def run():
            po = PocketOptionDemo(cfg)
            po.client = FakePOClient(demo=True)
            po.connected = True

            sig_call = parse_signal_detailed("EURCAD CALL 5 minutes", force_otc=False).signal
            sig_put = parse_signal_detailed("USDJPY PUT 3 minutes", force_otc=False).signal
            r_call = await po.buy(sig_call)
            r_put = await po.buy(sig_put)
            self.assertTrue(r_call["ok"] and r_call["order_id"] == "po-call-1")
            self.assertEqual(r_call["payout_est"], 88.0)
            self.assertTrue(r_put["ok"] and r_put["order_id"] == "po-put-1")
            self.assertEqual(po.client.calls[0], ("buy", "EURCAD", 2.0, 300))
            self.assertEqual(po.client.calls[1], ("sell", "USDJPY", 2.0, 180))

            res = await po.check_result("po-call-1", 300)
            self.assertEqual(res["outcome"], "win")
            self.assertEqual(res["profit"], 1.76)

            # Bloqueo duro si la sesion no es DEMO
            po.client = FakePOClient(demo=False)
            r_blocked = await po.buy(sig_call)
            self.assertFalse(r_blocked["ok"])
            self.assertEqual(r_blocked["error"], "real_account_blocked")

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
