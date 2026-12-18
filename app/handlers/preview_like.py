"""Comando /previewlike — só dono testa os 3 modelos Premium animados."""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.config import Config
from app.owner_auth import resolve_owner_id
from app.preview_like import modelos_preview
from app.premium import emoji_premium as e

router = Router(name="preview_like")


@router.message(Command("previewlike"))
async def cmd_previewlike(message: Message, bot: Bot, config: Config) -> None:
    if await resolve_owner_id(message, bot, config) is None:
        await message.reply("<b>Comando exclusivo dos donos.</b>")
        return
    await message.answer(
        f"{e('presente')} <b>Preview Premium</b> — 3 modelos animados de verdade.\n"
        f"{e('verificar')} Olha cada um e toca em <b>Escolher Modelo</b> no que ficar legal.\n"
        f"{e('ajuda')} Nada definitivo aplicado ainda."
    )
    for _titulo, texto, markup in modelos_preview():
        await message.answer(texto, reply_markup=markup)


@router.callback_query(F.data.startswith("previewlike:escolher:"))
async def cb_escolher(call: CallbackQuery, config: Config) -> None:
    if not call.from_user or call.from_user.id not in config.admin_ids:
        await call.answer("Só o dono escolhe.", show_alert=True)
        return
    modelo = (call.data or "").rsplit(":", 1)[-1]
    await call.answer(f"Modelo {modelo} escolhido")
    if call.message:
        await call.message.answer(
            f"{e('presente')} <b>Modelo {modelo} escolhido.</b>\n"
            f"{e('verificar')} Me confirma no chat que aplico esse desenho "
            "no retorno real do /like e do Auto Like."
        )
