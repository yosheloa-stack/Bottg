"""Handler /liberar — liga/desliga a Hublike API no bot (só dono)."""
from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.config import Config
from app.database import Database
from app.owner_auth import resolve_owner_id
from app.services.hublike import HublikeApi

router = Router(name="hublike")
logger = logging.getLogger(__name__)


@router.message(Command("liberar"))
async def cmd_liberar(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
    hublike_api: HublikeApi,
) -> None:
    if not message.from_user:
        return

    owner_id = await resolve_owner_id(message, message.bot, config)
    if owner_id is None:
        await message.reply("🔒 Esse comando é só do dono.")
        return

    if not hublike_api.configured:
        await message.reply(
            "⚠️ Hublike não configurada.\n"
            "Use <code>/setkey hublike URL</code> pra definir a URL."
        )
        return

    was_enabled = hublike_api.enabled
    now_enabled = not was_enabled
    hublike_api.enabled = now_enabled
    await db.set_owner_setting("HUBLIKE_ENABLED", "1" if now_enabled else "0")

    if now_enabled:
        await message.reply(
            "✅ <b>Hublike LIGADA</b>\n\n"
            f"URL: <code>{hublike_api.base_url}</code>\n"
            "O bot agora pode usar a Hublike API."
        )
        logger.info("Hublike LIGADA pelo dono %s", owner_id)
    else:
        await message.reply(
            "⛔ <b>Hublike DESLIGADA</b>\n\n"
            "O bot não vai mais usar a Hublike API."
        )
        logger.info("Hublike DESLIGADA pelo dono %s", owner_id)
