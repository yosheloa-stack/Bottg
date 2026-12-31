"""Trava OB56 dos likes (ordem do Yosh, 2026-12-16 ~00:37 BRT).

Desde 2026-12-16 00:00 (America/Sao_Paulo) as APIs de like estão
desligadas para a atualização OB56. Enquanto a trava estiver ativa,
todo comando/botão de like do Bottg responde o aviso claro
"API em atualização para OB56" e NADA acontece por trás:

- nenhum envio de likes (220/500/720/2220, /like, /like2, 2K legado);
- nenhum débito de saldo, dia de plano, cota ou crédito;
- nenhum pedido pago novo de produto de like (Pix/saldo/Binance);
- rodada diária interna (220 04:00, 500 05:00, 2220 04:10, 720 06:10) não roda nem desconta dia;
- pedido de like já pago antes da trava fica guardado (awaiting_id/
  paid/reserved), sem ativar, sem enviar e sem perder dia: quando
  religar, o cliente reenvia o ID / toca em "Enviar agora" de novo.

Produtos que NÃO são like (diamantes, passe, presentes, Snickers,
saldo, revenda, gift card) NÃO são bloqueados: eles não dependem da
API de like desligada. Se um dia aparecer produto de likes na Loja
kasane (tipo/chave/nome com "like"), o confirmar compra dele também
responde o aviso (ver app/handlers/produtos.py).

VIP e aluguel do bot entram na trava na COMPRA: são acesso a envio
de likes e os dias queimariam durante a manutenção. Consultar status
(/vip, /vip2 sem "add"), listar, cancelar e remover ID continuam
liberados para o dono/cliente — isso não envia nem debita nada.

Religar: variável de ambiente API_RELIGADA=1 no app (Square Cloud)
+ restart, junto com as outras APIs. Sem a variável, a trava NUNCA
religa sozinha depois da virada. API_RELIGADA com outro valor
("0", vazio) mantém a trava.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from typing import Any, Awaitable, Callable, Mapping
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

logger = logging.getLogger(__name__)

TZ_BR = ZoneInfo("America/Sao_Paulo")
# Virada OB56: 2026-12-16 00:00 em Brasília (= 03:00 UTC).
TRAVA_DESDE = datetime(2026, 12, 16, 0, 0, tzinfo=TZ_BR)

AVISO_OB56 = (
    "<b>API em atualização para OB56</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Os envios de likes estão pausados enquanto a API é atualizada "
    "para a nova versão do jogo (OB56).\n\n"
    "Nada foi enviado e <b>nada foi cobrado</b>: nenhum saldo, dia "
    "de plano ou cota foi descontado.\n\n"
    "Tente novamente quando o serviço voltar. Diamantes, passe e "
    "presentes continuam funcionando normalmente."
)

# Aviso curto para o alerta do botão (limite do answerCallbackQuery).
AVISO_OB56_CURTO = "API em atualização para OB56. Nada foi cobrado."

# Códigos de produto que são like (ou acesso a envio de likes).
LIKE_PRODUCT_CODES = {
    "autolike220",
    "autolike500",
    "autolike720",
    "autolike2220",
    "likes2k",
    "like2_single",
    "like2_7d",
    "like2_15d",
    "like2_30d",
    "vip_access",
    "bot_rental",
}

# Tipos de entrega (product.delivery) que enviam likes / liberam like.
LIKE_DELIVERIES = {
    "autosystem_autolike",
    "ffhub_autolike",
    "ffhub_like_once",
    "likesystem_2k",
    "autolike720",
    "autolike2220",
    "autolike",
    "vip_access",
    "bot_rental",
}


def likes_desligados(
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """True quando a trava OB56 está ativa.

    Antes da virada: desligada (likes normais). Da virada em diante:
    ativa até API_RELIGADA=1 no ambiente (+ restart para valer).
    """
    ambiente = os.environ if env is None else env
    if str(ambiente.get("API_RELIGADA") or "").strip() == "1":
        return False
    agora = now or datetime.now(TZ_BR)
    if agora.tzinfo is None:
        agora = agora.replace(tzinfo=TZ_BR)
    return agora >= TRAVA_DESDE


def eh_produto_like(code: str | None) -> bool:
    return str(code or "") in LIKE_PRODUCT_CODES


def eh_entrega_like(delivery: str | None) -> bool:
    return str(delivery or "") in LIKE_DELIVERIES


def eh_produto_loja_like(tipo: str | None, chave: str | None, nome: str | None) -> bool:
    """Produto da Loja kasane que seja de likes (hoje não existe).

    Diamantes/passe/presentes/ninja/itens/pacotes não casam aqui e
    seguem vendendo; se entrar um produto de likes na loja, ele cai
    na trava em vez de vender com a API desligada.
    """
    texto = f"{tipo or ''} {chave or ''} {nome or ''}".lower()
    return "like" in texto


# ---------------------------------------------------------------------------
# Classificação de comando / botão
# ---------------------------------------------------------------------------
_COMANDOS_LIKE = {
    "like",
    "likes",
    "like2",
    "addvip",
    "liberarlike2",
    "addlike2",
    "darlike2",
}
# Gestão do dono que NÃO envia nem debita: continua liberada.
_AUTOLIKE_GESTAO = {"list", "lista", "status", "ver", "cancel", "cancelar", "remover"}
_VIP_GESTAO = {"list", "lista", "status", "ver", "remove", "remover", "del"}


def eh_comando_like(texto: str | None) -> bool:
    """True se a mensagem é um comando que envia/compra/ativa likes."""
    bruto = (texto or "").strip()
    if not bruto.startswith("/"):
        return False
    partes = bruto[1:].split()
    if not partes:
        return False
    comando = partes[0].split("@", 1)[0].lower()
    args = [p.lower() for p in partes[1:]]
    if comando in _COMANDOS_LIKE:
        return True
    if comando == "autolike":
        # /autolike (ajuda), list/status/cancel = gestão, liberado.
        # Ativar plano (220/500/720/2220 ID DIAS) = trava.
        return bool(args) and args[0] not in _AUTOLIKE_GESTAO
    if comando in {"vip", "vip2"}:
        # Consultar/listar/remover = liberado. "add" ou atalho
        # "/vip2 ID DIAS" concede acesso a likes = trava.
        if not args or args[0] in _VIP_GESTAO:
            return False
        return True
    return False


_CALLBACKS_LIKE_EXATOS = {
    "menu:autolike",
    "menu:like_info",
    "shop:auto220",
    "shop:auto500",
    "shop:auto720",
    "shop:auto2220",
    "shop:likes2k",
    "shop:vip",
    "shop:rent",
    "xs:likes",
    # Painel do dono concedendo acesso a likes (remover fica liberado).
    "own:ask:vip_add",
    "own:ask:vip2_add",
    "own:ask:like2",
}
_CALLBACKS_LIKE_PREFIXOS = (
    "days:",        # escolher dias de Auto Like 220/500/720/2220
    "dayscustom:",  # dias personalizados de Auto Like
    "alreg:",       # ativar Auto Like pago (confirmar região)
    "ls2k:now:",    # enviar 2K legado agora
    "ls2k:reserve:",  # reservar 2K legado
)
_CHECKOUT_PREFIXOS = ("paypix:", "paybal:", "paybnc:")


def eh_callback_like(data: str | None) -> bool:
    """True se o botão envia/compra/ativa likes (sem olhar o banco).

    Botões que dependem do pedido (check:/usdtchk:) e o confirmar da
    Loja kasane (kp:confirm) são decididos no middleware/handler com
    o produto na mão.
    """
    bruto = str(data or "")
    if bruto in _CALLBACKS_LIKE_EXATOS:
        return True
    if bruto.startswith(_CALLBACKS_LIKE_PREFIXOS):
        return True
    for prefixo in _CHECKOUT_PREFIXOS:
        if bruto.startswith(prefixo):
            code = bruto[len(prefixo):].split(":", 1)[0]
            return eh_produto_like(code)
    return False


# ---------------------------------------------------------------------------
# Middleware: intercepta ANTES de qualquer handler (sem débito/pedido)
# ---------------------------------------------------------------------------
class Ob56LikesMiddleware(BaseMiddleware):
    """Responde o aviso OB56 e não deixa o update chegar no handler.

    Registrado em message + callback_query. Como roda antes dos
    handlers, nenhum saldo/dia/cota é debitado e nenhum pedido é
    criado. Mensagem de texto solta só é interceptada quando é a
    resposta de um fluxo de like já aberto (dias personalizados ou
    ID de pedido de like aguardando ativação); o pedido continua
    guardado para quando religar.
    """

    def __init__(self, db: Any = None, config: Any = None) -> None:
        self.db = db
        self.config = config

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if likes_desligados() and await self._eh_like(event):
            await self._avisar(event)
            return None
        return await handler(event, data)

    async def _eh_like(self, event: TelegramObject) -> bool:
        if isinstance(event, CallbackQuery):
            if eh_callback_like(event.data):
                return True
            return await self._callback_pedido_like(event)
        if isinstance(event, Message):
            if eh_comando_like(event.text):
                return True
            return await self._texto_fluxo_like(event)
        return False

    async def _callback_pedido_like(self, event: CallbackQuery) -> bool:
        """check:<pagamento> / usdtchk:<pedido> de produto de like."""
        bruto = str(event.data or "")
        if self.db is None:
            return False
        try:
            if bruto.startswith("check:"):
                order = await self.db.get_order_by_payment(bruto[6:])
            elif bruto.startswith("usdtchk:"):
                order = await self.db.get_order(int(bruto[8:]))
            else:
                return False
        except Exception:  # noqa: BLE001 - dúvida não bloqueia o resto
            logger.exception("Trava OB56: falha ao ler pedido do botão")
            return False
        return bool(order) and eh_produto_like(order.get("product_code"))

    async def _texto_fluxo_like(self, event: Message) -> bool:
        """Texto solto que continuaria um fluxo de like já aberto."""
        texto = (event.text or "").strip()
        if not texto or texto.startswith("/") or event.chat.type != "private":
            return False
        # Resposta ao ForceReply de dias (REF: DAYS:... / A720DAYS...).
        if event.reply_to_message and event.reply_to_message.text:
            if re.search(
                r"REF:\s*(DAYS:(autolike220|autolike500)|A(720|2220)DAYS)",
                event.reply_to_message.text,
            ):
                return True
        if self.db is None or not event.from_user:
            return False
        # Dias personalizados pendentes (número de 1 a 90).
        if re.fullmatch(r"[1-9]|[1-8][0-9]|90", texto):
            try:
                pending = await self.db.get_customer_pending_input(
                    event.from_user.id
                )
            except Exception:  # noqa: BLE001
                pending = None
            if pending and str(pending.get("action") or "") in {
                "custom_days",
                "autolike720_days",
                "autolike2220_days",
            }:
                return True
        # ID de pedido de like aguardando ativação (8 a 11 dígitos).
        # Pedido de diamantes/token não casa: produto não é like.
        if re.fullmatch(r"\d{8,11}", texto):
            try:
                order = await self.db.get_awaiting_id_order(event.from_user.id)
            except Exception:  # noqa: BLE001
                order = None
            if order and eh_produto_like(order.get("product_code")):
                return True
        return False

    async def _avisar(self, event: TelegramObject) -> None:
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(AVISO_OB56_CURTO, show_alert=True)
                if event.message is not None:
                    await event.message.answer(AVISO_OB56)
            elif isinstance(event, Message):
                await event.reply(AVISO_OB56)
        except Exception:  # noqa: BLE001 - aviso falhou, handler segue barrado
            logger.exception("Trava OB56: falha ao enviar aviso")
