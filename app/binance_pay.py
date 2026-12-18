"""Recarga de saldo em USDT confirmada pelos e-mails de recebimento da Binance.

O cliente informa quantos USDT vai enviar e o usuário dele na Binance. O bot
cria um pedido pendente com valor único (centavos ajustados se já houver outro
pedido igual), e o monitor lê a caixa de entrada do dono por IMAP. Quando chega
um e-mail autêntico da Binance com o mesmo valor, o saldo em R$ é creditado.
Cada e-mail é registrado uma única vez, então nunca credita em dobro.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation

import aiohttp
from aiogram import Bot

from app.config import Config
from app.database import Database
from app.delivery import DeliveryService
from app.services.binance_mail import (
    BinanceMail,
    BinanceMailError,
    fetch_binance_mails,
    normalize_name,
)

logger = logging.getLogger(__name__)

SETTING_EMAIL = "BINANCE_EMAIL"
SETTING_PASSWORD = "BINANCE_APP_PASSWORD"
SETTING_PAY_ID = "BINANCE_PAY_ID"
SETTING_QR = "BINANCE_QR_FILE_ID"
SETTING_RATE = "BINANCE_USDT_RATE"
SETTING_ENABLED = "BINANCE_ENABLED"
# Só e-mails a partir deste momento contam, para não cruzar pagamentos antigos.
SETTING_SINCE = "BINANCE_SINCE_TS"

MIN_USDT = Decimal("1.00")
MAX_USDT = Decimal("1000.00")
ORDER_TTL = 24 * 60 * 60
# Tolerância para o relógio do e-mail vir um pouco antes da criação do pedido.
ORDER_CLOCK_SKEW = 15 * 60
# Dois pedidos pendentes com o mesmo valor e sem nome no e-mail: espera este
# tempo (o pedido errado pode ser cancelado) antes de pedir ajuda ao dono.
UNMATCHED_GRACE = 6 * 60 * 60
# Janela para ligar um pagamento atrasado a um pedido expirado ou cancelado.
LATE_PAYMENT_WINDOW = 48 * 60 * 60
POLL_INTERVAL = 30
MIN_FETCH_SPACING = 10

_lock = asyncio.Lock()
_last_fetch = 0.0
_rate_cache: tuple[float, Decimal] | None = None
# Último estado lido do banco, para os teclados (síncronos) saberem se mostram o botão.
_available = False


@dataclass
class BinanceSettings:
    email: str
    password: str
    pay_id: str
    qr_file_id: str
    manual_rate: Decimal | None
    enabled: bool
    since_ts: int

    @property
    def mailbox_ready(self) -> bool:
        return bool(self.email and self.password)

    @property
    def ready(self) -> bool:
        return self.enabled and self.mailbox_ready and bool(self.pay_id)


async def load_settings(db: Database) -> BinanceSettings:
    async def get(key: str) -> str:
        return (await db.get_owner_setting(key) or "").strip()

    rate_raw = await get(SETTING_RATE)
    try:
        manual_rate = Decimal(rate_raw.replace(",", ".")) if rate_raw else None
        if manual_rate is not None and manual_rate <= 0:
            manual_rate = None
    except (InvalidOperation, ValueError):
        manual_rate = None
    try:
        since_ts = int(await get(SETTING_SINCE) or 0)
    except ValueError:
        since_ts = 0
    global _available
    settings = BinanceSettings(
        email=await get(SETTING_EMAIL),
        password=await get(SETTING_PASSWORD),
        pay_id=await get(SETTING_PAY_ID),
        qr_file_id=await get(SETTING_QR),
        manual_rate=manual_rate,
        enabled=(await get(SETTING_ENABLED)) == "1",
        since_ts=since_ts,
    )
    _available = settings.ready
    return settings


def cached_available() -> bool:
    return _available


async def is_available(db: Database) -> bool:
    return (await load_settings(db)).ready


async def _live_rate() -> Decimal | None:
    """Cotação USDT/BRL pública da Binance, guardada por 5 minutos."""
    global _rate_cache
    now = time.time()
    if _rate_cache and now - _rate_cache[0] < 300:
        return _rate_cache[1]
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbol": "USDTBRL"},
            ) as resp:
                data = await resp.json(content_type=None)
        value = Decimal(str(data["price"]))
        if value <= 0:
            return None
    except Exception:  # noqa: BLE001
        logger.warning("Não consegui consultar a cotação USDT/BRL", exc_info=True)
        return _rate_cache[1] if _rate_cache else None
    _rate_cache = (now, value)
    return value


async def current_rate(db: Database) -> Decimal | None:
    """R$ por 1 USDT: valor fixo do dono ou, sem ele, a cotação ao vivo."""
    settings = await load_settings(db)
    if settings.manual_rate is not None:
        return settings.manual_rate
    return await _live_rate()


def order_meta(order: dict) -> dict:
    try:
        data = json.loads(order.get("metadata") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _order_usdt(order: dict) -> Decimal | None:
    try:
        return Decimal(str(order_meta(order).get("usdt"))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def usdt_for_brl(brl: Decimal, rate: Decimal) -> Decimal:
    """Preço fixo do plano em USDT, arredondado para cima no centavo."""
    return (brl / rate).quantize(Decimal("0.01"), rounding=ROUND_UP)


async def create_binance_order(
    db: Database,
    user_id: int,
    usdt: Decimal,
    binance_user: str,
    rate: Decimal,
    *,
    product_code: str = "balance_topup",
    amount_brl: Decimal | None = None,
    game_id: str = "",
    plan_days: int = 0,
    extra_metadata: dict | None = None,
) -> tuple[int, Decimal, Decimal]:
    """Cria o pedido e devolve (id, USDT exato a enviar, R$ do pedido).

    Recarga: o R$ creditado sai do USDT. Plano: o R$ é o preço do plano.
    Se outro pedido pendente já usa o mesmo valor, soma 1 centavo para
    cada pagamento ser identificado sem confusão.
    """
    async with _lock:
        taken = {
            _order_usdt(o)
            for o in await db.pending_binance_orders()
            if time.time() - int(o.get("created_at") or 0) < ORDER_TTL
        }
        usdt = usdt.quantize(Decimal("0.01"))
        while usdt in taken:
            usdt += Decimal("0.01")
        if amount_brl is None:
            brl = (usdt * rate).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        else:
            brl = amount_brl.quantize(Decimal("0.01"))
        meta = dict(extra_metadata or {})
        meta.update(
            {"usdt": str(usdt), "binance_user": binance_user, "rate": str(rate)}
        )
        metadata = json.dumps(meta, ensure_ascii=False)
        order_id = await db.create_order(
            user_id=user_id,
            product_code=product_code,
            game_id=game_id,
            amount=str(brl),
            plan_days=plan_days,
            metadata=metadata,
            paid_with="binance",
        )
    return order_id, usdt, brl


def _amount_candidates(mail: BinanceMail, orders: list[dict]) -> list[dict]:
    return [
        o
        for o in orders
        if _order_usdt(o) == mail.amount
        and int(o.get("created_at") or 0) - ORDER_CLOCK_SKEW <= mail.date_ts
    ]


def _payer_matches(mail: BinanceMail, order: dict) -> bool:
    """O pagador do e-mail é o usuário Binance informado no pedido?

    Com pagador identificado no e-mail, o match é contra ele (não
    contra o texto inteiro). Sem pagador, o nome citado no corpo do
    e-mail ainda pode desempatar pedidos de mesmo valor.
    """
    wanted = normalize_name(str(order_meta(order).get("binance_user") or ""))
    if len(wanted) < 3:
        return False
    payer = normalize_name(mail.payer or "")
    if len(payer) >= 3:
        return wanted in payer or payer in wanted
    return wanted in normalize_name(mail.text or "")


def _resolve_mail(
    mail: BinanceMail,
    pending: list[dict],
    recently_closed: list[dict],
) -> tuple[str, dict | None, list[dict]]:
    """Decide o destino de um e-mail de recebimento.

    Retorna (decisão, pedido, relacionados):
    - ``match``: creditar este pedido pendente.
    - ``late``: pagamento de pedido encerrado recente (48h).
    - ``ambiguous``: segurar e alertar o dono — valor bate com mais
      de um pedido (inclui encerrado recente reaproveitando o valor)
      ou o pagador do e-mail não bate com nenhum pedido desse valor.
      Nunca creditar no chute.
    - ``unrelated``: nenhum pedido com esse valor.
    """
    cand_pending = _amount_candidates(mail, pending)
    cand_closed = [
        o
        for o in _amount_candidates(mail, recently_closed)
        # Encerrado recente: criado nas 48h anteriores ao e-mail.
        if mail.date_ts - int(o.get("created_at") or 0)
        <= LATE_PAYMENT_WINDOW + ORDER_CLOCK_SKEW
    ]
    related = cand_pending + cand_closed
    if not related:
        return "unrelated", None, []
    named = [o for o in related if _payer_matches(mail, o)]
    if len(normalize_name(mail.payer or "")) >= 3:
        # Pagador identificado: só credita quem ele confirma, mesmo
        # havendo um único pendente com o valor.
        if len(named) == 1:
            order = named[0]
            return ("match" if any(order is o for o in cand_pending) else "late"), order, related
        return "ambiguous", None, named or related
    if len(named) == 1 and len(related) > 1:
        order = named[0]
        return ("match" if any(order is o for o in cand_pending) else "late"), order, related
    if len(cand_pending) == 1 and not cand_closed:
        return "match", cand_pending[0], related
    if not cand_pending and cand_closed:
        return "late", None, cand_closed
    # Pendente + encerrado recente com o mesmo valor (ou vários
    # pendentes): ambíguo sem pagador para desempatar.
    return "ambiguous", None, related


def _match_order(mail: BinanceMail, orders: list[dict]) -> dict | None:
    decision, order, _related = _resolve_mail(mail, orders, [])
    return order if decision == "match" else None


def _orders_line(orders: list[dict]) -> str:
    return ", ".join(
        f"#{o['id']} (cliente <code>{o['user_id']}</code>, {o['status']})"
        for o in orders
    )


async def _notify_owners(bot: Bot, config: Config, text: str) -> None:
    for owner_id in config.admin_ids:
        try:
            await bot.send_message(owner_id, text)
        except Exception:  # noqa: BLE001
            logger.warning("Não consegui avisar o dono %s", owner_id)


async def process_inbox(
    bot: Bot,
    db: Database,
    config: Config,
    delivery: DeliveryService,
    *,
    force: bool = False,
) -> int:
    """Lê a caixa de entrada e credita os pagamentos encontrados. Retorna quantos."""
    global _last_fetch
    async with _lock:
        settings = await load_settings(db)
        if not settings.ready:
            return 0

        now = time.time()
        orders = []
        for order in await db.pending_binance_orders():
            if now - int(order.get("created_at") or now) > ORDER_TTL:
                await db.update_order_status(int(order["id"]), "expired")
            else:
                orders.append(order)
        # Pedido expirado/cancelado recente ainda pode receber pagamento atrasado.
        recently_closed = [
            o
            for o in await db.recent_binance_orders(int(now - LATE_PAYMENT_WINDOW))
            if o["status"] in {"expired", "cancelled"}
        ]
        if not orders and not recently_closed:
            return 0
        if not force and now - _last_fetch < MIN_FETCH_SPACING:
            return 0
        _last_fetch = now

        inbox = await fetch_binance_mails(settings.email, settings.password)
        # E-mail só é marcado "credited" DEPOIS do fulfill OK (abaixo):
        # marcar antes perdia o pagamento se a entrega falhasse, pois
        # o e-mail nunca mais era reprocessado.
        to_fulfill: list[tuple[BinanceMail, dict]] = []
        for mail in inbox.mails:
            if mail.date_ts < settings.since_ts - ORDER_CLOCK_SKEW:
                continue
            if await db.binance_email_seen(mail.key):
                continue
            if not mail.authentic or not mail.is_receipt or mail.amount is None:
                await db.mark_binance_email(mail.key, None, "ignored")
                continue

            decision, order, related = _resolve_mail(
                mail, orders, recently_closed
            )
            if decision == "match" and order is not None:
                orders.remove(order)
                to_fulfill.append((mail, order))
                logger.info(
                    "Pagamento USDT confirmado por e-mail | pedido=%s valor=%s",
                    order["id"],
                    mail.amount,
                )
                continue
            if decision == "ambiguous":
                # Segura sem marcar: dentro da carência o quadro pode
                # se resolver (pedido errado expira/cancela); depois,
                # marca e alerta o dono com todos os relacionados
                # (pendentes e encerrados recentes de mesmo valor).
                if now - mail.date_ts <= UNMATCHED_GRACE:
                    logger.warning(
                        "Pagamento USDT ambíguo segurado | valor=%s pedidos=%s",
                        mail.amount,
                        [o["id"] for o in related],
                    )
                    continue
                if await db.mark_binance_email(mail.key, None, "ambiguous"):
                    await _notify_owners(
                        bot,
                        config,
                        "<b>Pagamento USDT sem identificação</b>\n"
                        f"Valor: <b>{mail.amount} USDT</b>\n"
                        f"Pedidos com esse valor: {_orders_line(related)}\n\n"
                        "Não deu para confirmar quem pagou (valor repetido "
                        "ou pagador diferente do informado). Nada foi "
                        "creditado. Confira na Binance e credite o "
                        "cliente certo manualmente.",
                    )
            elif decision == "late":
                late = [order] if order is not None else related
                if await db.mark_binance_email(mail.key, None, "late"):
                    await _notify_owners(
                        bot,
                        config,
                        "<b>Pagamento USDT de pedido encerrado</b>\n"
                        f"Valor: <b>{mail.amount} USDT</b>\n"
                        f"Pedidos: {_orders_line(late)}\n\n"
                        "O pagamento chegou depois que o pedido expirou ou foi "
                        "cancelado. Se for desse cliente, credite manualmente.",
                    )
            else:
                await db.mark_binance_email(mail.key, None, "unrelated")

    credited = 0
    for mail, order in to_fulfill:
        order_id = int(order["id"])
        try:
            result = await delivery.fulfill_order(order_id)
        except Exception:  # noqa: BLE001
            # Um pedido quebrado não trava os outros nem perde o
            # e-mail: sem marcar, o próximo poll tenta de novo.
            logger.exception(
                "Entrega Binance falhou pedido=%s; e-mail não marcado, "
                "será reprocessado", order_id,
            )
            continue
        if result is False:
            logger.warning(
                "Entrega Binance não concluiu pedido=%s; e-mail não "
                "marcado como credited", order_id,
            )
            continue
        try:
            if await db.mark_binance_email(mail.key, order_id, "credited"):
                credited += 1
        except Exception:  # noqa: BLE001
            # Entregue mas não marcado: próximo poll vê o pedido fora
            # de pendente e não credita de novo.
            logger.exception(
                "Falha ao marcar e-mail Binance credited pedido=%s", order_id
            )
    return credited


async def watch_binance_payments(
    bot: Bot,
    db: Database,
    config: Config,
    delivery: DeliveryService,
) -> None:
    """Confere a caixa de entrada enquanto houver recargas USDT pendentes."""
    last_error = ""
    while True:
        try:
            await process_inbox(bot, db, config, delivery)
            last_error = ""
        except BinanceMailError as exc:
            if str(exc) != last_error:
                logger.warning("Leitura do e-mail de pagamentos falhou: %s", exc)
                last_error = str(exc)
        except Exception:  # noqa: BLE001
            logger.exception("Erro no monitor de pagamentos USDT por e-mail")
        await asyncio.sleep(POLL_INTERVAL)
