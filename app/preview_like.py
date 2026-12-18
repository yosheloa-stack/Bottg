"""Preview /previewlike (Yosh 17/12 20:48-21:01): 3 modelos animados.

Texto inteiro personalizado Premium — letras animadas no título, emoji
animado colorido igual ao produto/função em cada linha, card blockquote
(expandable = abre no toque), spoiler e botão colorido com ícone.
Nada definitivo: dono testa no Telegram e escolhe 1/2/3 antes de aplicar
no retorno real do /like e do Auto Like. Sem traço/divisória feia.
"""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.premium import emoji_premium as e
from app.premium import titulo_letras

_NICK = "YoshGGX"
_ID = "1234567890"


def _botao(modelo: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=f"Escolher Modelo {modelo}",
            callback_data=f"previewlike:escolher:{modelo}",
        )
    ]])


def _modelo1() -> list[tuple[str, str, InlineKeyboardMarkup]]:
    like = (
        f"{titulo_letras('LIKE ENVIADO')}\n\n"
        "<blockquote>"
        f"{e('conta')} Nick: <b>{_NICK}</b>\n"
        f"{e('conta')} ID: <code>{_ID}</code>\n\n"
        f"{e('likes')} Likes antes: <b>10.000</b>\n"
        f"{e('enviar')} Likes agora: <b>10.220</b>\n"
        f"{e('presente')} Recebeu: <tg-spoiler><b>+220 likes</b></tg-spoiler>"
        "</blockquote>\n"
        f"{titulo_letras('Aurora System')}"
    )
    autolike = (
        f"{titulo_letras('AUTO LIKE')}\n\n"
        "<blockquote>"
        f"{e('conta')} Nick: <b>{_NICK}</b>\n"
        f"{e('conta')} ID: <code>{_ID}</code>\n\n"
        f"{e('presente')} Plano: <b>220 likes por dia</b>\n"
        f"{e('historico')} Duração: <b>30 dias</b> · Restam: <b>29 dias</b>\n\n"
        f"{e('likes')} Likes antes: <b>10.000</b>\n"
        f"{e('enviar')} Likes agora: <b>10.220</b>\n"
        f"{e('raio')} Recebeu hoje: <tg-spoiler><b>+220 likes</b></tg-spoiler>"
        "</blockquote>\n"
        f"{titulo_letras('Aurora System')}"
    )
    return [("Modelo 1 · Card Premium · /like", like, _botao(1)),
            ("Modelo 1 · Card Premium · Auto Like", autolike, _botao(1))]


def _modelo2() -> list[tuple[str, str, InlineKeyboardMarkup]]:
    like = (
        f"{e('raio')} <b><u>LIKE ENVIADO COM SUCESSO</u></b> {e('likes')}\n\n"
        f"{e('conta')} <b>{_NICK}</b> · ID <code>{_ID}</code>\n"
        f"{e('likes')} <b>10.000</b> {e('enviar')} <b>10.220</b> "
        f"· {e('presente')} <b>+220 likes</b>\n"
        "▰▰▰▰▰▰▰▰▰▰ <b>100%</b>\n\n"
        "<blockquote expandable>"
        f"{e('autolike')} <b>Auto Like todo dia</b> — 220, 500, 720 ou 2.220\n"
        f"{e('carteira')} Pagamento via Pix, ativação na hora\n"
        f"{e('presente')} Toque em Comprar no menu do bot"
        "</blockquote>\n"
        f"{e('dono')} <b>Aurora System</b>"
    )
    autolike = (
        f"{e('raio')} <b><u>AUTO LIKE ATIVADO</u></b> {e('autolike')}\n\n"
        f"{e('conta')} <b>{_NICK}</b> · ID <code>{_ID}</code>\n"
        f"{e('presente')} Plano: <b>220 likes por dia</b>\n"
        f"{e('historico')} <b>29 de 30 dias</b> restantes\n"
        f"{e('likes')} <b>10.000</b> {e('enviar')} <b>10.220</b> "
        f"· {e('raio')} <b>+220 hoje</b>\n"
        "▰▰▰▰▰▰▰▰▰▰ <b>100%</b>\n\n"
        "<blockquote expandable>"
        f"{e('historico')} Próximo envio automático amanhã\n"
        f"{e('verificar')} Acompanhe em Meus envios no menu do bot"
        "</blockquote>\n"
        f"{e('dono')} <b>Aurora System</b>"
    )
    return [("Modelo 2 · Forte no grupo · /like", like, _botao(2)),
            ("Modelo 2 · Forte no grupo · Auto Like", autolike, _botao(2))]


def _modelo3() -> list[tuple[str, str, InlineKeyboardMarkup]]:
    like = (
        f"{e('likes')} <b>Like enviado</b> · <b>{_NICK}</b>\n"
        f"{e('likes')} 10.000 {e('enviar')} <b>10.220</b> "
        f"· {e('presente')} <b>+220</b>\n\n"
        "<blockquote expandable>"
        f"{e('conta')} ID: <code>{_ID}</code>\n"
        f"{e('verificar')} Entrega conferida antes e depois\n"
        f"{e('autolike')} Quer todo dia? Ativa o Auto Like no bot"
        "</blockquote>\n"
        f"{titulo_letras('AURORA')}"
    )
    autolike = (
        f"{e('autolike')} <b>Auto Like ativo</b> · <b>{_NICK}</b>\n"
        f"{e('presente')} <b>220/dia</b> · {e('historico')} <b>29 dias</b> restantes\n"
        f"{e('likes')} 10.000 {e('enviar')} <b>10.220</b> "
        f"· {e('raio')} <b>+220 hoje</b>\n\n"
        "<blockquote expandable>"
        f"{e('conta')} ID: <code>{_ID}</code>\n"
        f"{e('historico')} Próximo envio automático amanhã"
        "</blockquote>\n"
        f"{titulo_letras('AURORA')}"
    )
    return [("Modelo 3 · Minimalista · /like", like, _botao(3)),
            ("Modelo 3 · Minimalista · Auto Like", autolike, _botao(3))]


def modelos_preview() -> list[tuple[str, str, InlineKeyboardMarkup]]:
    """6 mensagens: 3 modelos x (/like + Auto Like), animadas de verdade."""
    return _modelo1() + _modelo2() + _modelo3()
