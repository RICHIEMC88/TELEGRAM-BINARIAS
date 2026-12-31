#!/usr/bin/env python3
"""Genera una StringSession NUEVA de Telegram (TG_BIN_SESSION) de forma interactiva.

IMPORTANTE:
  - Usa una sesion SEPARADA del bot de Damaris / Deriv.
  - Nunca compartas la cadena resultante por chat, GitHub ni capturas.
"""

from __future__ import annotations

import os


def main() -> int:
    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        print("Falta telethon. Instala primero con: pip install telethon")
        return 1

    default_id = os.getenv("TG_API_ID", "").strip()
    default_hash = os.getenv("TG_API_HASH", "").strip()

    prompt_id = f"TG_API_ID [{default_id}]: " if default_id else "TG_API_ID: "
    api_id_raw = input(prompt_id).strip() or default_id
    if not api_id_raw.isdigit():
        print("ERROR: TG_API_ID debe ser numerico.")
        return 1

    prompt_hash = "TG_API_HASH [Enter para usar el del entorno]: " if default_hash else "TG_API_HASH: "
    api_hash = input(prompt_hash).strip() or default_hash
    if not api_hash:
        print("ERROR: TG_API_HASH es obligatorio.")
        return 1

    print("\nIniciando login de Telegram (te pedira telefono +52..., codigo y 2FA si tienes)...")
    client = TelegramClient(StringSession(), int(api_id_raw), api_hash)
    client.start()
    session_str = client.session.save()
    client.disconnect()

    print("\n========================================================================")
    print("COPIA ESTA CADENA EN TG_BIN_SESSION DENTRO DE TU .env.binarias LOCAL:")
    print("(NO la compartas por chat, capturas ni GitHub)")
    print("========================================================================")
    print(session_str)
    print("========================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
