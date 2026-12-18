"""Saída do bot: idioma + visual Premium (emoji animado igual à função)."""
from __future__ import annotations

import contextvars
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.enums import ButtonStyle
from aiogram.types import (
    ForceReply,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    TelegramObject,
)

from app.i18n import DEFAULT_LANG, LANGUAGES, user_lang
from app.premium import chave_botao, decorar_texto, dono_reconhecido, estilo_botao, icone, label_curta, ligado, sem_premium_texto, tem_premium
from app.textfilter import render

logger = logging.getLogger(__name__)

# Cor por função: principal azul, confirmar verde, cancelar vermelho,
# resto escuro (sem style). Bot API 9.4+; apps antigos ignoram.
_ESTILOS = {"primary": ButtonStyle.PRIMARY, "success": ButtonStyle.SUCCESS,
            "danger": ButtonStyle.DANGER}


def _verde(markup):
    """Cor por função + label curta em todo botão inline."""
    if not isinstance(markup, InlineKeyboardMarkup):
        return markup
    rows = []
    for ri, row in enumerate(markup.inline_keyboard):
        nova = []
        for b in row:
            texto = label_curta(b.text)
            estilo = estilo_botao(texto, getattr(b, "callback_data", None),
                                  principal=(ri == 0 and len(row) == 1))
            nova.append(b.model_copy(update={
                "text": texto,
                "style": _ESTILOS.get(estilo) if estilo else None,
            }))
        rows.append(nova)
    return markup.model_copy(update={"inline_keyboard": rows})

def _icone_botao(b) -> dict:
    """Ícone do botão = função. Premium do dono reconhecido: animado
    (icon_custom_emoji_id). Não reconhecido: emoji comum VISÍVEL no
    texto do botão — nunca botão sem emoji (Yosh 17/12 20:05)."""
    if not ligado() or getattr(b, "icon_custom_emoji_id", None):
        return {}
    chave = chave_botao(b.text, getattr(b, "callback_data", None), getattr(b, "url", None))
    ic = icone(chave) if chave else None
    if not ic:
        return {}
    if dono_reconhecido() is False:
        return {"text": f"{ic[0]} {b.text}"}
    return {"icon_custom_emoji_id": ic[1]} if ic[1] else {"text": f"{ic[0]} {b.text}"}


def _sem_premium_markup(markup):
    """Recusa do Telegram: tira o animado e põe emoji comum visível."""
    if not isinstance(markup, InlineKeyboardMarkup):
        return markup

    def _fix(b):
        if not getattr(b, "icon_custom_emoji_id", None):
            return b
        chave = chave_botao(b.text, getattr(b, "callback_data", None),
                            getattr(b, "url", None))
        ic = icone(chave) if chave else None
        texto = f"{ic[0]} {b.text}" if ic else b.text
        return b.model_copy(update={"icon_custom_emoji_id": None, "text": texto})

    rows = [[_fix(b) for b in row] for row in markup.inline_keyboard]
    return markup.model_copy(update={"inline_keyboard": rows})


# (user_id, idioma) de quem disparou o update atual.
_current: contextvars.ContextVar[tuple[int, str] | None] = contextvars.ContextVar(
    "current_user_lang", default=None
)


class UserLanguageMiddleware(BaseMiddleware):
    """Guarda o idioma de quem mandou o update, para as respostas saírem nele."""

    def __init__(self, db) -> None:
        self.db = db

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        token = None
        if user is not None:
            try:
                lang = await user_lang(self.db, user)
            except Exception:  # noqa: BLE001
                lang = DEFAULT_LANG
            token = _current.set((user.id, lang))
        try:
            return await handler(event, data)
        finally:
            if token is not None:
                _current.reset(token)


class OutgoingTextMiddleware(BaseRequestMiddleware):
    """Remove emojis e traduz textos, legendas e botões antes de enviar.

    Botão: principal azul, confirmar verde, cancelar vermelho, resto escuro.

    Para quem não é dono, também esconde nomes de fornecedores.
    """

    def __init__(self, db, admin_ids=()) -> None:
        self.db = db
        self.admin_ids = {int(x) for x in admin_ids}

    def _is_admin_target(self, method) -> bool:
        chat_id = getattr(method, "chat_id", None)
        if chat_id is None:
            current = _current.get()
            return bool(current and current[0] in self.admin_ids)
        return isinstance(chat_id, int) and chat_id in self.admin_ids

    async def _lang_for(self, method) -> str:
        chat_id = getattr(method, "chat_id", None)
        current = _current.get()
        if chat_id is None:
            # Ex.: answer_callback_query — vai para quem clicou.
            return current[1] if current else DEFAULT_LANG
        if not isinstance(chat_id, int) or chat_id < 0:
            return DEFAULT_LANG  # grupos ficam em português
        if current and current[0] == chat_id:
            return current[1]
        try:
            saved = await self.db.get_user_language(chat_id)
        except Exception:  # noqa: BLE001
            saved = None
        return saved if saved in LANGUAGES else DEFAULT_LANG

    @staticmethod
    def _markup(markup, lang: str, hide: bool):
        if isinstance(markup, InlineKeyboardMarkup):
            rows = []
            for ri, row in enumerate(markup.inline_keyboard):
                nova = []
                for b in row:
                    texto = label_curta(render(b.text, lang, hide=hide))
                    estilo = estilo_botao(
                        texto, getattr(b, "callback_data", None),
                        principal=(ri == 0 and len(row) == 1))
                    nova.append(b.model_copy(update={
                        "text": texto,
                        "style": _ESTILOS.get(estilo) if estilo else None,
                        **_icone_botao(b.model_copy(update={"text": texto})),
                    }))
                rows.append(nova)
            return markup.model_copy(update={"inline_keyboard": rows})
        if isinstance(markup, ReplyKeyboardMarkup):
            rows = [
                [b.model_copy(update={"text": render(b.text, lang, hide=hide)}) for b in row]
                for row in markup.keyboard
            ]
            return markup.model_copy(update={"keyboard": rows})
        if isinstance(markup, ForceReply) and markup.input_field_placeholder:
            return markup.model_copy(
                update={"input_field_placeholder": render(markup.input_field_placeholder, lang, hide=hide)}
            )
        return markup

    async def __call__(self, make_request, bot, method):
        # Sem exceção: tudo que o bot envia sai sem emoji.
        try:
            lang = await self._lang_for(method)
            hide = not self._is_admin_target(method)
            updates: dict[str, Any] = {}
            _decoravel = type(method).__name__ in {
                "SendMessage", "EditMessageText", "SendPhoto", "SendVideo",
                "SendAnimation", "SendDocument", "EditMessageCaption",
            }
            # Texto já montado com tg-emoji (ex.: /previewlike, letras do
            # título) sai INTACTO: render() removeria o emoji de dentro da
            # tag e matava a animação linha a linha (Yosh 17/12 20:50).
            if isinstance(getattr(method, "text", None), str) and not getattr(method, "entities", None):
                if "<tg-emoji" not in method.text:
                    _t = render(sem_premium_texto(method.text), lang, hide=hide)
                    updates["text"] = decorar_texto(_t) if _decoravel else _t
            if isinstance(getattr(method, "caption", None), str) and not getattr(method, "caption_entities", None):
                if "<tg-emoji" not in method.caption:
                    _c = render(sem_premium_texto(method.caption), lang, hide=hide)
                    updates["caption"] = decorar_texto(_c) if _decoravel else _c
            markup = getattr(method, "reply_markup", None)
            if markup is not None:
                updates["reply_markup"] = self._markup(markup, lang, hide)
            for key, value in updates.items():
                setattr(method, key, value)
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao filtrar texto de saída; enviando original")
        try:
            return await make_request(bot, method)
        except Exception as exc:  # noqa: BLE001
            # Dono sem Premium/ID recusado: reenvia sem custom emoji
            # (emoji comum no texto), nunca quebra o fluxo.
            msg = str(exc).lower()
            if not tem_premium(getattr(method, "text", None) or getattr(method, "caption", None),
                               getattr(method, "reply_markup", None)):
                raise
            if not any(k in msg for k in ("custom emoji", "custom_emoji", "icon_custom", "premium", "fragment", "can't parse", "cant parse")):
                raise
            logger.warning("Premium recusado (%s); reenviando sem custom emoji", exc)
            if isinstance(getattr(method, "text", None), str):
                method.text = sem_premium_texto(method.text)
            if isinstance(getattr(method, "caption", None), str):
                method.caption = sem_premium_texto(method.caption)
            if getattr(method, "reply_markup", None) is not None:
                method.reply_markup = _sem_premium_markup(method.reply_markup)
            return await make_request(bot, method)



def set_current_language(user_id: int, lang: str) -> None:
    """Usado logo após o usuário trocar de idioma, no mesmo clique."""
    _current.set((user_id, lang))
