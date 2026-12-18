"""Handler de consulta de informações do jogador.

Info própria via kasane (POST /api/bottg/info, Yosh 18/12): o legado
externo (fluxggx /info-player, timeout 35s) saiu do /info. Mesma rota
que a confirmação de ID do Auto Like já usa; cache/timeout curto no
cliente (app/services/kasane_etapas.py).
"""
from __future__ import annotations

import html
import logging
import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app import texts
from app.keyboards.inline import back_home, cancel_only
from app.services.kasane_etapas import InfoResult, KasaneEtapasApi
from app.states import InfoFlow
from app.ui import edit_screen
from app.utils import clean_game_id, is_valid_game_id

logger = logging.getLogger(__name__)

router = Router(name="info")


def _format_info(game_id: str, info: InfoResult) -> str:
    # Só campo que a info própria devolve; ausente sai "—", nunca inventado.
    nick = html.escape(info.nick or "—")
    nivel = info.nivel if info.nivel is not None else "—"
    likes = f"{info.likes:,}".replace(",", ".") if info.likes is not None else "—"
    regiao = html.escape(info.regiao or "—")
    return (
        "<b>Informações do Jogador</b>\n\n"
        f"Nick: <b>{nick}</b>\n"
        f"ID: <code>{game_id}</code>\n"
        f"Nível: <b>{nivel}</b>\n"
        f"Likes: <b>{likes}</b>\n"
        f"Região: <b>{regiao}</b>"
    )


async def _do_info(
    message: Message, game_id: str, kasane_etapas: KasaneEtapasApi
) -> None:
    status_msg = await message.answer("Consultando...")
    inicio = time.monotonic()
    info = await kasane_etapas.info(game_id)
    tempo_ms = int((time.monotonic() - inicio) * 1000)
    logger.info(
        "Info /info | id=%s tempo_ms=%s encontrado=%s indisponivel=%s",
        game_id, tempo_ms, info.encontrado, info.indisponivel,
    )
    if info.indisponivel:
        await status_msg.edit_text(texts.GENERIC_ERROR)
        return
    if not info.encontrado:
        await status_msg.edit_text(texts.LIKE_NOT_FOUND)
        return
    await status_msg.edit_text(_format_info(game_id, info))


@router.message(Command("info"))
async def cmd_info(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    kasane_etapas: KasaneEtapasApi,
) -> None:
    arg = (command.args or "").strip()
    if not arg:
        if message.chat.type == "private":
            await state.set_state(InfoFlow.waiting_id)
            await message.answer(texts.ASK_INFO_ID, reply_markup=cancel_only())
        else:
            await message.reply("Use assim: <code>/info SEU_ID</code>")
        return
    game_id = clean_game_id(arg.split()[0])
    if not is_valid_game_id(game_id):
        await message.reply(texts.INVALID_ID)
        return
    await _do_info(message, game_id, kasane_etapas)


@router.callback_query(F.data == "menu:info")
async def cb_info(query: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(InfoFlow.waiting_id)
    await edit_screen(query, texts.ASK_INFO_ID, cancel_only())
    await query.answer()


@router.message(InfoFlow.waiting_id)
async def info_receive_id(
    message: Message, state: FSMContext, kasane_etapas: KasaneEtapasApi
) -> None:
    game_id = clean_game_id(message.text or "")
    if not is_valid_game_id(game_id):
        await message.answer(texts.INVALID_ID, reply_markup=cancel_only())
        return
    await state.clear()
    await _do_info(message, game_id, kasane_etapas)
    await message.answer("Use /start para voltar ao menu.", reply_markup=back_home())
