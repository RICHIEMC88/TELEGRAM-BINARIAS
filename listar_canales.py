#!/usr/bin/env python3
"""Lista los IDs (-100...), @usuarios y nombres de los canales/grupos de tu cuenta Telegram."""

from __future__ import annotations

import asyncio
import os

from bot_binarias_quotex import load_env_file


async def main() -> None:
    load_env_file()
    api_id_raw = os.getenv("TG_API_ID", "").strip()
    api_hash = os.getenv("TG_API_HASH", "").strip()
    session_str = os.getenv("TG_BIN_SESSION", "").strip()

    if not api_id_raw.isdigit() or not api_hash or not session_str:
        raise SystemExit(
            "Configura TG_API_ID, TG_API_HASH y TG_BIN_SESSION en .env.binarias "
            "o en variables de entorno antes de ejecutar este script."
        )

    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_str), int(api_id_raw), api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise SystemExit("TG_BIN_SESSION no esta autorizada o expiro.")

    print(f"{'ID':<18} {'USERNAME':<26} NOMBRE")
    print("-" * 78)
    async for d in client.iter_dialogs():
        username = getattr(d.entity, "username", "") or ""
        if username:
            username = f"@{username}"
        print(f"{str(d.id):<18} {username:<26} {d.name}")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
