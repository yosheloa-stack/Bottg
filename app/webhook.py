"""Servidor HTTP para notificações do Mercado Pago + núcleo de confirmação.

Segurança (auditoria Bottg 2026-12-15):

- Só POST processa; GET responde 405.
- Com ``config.mp_webhook_secret`` configurado, a assinatura HMAC
  ``x-signature`` é validada (manifest do MP); inválida = 401 e nada
  é processado. Sem segredo, NÃO quebra o Pix atual: aceita, loga
  alerta e expõe ``app["mp_webhook_secret_missing"]`` /
  ``payment_boot_warnings`` para o boot avisar o dono.
- O corpo do webhook nunca é confiável: status, valor, moeda e
  ``external_reference`` são reconsultados no MP e conferidos contra
  o pedido antes de entregar. Divergência não entrega e alerta o dono.
- Refund/chargeback/cancelamento pós-entrega: registra, alerta o dono
  e nunca entrega de novo. Estorno automático não existe.
- A transição ``pending/expired -> paid`` é atômica
  (``db.transition_order_status``) antes de entregar, para webhook,
  polling e botão "Já paguei" não entregarem em dobro. Duplicado de
  ``payment_id`` UNIQUE (IntegrityError) é tratado como já processado.
- ``PendingPaymentPoller`` faz rodízio/paginação (sem fome com mais de
  100 pendentes), expira pendente sem ``payment_id`` e pendente vencido
  (30 min, igual à cobrança), e usa o mesmo núcleo de confirmação.
  O ``bot.py`` deve usá-lo no lugar do loop atual (ver relatório).
"""
from __future__ import annotations

import html
import logging
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

from aiohttp import web

from app.services.payments.base import PaymentStatus
from app.services.payments.mercadopago import (
    PIX_EXPIRATION_SECONDS,
    PaymentDetails,
    verify_approved_payment,
    verify_webhook_signature,
)

if TYPE_CHECKING:  # evita importar aiogram/banco só para o webhook
    from app.config import Config
    from app.database import Database
    from app.delivery import DeliveryService
    from app.services.payments.base import PaymentGateway

logger = logging.getLogger(__name__)

# Carência após os 30 min antes de o polling marcar expirado localmente
# (pagamento aprovado atrasado ainda entrega pelo webhook/Já paguei).
LOCAL_EXPIRY_GRACE_SECONDS = 120
# Pendente sem payment_id (crash entre criar pedido e gerar PIX) expira.
NO_PAYMENT_ID_EXPIRY_SECONDS = PIX_EXPIRATION_SECONDS

OwnerAlert = Callable[[str], Awaitable[None]]

_DELIVERED_LIKE = {"delivered", "awaiting_id", "active", "sending", "reserved"}

# Só estes status locais podem disparar entrega num PIX aprovado.
# Qualquer outro (delivered, refunded, partial, cancelled, review,
# failed, active, awaiting_id, sending, reserved, processing...) já
# foi processado/encerrado: retorna "already" SEM chamar o fulfill,
# para webhook/polling/"Já paguei" nunca reentregarem nem recreditarem.
_DELIVERABLE = {"pending", "expired", "paid"}


def payment_boot_warnings(config: Any, gateway: Any) -> list[str]:
    """Avisos de boot para o dono (sem segredos). Coordenador: logar/alertar."""
    warnings: list[str] = []
    if not str(getattr(config, "mp_webhook_secret", "") or "").strip():
        warnings.append(
            "MERCADOPAGO_WEBHOOK_SECRET ausente: webhook do MP aceito sem "
            "assinatura. Configurar o segredo no painel do MP e no ambiente."
        )
    if not str(getattr(config, "webhook_public_url", "") or "").strip():
        warnings.append(
            "WEBHOOK_PUBLIC_URL ausente: webhook do MP sem URL pública; "
            "confirmação fica no polling/Já paguei."
        )
    gateway_warnings = getattr(gateway, "boot_warnings", None)
    if gateway_warnings:
        for warning in gateway_warnings:
            if warning not in warnings:
                warnings.append(warning)
    return warnings


def _is_integrity_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    return "integrity" in name or "unique constraint" in text or "duplicate" in text


async def _record_event(db: Any, order: dict, event: str, detail: str) -> None:
    """Registra evento de pagamento se o banco tiver suporte; senão só log.

    Coordenador (db.py): criar ``record_payment_event(order_id, event,
    detail)`` — ver relatório. Sem ele, nada quebra.
    """
    recorder = getattr(db, "record_payment_event", None)
    if recorder is not None:
        try:
            await recorder(int(order["id"]), event, detail[:500])
            return
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao registrar evento %s pedido=%s", event, order.get("id"))
    logger.warning(
        "Evento de pagamento pedido=%s evento=%s detalhe=%s",
        order.get("id"), event, detail[:300],
    )


class _Alerter:
    """Alerta o dono uma vez por (pedido, evento, pagamento)."""

    def __init__(
        self,
        config: Any,
        delivery: Any,
        owner_alert: OwnerAlert | None = None,
    ) -> None:
        self._config = config
        self._delivery = delivery
        self._owner_alert = owner_alert
        self._sent: set[tuple[int, str, str]] = set()

    async def alert(self, order: dict, event: str, text: str) -> None:
        key = (int(order.get("id") or 0), event, str(order.get("payment_id") or ""))
        if key in self._sent:
            return
        self._sent.add(key)
        logger.warning("Alerta dono pedido=%s evento=%s", key[0], event)
        if self._owner_alert is not None:
            try:
                await self._owner_alert(text)
                return
            except Exception:  # noqa: BLE001
                logger.exception("Falha no callback de alerta ao dono")
        bot = getattr(self._delivery, "bot", None)
        admin_ids = getattr(self._config, "admin_ids", None) or []
        if bot is None:
            logger.warning("Sem bot para alertar o dono: %s", text[:300])
            return
        for admin_id in admin_ids:
            try:
                await bot.send_message(int(admin_id), text)
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao alertar dono %s", admin_id)


async def _transition(db: Any, order_id: int, from_status: str, to_status: str,
                      info: str | None = None) -> bool:
    transition = getattr(db, "transition_order_status", None)
    if transition is None:
        await db.update_order_status(order_id, to_status, info)
        return True
    try:
        return bool(await transition(order_id, from_status, to_status, info))
    except TypeError:
        return bool(await transition(order_id, from_status, to_status))


async def handle_payment_update(
    db: Any,
    gateway: Any,
    delivery: Any,
    order: dict,
    payment_id: str,
    *,
    alerter: _Alerter | None = None,
    config: Any = None,
) -> str:
    """Núcleo único: webhook, polling e "Já paguei" devem chamar isto.

    Retorna o desfecho: delivered|already|pending|expired|mismatch|
    refunded|unknown|not_found, ou o status real do pedido quando a
    entrega foi tentada e não concluiu (failed|review|sending|...).
    """
    if alerter is None:
        alerter = _Alerter(config, delivery)
    order_id = int(order["id"])
    status_local = str(order.get("status") or "")

    get_details = getattr(gateway, "get_payment_details", None)
    if get_details is not None:
        details: PaymentDetails = await get_details(str(payment_id))
    else:  # gateway antigo/efi: só status, sem conferência de valor
        raw = await gateway.get_status(str(payment_id))
        details = PaymentDetails(payment_id=str(payment_id), status=raw)

    # ---- refund / chargeback / cancelamento --------------------------
    if details.is_refund_or_chargeback or (
        details.status == PaymentStatus.CANCELLED
        and status_local in _DELIVERED_LIKE
    ):
        event = "chargeback" if "charged" in (
            details.raw_status + details.status_detail
        ) else "refunded"
        detail = (
            f"MP status={details.raw_status or details.status.value} "
            f"detail={details.status_detail} pagamento={payment_id} "
            f"status_local={status_local}"
        )
        await _record_event(db, order, event, detail)
        await alerter.alert(
            order, event,
            "<b>Pagamento estornado/contestado no Mercado Pago</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Pedido: <code>#{order_id}</code>\n"
            f"Produto: <code>{html.escape(str(order.get('product_code') or ''))}</code>\n"
            f"Valor: <b>R$ {html.escape(str(order.get('amount') or ''))}</b>\n"
            f"Status local: <code>{html.escape(status_local)}</code>\n"
            f"MP: <code>{html.escape(details.raw_status or details.status.value)}"
            f"{'/' + html.escape(details.status_detail) if details.status_detail else ''}</code>\n\n"
            "Nada foi entregue de novo. Se já tinha entregue, decida "
            "manualmente (revogar acesso / falar com o cliente). "
            "Nenhum estorno automático foi feito.",
        )
        if status_local == "pending":
            await _transition(db, order_id, "pending", "expired", f"MP {event}")
        return "refunded"

    # ---- aprovado: conferir antes de entregar ------------------------
    if details.status == PaymentStatus.APPROVED:
        if status_local not in _DELIVERABLE:
            logger.info(
                "Pedido %s aprovado no MP mas status local=%s: "
                "já processado/encerrado, sem reentregar",
                order_id, status_local,
            )
            return "already"
        check = verify_approved_payment(details, order)
        for warning in check.warnings:
            logger.info("Pedido %s: %s", order_id, warning)
        if not check.ok:
            detail = "; ".join(check.problems)
            await _record_event(db, order, "amount_mismatch", detail)
            await alerter.alert(
                order, "amount_mismatch",
                "<b>Pagamento aprovado DIVERGENTE — não entregue</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Pedido: <code>#{order_id}</code>\n"
                f"Valor do pedido: <b>R$ {html.escape(str(order.get('amount') or ''))}</b>\n"
                f"Divergência: {html.escape(detail)}\n\n"
                "Confira no painel do Mercado Pago antes de liberar "
                "qualquer coisa para este cliente.",
            )
            return "mismatch"
        # Claim atômico antes de entregar (crash entregar->marcar não
        # pode entregar de novo: quem perdeu o claim só re-chama o
        # fulfill idempotente da entrega).
        if status_local in {"pending", "expired"}:
            claimed = await _transition(
                db, order_id, status_local, "paid", "PIX aprovado (MP conferido)"
            )
            if not claimed:
                fresh = await db.get_order(order_id) if hasattr(db, "get_order") else None
                fresh_status = str((fresh or {}).get("status") or "")
                if fresh_status not in _DELIVERABLE:
                    # Outro processo já entregou/encerrou (ou sumiu):
                    # não chama o fulfill de novo no escuro.
                    return "already"
                # Claim perdido mas pedido ainda entregável (ex.: paid
                # por quem caiu antes de entregar): fulfill é
                # idempotente e serializado por pedido na entrega.
        try:
            result = await delivery.fulfill_order(order_id)
        except Exception as exc:  # noqa: BLE001
            if _is_integrity_error(exc):
                logger.info("Pedido %s já processado (duplicado): %s", order_id, exc)
                return "already"
            raise
        if result is False:
            # Propaga o resultado real: pagamento aprovado NÃO é
            # "delivered" se a entrega falhou/foi para análise.
            fresh = await db.get_order(order_id) if hasattr(db, "get_order") else None
            fresh_status = str((fresh or {}).get("status") or "")
            if fresh_status and fresh_status not in _DELIVERABLE:
                return fresh_status
            return "failed"
        return "delivered"

    # ---- terminais sem entrega ---------------------------------------
    if details.status in (
        PaymentStatus.EXPIRED, PaymentStatus.CANCELLED, PaymentStatus.REJECTED,
    ):
        if status_local == "pending":
            await _transition(
                db, order_id, "pending", "expired",
                f"MP {details.raw_status or details.status.value}",
            )
            return "expired"
        return "already" if status_local in _DELIVERED_LIKE else "expired"

    if details.status == PaymentStatus.PENDING:
        age = int(time.time()) - int(order.get("created_at") or time.time())
        if status_local == "pending" and age > (
            PIX_EXPIRATION_SECONDS + LOCAL_EXPIRY_GRACE_SECONDS
        ):
            await _transition(db, order_id, "pending", "expired", "PIX vencido (30 min)")
            return "expired"
        return "pending"
    return "unknown"


class PendingPaymentPoller:
    """Polling de PIX pendentes com rodízio (sem fome >100 pendentes).

    Uso no bot.py (coordenador): criar uma vez e chamar ``run_once()``
    em loop com o espaçamento/backoff 429 já existentes, ou ``run()``.
    """

    def __init__(
        self,
        db: Any,
        gateway: Any,
        delivery: Any,
        *,
        config: Any = None,
        owner_alert: OwnerAlert | None = None,
        page_size: int = 100,
        call_spacing: float = 0.5,
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.delivery = delivery
        self.page_size = max(1, int(page_size))
        self.call_spacing = call_spacing
        self._offset = 0
        self._alerter = _Alerter(config, delivery, owner_alert)

    async def _fetch_page(self) -> list[dict]:
        pending = getattr(self.db, "pending_orders", None)
        if pending is not None:
            try:
                rows = await pending(limit=self.page_size, offset=self._offset)
            except TypeError:
                # db atual sem offset: busca janela maior e fatia com
                # rodízio local (coordenador adiciona offset — relatório).
                rows_all = await pending(limit=max(self.page_size * 10, 1000))
                if self._offset >= len(rows_all):
                    self._offset = 0
                rows = rows_all[self._offset:self._offset + self.page_size]
                self._offset += len(rows)
                if len(rows) < self.page_size:
                    self._offset = 0
                return rows
            self._offset += len(rows)
            if len(rows) < self.page_size:
                self._offset = 0
            return rows
        return []

    async def _expire_without_payment_id(self) -> int:
        """Pendente sem payment_id não fica preso para sempre."""
        now = int(time.time())
        finder = getattr(self.db, "pending_orders_without_payment", None)
        if finder is not None:
            rows = await finder(
                limit=self.page_size,
                older_than=now - NO_PAYMENT_ID_EXPIRY_SECONDS,
            )
        elif hasattr(self.db, "orders_with_status"):
            rows = [
                row for row in await self.db.orders_with_status("pending", limit=1000)
                if not row.get("payment_id")
                and now - int(row.get("created_at") or now)
                > NO_PAYMENT_ID_EXPIRY_SECONDS
            ]
        else:
            return 0
        expired = 0
        for row in rows:
            if await _transition(
                self.db, int(row["id"]), "pending", "expired",
                "sem payment_id (PIX nunca gerado)",
            ):
                expired += 1
        return expired

    async def run_once(self) -> dict[str, int]:
        import asyncio

        outcomes: dict[str, int] = {}
        await self._expire_without_payment_id()
        for order in await self._fetch_page():
            if getattr(self.gateway, "rate_limited", False):
                break
            payment_id = order.get("payment_id")
            if not payment_id:
                continue
            try:
                outcome = await handle_payment_update(
                    self.db, self.gateway, self.delivery, order,
                    str(payment_id), alerter=self._alerter,
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Falha ao confirmar PIX do pedido %s", order.get("id")
                )
                outcome = "error"
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if self.call_spacing:
                await asyncio.sleep(self.call_spacing)
        return outcomes

    async def run(self, interval: float = 8.0) -> None:
        import asyncio

        while True:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001
                logger.exception("Erro no monitor de pagamentos Mercado Pago")
            await asyncio.sleep(interval)


def build_webhook_app(
    config: "Config",
    db: "Database",
    gateway: "PaymentGateway",
    delivery: "DeliveryService",
    *,
    owner_alert: OwnerAlert | None = None,
) -> web.Application:
    app = web.Application()
    secret = str(getattr(config, "mp_webhook_secret", "") or "").strip()
    # Flags para o coordenador alertar o dono no boot.
    app["mp_webhook_secret_missing"] = not bool(secret)
    app["mp_boot_warnings"] = payment_boot_warnings(config, gateway)
    alerter = _Alerter(config, delivery, owner_alert)
    warned_missing_secret = False

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def method_not_allowed(_: web.Request) -> web.Response:
        return web.json_response(
            {"error": "method_not_allowed"}, status=405,
            headers={"Allow": "POST"},
        )

    async def payment_webhook(request: web.Request) -> web.Response:
        nonlocal warned_missing_secret
        query = dict(request.query)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}

        payment_id = await gateway.parse_webhook(query, body)

        if secret:
            ok, reason = verify_webhook_signature(
                secret,
                request.headers.get("x-signature"),
                request.headers.get("x-request-id"),
                query.get("data.id") or payment_id,
            )
            if not ok:
                logger.warning(
                    "Webhook MP rejeitado (assinatura: %s)", reason
                )
                return web.json_response({"error": "invalid_signature"}, status=401)
        elif not warned_missing_secret:
            warned_missing_secret = True
            logger.warning(
                "Webhook MP sem MERCADOPAGO_WEBHOOK_SECRET: aceitando sem "
                "assinatura (status reconsultado no MP). Configure o segredo."
            )

        if not payment_id:
            # Notificação irrelevante (ex: merchant_order) — 200 mesmo assim.
            return web.json_response({"received": True})

        logger.info("Webhook de pagamento recebido para %s", payment_id)
        try:
            order = await db.get_order_by_payment(payment_id)
        except Exception as exc:  # noqa: BLE001
            if _is_integrity_error(exc):
                return web.json_response({"received": True, "already": True})
            raise
        if not order:
            logger.warning(
                "Webhook: pedido não encontrado para pagamento %s", payment_id
            )
            return web.json_response({"received": True})

        outcome = await handle_payment_update(
            db, gateway, delivery, order, str(payment_id), alerter=alerter
        )
        return web.json_response({"received": True, "outcome": outcome})

    app.router.add_get("/health", health)
    app.router.add_post(config.payment_webhook_path, payment_webhook)
    app.router.add_get(config.payment_webhook_path, method_not_allowed)
    return app


async def start_webhook_server(app: web.Application, config: "Config") -> web.AppRunner:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, config.webhook_host, config.webhook_port)
    await site.start()
    logger.info(
        "Webhook server ouvindo em %s:%s%s",
        config.webhook_host,
        config.webhook_port,
        config.payment_webhook_path,
    )
    return runner
