"""Entrega automática de produtos após confirmação de pagamento.

Este módulo é chamado tanto pelo webhook do Mercado Pago quanto pela
verificação manual ("Já paguei"). É idempotente: um pedido já entregue
não é entregue novamente.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from aiogram import Bot

from app import texts
from app.announcements import announce_purchase
from app.config import Config
from app.database import Database
from app.keyboards.inline import add_group_button, back_home
from app.api_orders import TOKEN_DELIVERIES, ApiOrders
from app.ob56 import AVISO_OB56, eh_entrega_like, likes_desligados
from app.services.autolike import AutoLikeApi
from app.services.ffhub_shop import FFHubShopApi
from app.services.passe import PasseApi
from app.utils import format_price

logger = logging.getLogger(__name__)


class DeliveryService:
    def __init__(
        self,
        bot: Bot,
        db: Database,
        config: Config,
        autolike: AutoLikeApi,
        passe: PasseApi,
        ffhub_shop: FFHubShopApi | None = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.config = config
        self.autolike = autolike
        self.passe = passe
        # Webhook, monitor e botão "Já paguei" podem chamar ao mesmo tempo.
        self._locks: dict[int, asyncio.Lock] = {}
        # Aviso OB56 uma vez por pedido/processo (webhook+polling repetem).
        self._ob56_notified: set[int] = set()
        self.api_orders = (
            ApiOrders(bot, db, config, ffhub_shop) if ffhub_shop else None
        )

    async def _remove_payment_message(self, order: dict) -> None:
        chat_id = order.get("payment_chat_id")
        message_id = order.get("payment_message_id")
        if chat_id is None or message_id is None:
            return

        try:
            await self.bot.delete_message(
                chat_id=int(chat_id),
                message_id=int(message_id),
            )
            logger.info(
                "Mensagem PIX removida após aprovação | pedido=%s",
                order.get("id"),
            )
            await self.db.clear_order_payment_message(int(order["id"]))
        except Exception:  # noqa: BLE001
            logger.exception(
                "Não foi possível remover mensagem PIX | pedido=%s chat=%s msg=%s",
                order.get("id"),
                chat_id,
                message_id,
            )

    async def fulfill_order(self, order_id: int) -> bool:
        """Entrega o pedido. Retorna True se entregue com sucesso.

 Idempotente: se já entregue, retorna True sem reenviar. Um pedido é
 processado por vez, para não entregar (ou anunciar) em dobro.
 """
        lock = self._locks.setdefault(int(order_id), asyncio.Lock())
        async with lock:
            return await self._fulfill_order(int(order_id))

    async def _fulfill_order(self, order_id: int) -> bool:
        order = await self.db.get_order(order_id)
        if not order:
            logger.warning("fulfill_order: pedido %s não encontrado", order_id)
            return False

        # fulfill_order só é chamado após pagamento aprovado (ou saldo interno).
        # Portanto, se houver QR Code salvo, remove a mensagem antes da entrega.
        await self._remove_payment_message(order)

        if order["status"] == "delivered":
            return True

        product = self.config.products.get(order["product_code"])
        if not product:
            logger.error("Produto desconhecido no pedido %s", order_id)
            await self._notify_failure(order)
            return False

        # Trava OB56: produto de like não entrega/ativa com a API
        # desligada. Auto Like pago fica guardado em awaiting_id
        # (sem enviar, sem descontar dia) e o cliente reenvia o ID
        # quando religar; VIP/aluguel/legado não ativam para não
        # queimar dias — pedido continua paid, sem débito novo.
        # Diamantes/passe/presentes/saldo/revenda não entram aqui.
        ob56 = likes_desligados() and eh_entrega_like(product.delivery)
        if ob56 and product.delivery not in {
            "ffhub_autolike",
            "ffhub_like_once",
            "autosystem_autolike",
            "likesystem_2k",
            "autolike720",
            "autolike2220",
        }:
            await self._notify_ob56(order)
            return False

        # Anuncia só na primeira confirmação, não a cada nova verificação.
        first_time = order["status"] in {"pending", "paid", "expired"}
        try:
            if first_time and not ob56:
                await announce_purchase(
                    self.bot,
                    self.db,
                    order,
                    product.title,
                    product.delivery,
                    config=self.config,
                )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao anunciar compra do pedido %s", order_id)

        # Produtos da API de produtos (presentes / diamantes / Snickers).
        if product.delivery == "api_gift" or product.delivery in TOKEN_DELIVERIES:
            if not self.api_orders:
                logger.error("API de produtos não inicializada pedido=%s", order_id)
                await self._notify_failure(order)
                return False
            if product.delivery == "api_gift":
                return await self.api_orders.deliver_gift(order)
            return await self.api_orders.ask_token(order)

        # Auto Likes pagos: o pagamento libera a etapa de informar o UID.
        if product.delivery in {
            "ffhub_autolike",
            "ffhub_like_once",
            "autosystem_autolike",
            "likesystem_2k",
            "autolike720",
            "autolike2220",
        }:
            if order["status"] in {"awaiting_id", "active"}:
                return True
            await self.db.update_order_status(order_id, "awaiting_id")
            days = int(order.get("plan_days") or product.days or 0)
            if ob56:
                prompt = (
                    AVISO_OB56
                    + "\n\nSeu pagamento está <b>guardado</b> neste pedido "
                    f"(<code>#{order_id}</code>): nenhum dia foi descontado. "
                    "Quando o serviço voltar, envie aqui o <b>ID</b> da "
                    "conta que vai receber os likes para ativar."
                )
            elif product.delivery == "likesystem_2k":
                prompt = (
                    "<b>Pagamento confirmado!</b>\n\n"
                    "Seus <b>2.000 likes</b> estão prontos para envio.\n\n"
                    "Agora envie somente o <b>ID</b> da conta que vai receber "
                    "os likes."
                )
            elif product.delivery in {"autolike720", "autolike2220"}:
                plano = "720" if product.delivery == "autolike720" else "2220"
                prompt = (
                    "<b>Pagamento confirmado!</b>\n\n"
                    f"Seu <b>Auto Like {plano}</b> está liberado.\n"
                    f"Período: <b>{days} dias</b> · envio diário às "
                    "<b>13:01</b> (horário de Brasília).\n\n"
                    "Agora envie somente o <b>ID</b> da conta que vai receber "
                    "os likes. Depois acompanhe cada envio em "
                    "<b>Meus envios</b>."
                )
            elif product.delivery == "ffhub_like_once":
                prompt = texts.LIKE2_SINGLE_ASK_ID
            elif product.delivery == "autosystem_autolike":
                prompt = (
                    "<b>Pagamento confirmado!</b>\n\n"
                    "Seu <b>Auto Like 220</b> está liberado.\n"
                    f"Período: <b>{days} dias</b>\n\n"
                    "Agora envie somente o <b>ID</b> da conta que vai receber "
                    "os likes."
                )
            else:
                prompt = (
                    "<b>Pagamento confirmado!</b>\n\n"
                    "Seu <b>Auto Like 500</b> está liberado.\n"
                    f"Período: <b>{days} dias</b>\n\n"
                    "Agora envie somente o <b>ID</b> da conta que vai receber "
                    "os likes."
                )
            try:
                await self.bot.send_message(
                    order["user_id"],
                    prompt,
                    reply_markup=back_home(),
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Falha ao solicitar ID do pedido %s", order_id
                )
            return True

        if product.delivery == "balance_topup":
            try:
                amount = Decimal(str(order["amount"])).quantize(Decimal("0.01"))
                amount_cents = int((amount * 100).to_integral_value())
                new_balance = await self.db.credit_wallet(
                    int(order["user_id"]),
                    amount_cents,
                    order_id=order_id,
                    description=(
                        "Recarga via Binance"
                        if order.get("paid_with") == "binance"
                        else "Recarga via PIX"
                    ),
                )
                await self.db.update_order_status(order_id, "delivered")
                await self.bot.send_message(
                    int(order["user_id"]),
                    "<b>SALDO ADICIONADO</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"Crédito: <b>R$ {format_price(amount)}</b>\n"
                    f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>",
                    reply_markup=back_home(),
                )
                return True
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao creditar saldo pedido %s", order_id)
                await self._notify_failure(order)
                return False

        if product.delivery == "reseller_access":
            try:
                await self.db.activate_reseller(
                    int(order["user_id"]),
                    order_id=order_id,
                )
                await self.db.update_order_status(order_id, "delivered")
                await self.bot.send_message(
                    int(order["user_id"]),
                    "<b>REVENDA ATIVADA!</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "Sua conta agora recebe automaticamente os preços de "
                    "revendedor nos produtos elegíveis.\n\n"
                    "Abra o menu e toque em <b>Revenda</b> para acessar sua área.",
                    reply_markup=back_home(),
                )
                return True
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao ativar revendedor pedido %s", order_id)
                await self._notify_failure(order)
                return False

        if product.delivery == "vip_access":
            try:
                days = int(order.get("plan_days") or product.days or 30)
                # Crash entre estender e marcar delivered: o registro em
                # payments (order_id UNIQUE) prova que já estendeu uma vez.
                ja_registrado = await self.db.payment_for_order(order_id)
                if ja_registrado:
                    vip = await self.db.get_vip(int(order["user_id"])) or {
                        "expires_at": ja_registrado.get("expires_at") or 0
                    }
                else:
                    vip = await self.db.extend_vip(
                        int(order["user_id"]),
                        days,
                        int(order["user_id"]),
                    )
                await self.db.update_order_status(order_id, "delivered")
                expires_at = int(vip.get("expires_at") or 0)
                try:
                    await self.db.record_payment(
                        "vip",
                        int(order["user_id"]),
                        int(round(float(order.get("amount") or 0) * 100)),
                        days=days,
                        expires_at=expires_at,
                        method=str(order.get("paid_with") or "pix"),
                        order_id=order_id,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Falha ao registrar pagamento do VIP %s", order_id)
                until = (
                    datetime.fromtimestamp(
                        expires_at, ZoneInfo("America/Sao_Paulo")
                    ).strftime("%d/%m/%Y %H:%M")
                    if expires_at
                    else "Permanente"
                )
                await self.bot.send_message(
                    int(order["user_id"]),
                    "<b>VIP ATIVADO!</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "Agora você pode usar <code>/like</code> sem o limite semanal.\n"
                    "Envie para quantos IDs quiser, até 10 por comando:\n"
                    "<code>/like ID1 ID2 ID3</code>\n"
                    f"Validade: <b>{until}</b>",
                    reply_markup=back_home(),
                )
                return True
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao ativar VIP pedido %s", order_id)
                await self._notify_failure(order)
                return False

        if product.delivery == "bot_rental":
            try:
                days = int(order.get("plan_days") or product.days or 30)
                rental_id = await self.db.create_bot_rental(
                    order_id,
                    int(order["user_id"]),
                    days=days,
                )
                await self.db.update_order_status(order_id, "delivered")
                try:
                    rental = await self.db.get_bot_rental(rental_id)
                    await self.db.record_payment(
                        "rental",
                        int(order["user_id"]),
                        int(round(float(order.get("amount") or 0) * 100)),
                        days=days,
                        expires_at=int(rental["expires_at"]) if rental else 0,
                        method=str(order.get("paid_with") or "pix"),
                        order_id=order_id,
                        ref_id=rental_id,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Falha ao registrar pagamento do aluguel %s", order_id)
                me = await self.bot.get_me()
                add_url = (
                    f"https://t.me/{me.username}?startgroup=rent_{rental_id}"
                )
                await self.bot.send_message(
                    int(order["user_id"]),
                    "<b>ALUGUEL CONFIRMADO!</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"Período: <b>{days} dias</b>\n"
                    "Licença: <b>1 grupo</b>\n"
                    f"Código da licença: <code>#{rental_id}</code>\n\n"
                    "Agora toque no botão abaixo, escolha o seu grupo e adicione "
                    "o Aurora System. A licença será vinculada automaticamente.\n\n"
                    "Se o Telegram não enviar a ativação sozinho, use no grupo:\n"
                    f"<code>/ativarbot {rental_id}</code>",
                    reply_markup=add_group_button(add_url),
                )
                return True
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao criar aluguel pedido %s", order_id)
                await self._notify_failure(order)
                return False

        # Claim atômico antes do envio externo: crash no meio deixa o
        # pedido em 'sending' pra análise, nunca reenvia no escuro.
        claimed = False
        for from_status in ("pending", "paid", "expired"):
            if await self.db.transition_order_status(
                order_id, from_status, "sending"
            ):
                claimed = True
                break
        if not claimed:
            fresh = await self.db.get_order(order_id) or order
            return fresh.get("status") == "delivered"

        game_id = order["game_id"]
        try:
            if product.delivery == "passe":
                result = await self.passe.send_passe(game_id)
            elif product.delivery == "autolike":
                result = await self.autolike.add_auto(game_id, days=product.days)
            else:
                logger.error("Tipo de entrega desconhecido: %s", product.delivery)
                await self._notify_failure(order)
                return False
        except Exception:  # noqa: BLE001
            logger.exception("Erro na entrega do pedido %s", order_id)
            await self._notify_failure(order)
            return False

        if not result.ok:
            logger.error(
                "Entrega falhou pedido %s: status=%s data=%s err=%s",
                order_id,
                result.status,
                result.data,
                result.error,
            )
            await self.db.update_order_status(order_id, "failed", str(result.data))
            await self._notify_failure(order)
            return False

        await self.db.update_order_status(order_id, "delivered", str(result.data))
        # Dá baixa no estoque (ignorado quando ilimitado/-1)
        await self.db.decrement_stock(order["product_code"])
        await self._notify_success(order, product, result.data)
        return True

    async def _notify_ob56(self, order: dict) -> None:
        """Aviso OB56 ao cliente, uma vez por pedido neste processo."""
        order_id = int(order["id"])
        if order_id in self._ob56_notified:
            return
        self._ob56_notified.add(order_id)
        try:
            await self.bot.send_message(
                int(order["user_id"]),
                AVISO_OB56
                + f"\n\nSeu pedido <code>#{order_id}</code> está guardado "
                "e nenhum dia foi descontado. Quando o serviço voltar, "
                "toque em <b>Já paguei / verificar</b> ou fale com o "
                "suporte informando o número do pedido.",
                reply_markup=back_home(),
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "Falha ao avisar OB56 ao usuário %s", order.get("user_id")
            )

    async def _notify_success(self, order: dict, product, data: dict) -> None:
        # Não repassa mensagens da integração ao cliente.
        detail = ""
        try:
            if product.delivery == "passe":
                text = texts.DELIVERY_SUCCESS_PASSE.format(
                    game_id=order["game_id"], detail=detail
                )
            else:
                text = texts.DELIVERY_SUCCESS_AUTOLIKE.format(
                    game_id=order["game_id"], days=product.days, detail=detail
                )
            await self.bot.send_message(
                order["user_id"], text, reply_markup=back_home()
            )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao notificar sucesso ao usuário %s", order["user_id"])

    async def _notify_failure(self, order: dict) -> None:
        try:
            await self.bot.send_message(
                order["user_id"],
                texts.DELIVERY_FAILED.format(
                    game_id=order["game_id"], order_id=order["id"]
                ),
                reply_markup=back_home(),
            )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao notificar erro ao usuário %s", order["user_id"])

        # Notifica admins
        for admin_id in self.config.admin_ids:
            try:
                await self.bot.send_message(
                    admin_id,
                    f"<b>Entrega falhou</b>\n"
                    f"Pedido #{order['id']}\n"
                    f"Usuário: <code>{order['user_id']}</code>\n"
                    f"Produto: {order['product_code']}\n"
                    f"ID jogo: <code>{order['game_id']}</code>",
                )
            except Exception:  # noqa: BLE001
                pass
