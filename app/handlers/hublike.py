"""Handler /liberar — envia likes via Hublike API (só dono)."""
from __future__ import annotations

import html
import logging
import time

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.config import Config
from app.owner_auth import resolve_owner_id
from app.services.hublike import HublikeApi
from app.utils import clean_game_id

router = Router(name="hublike")
logger = logging.getLogger(__name__)


def _valid_uid(game_id: str) -> bool:
    return game_id.isdigit() and 8 <= len(game_id) <= 11


def _counter(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip().replace(".", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


@router.message(Command("liberar"))
async def cmd_liberar(
    message: Message,
    command: CommandObject,
    config: Config,
    hublike_api: HublikeApi,
    bot: Bot,
) -> None:
    if not message.from_user:
        return

    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        await message.reply("🔒 Esse comando é só do dono.")
        return

    if not hublike_api.configured:
        await message.reply("⚠️ Hublike não configurada. Defina HUBLIKE_URL no ambiente.")
        return

    arg = (command.args or "").strip()
    if not arg:
        await message.reply(
            "💜 <b>Liberar Likes (Hublike)</b>\n\n"
            "Use assim:\n"
            "<code>/liberar ID</code>\n\n"
            "Envia ~220 likes pelo Hublike. Só o dono pode usar."
        )
        return

    game_id = clean_game_id(arg.split()[0])
    if not _valid_uid(game_id):
        await message.reply("⚠️ ID inválido. Envie somente números, de 8 a 11 dígitos.")
        return

    status_msg = await message.reply("⏳ Enviando likes via Hublike...")
    started_at = time.perf_counter()

    result = await hublike_api.send_like(game_id)
    elapsed = time.perf_counter() - started_at
    data = result.data if isinstance(result.data, dict) else {}

    if result.ok:
        nick = data.get("nickname") or "Jogador"
        before = _counter(data.get("likes_before"))
        after = _counter(data.get("likes_after"))
        sent = _counter(data.get("likes_sent")) or 0

        lines = [
            "💜 <b>HUBLIKE ENVIADO</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"👤 Jogador: <b>{html.escape(str(nick))}</b>",
            f"🆔 ID: <code>{game_id}</code>",
        ]
        if before is not None:
            lines.append(f"📊 Likes antes: <b>{before}</b>")
        if after is not None:
            lines.append(f"📈 Likes agora: <b>{after}</b>")
        lines.extend([
            f"❤️ Enviados: <b>+{sent}</b>",
            f"⚡ Tempo: <b>{elapsed:.2f}s</b>",
            "",
            "✅ Envio concluído.",
        ])
        await status_msg.edit_text("\n".join(lines))

        logger.info(
            "HUBLIKE OK | owner=%s uid=%s sent=%s before=%s after=%s elapsed=%.2fs",
            owner_id, game_id, sent, before, after, elapsed,
        )
        return

    logger.warning(
        "HUBLIKE FALHOU | owner=%s uid=%s status=%s error=%s elapsed=%.2fs",
        owner_id, game_id, result.status, result.error, elapsed,
    )

    error_text = result.error or "Não foi possível enviar agora."
    if "timeout" in error_text.lower() or "demorou" in error_text.lower():
        await status_msg.edit_text(
            "⏱️ <b>Hublike sem resposta a tempo</b>\n\n"
            f"🆔 ID: <code>{game_id}</code>\n"
            "O envio pode estar rodando em segundo plano.\n"
            "Confira o perfil antes de tentar de novo."
        )
    else:
        await status_msg.edit_text(
            "❌ <b>Hublike não enviou</b>\n\n"
            f"🆔 ID: <code>{game_id}</code>\n"
            "Tente novamente em alguns minutos."
        )
