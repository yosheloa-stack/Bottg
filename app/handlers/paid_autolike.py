"""Ativação do Auto-Like Premium após confirmação do PIX."""
from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app import texts
from app.autolike_report import REGIONS, activation_text, send_fancy
from app.api_orders import TOKEN_DELIVERIES, ApiOrders, diamond_status_button
from app.config import Config
from app.database import Database
from app.keyboards.inline import back_home
from app.services.autosystem_likes import AutoSystemLikesApi
from app.services.ffhub_shop import FFHubShopApi, parse_like_delivery
from app.services.likesystem import LikeSystemApi
from app.utils import clean_game_id

logger = logging.getLogger(__name__)

router = Router(name="paid_autolike")


def _valid_uid(uid: str) -> bool:
    return uid.isdigit() and 8 <= len(uid) <= 11


@router.message(F.text)
async def receive_paid_autolike_uid(
    message: Message,
    db: Database,
    config: Config,
    ffhub_shop: FFHubShopApi,
    autosystem_likes_api: AutoSystemLikesApi,
    api_orders: ApiOrders,
    likesystem_api: LikeSystemApi,
) -> None:
    if not message.from_user or message.chat.type != "private":
        return

    order = await db.get_awaiting_id_order(message.from_user.id)
    if not order:
        return

    token_product = config.products.get(order["product_code"])
    if token_product and token_product.delivery in TOKEN_DELIVERIES:
        status = await message.reply("Processando seu pedido...")
        try:
            reply = await api_orders.submit_token(order, message.text or "")
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).exception(
                "Erro ao processar token do pedido %s", order["id"]
            )
            reply = (
                "Não foi possível processar o pedido agora. "
                "Nossa equipe foi avisada."
            )
        # Remove o token da conversa por segurança.
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass
        fresh = await db.get_order(int(order["id"])) or order
        markup = (
            diamond_status_button(int(order["id"]))
            if fresh.get("status") == "processing"
            else back_home()
        )
        try:
            if reply:
                await status.edit_text(reply, reply_markup=markup)
            else:
                await status.delete()
        except Exception:  # noqa: BLE001
            if reply:
                await message.answer(reply, reply_markup=markup)
        return

    uid = clean_game_id(message.text or "")
    if not _valid_uid(uid):
        await message.reply(
            "<b>ID inválido.</b>\n"
            "Envie somente o ID numérico da conta, com 8 a 11 dígitos."
        )
        return

    product = config.products.get(order["product_code"])
    if not product or product.delivery not in {
        "ffhub_autolike",
        "ffhub_like_once",
        "autosystem_autolike",
        "likesystem_2k",
    }:
        await db.update_order_status(order["id"], "failed")
        await message.reply(
            "Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return

    await db.set_order_game_id(order["id"], uid)

    if product.delivery in {"autosystem_autolike", "ffhub_autolike"}:
        # Antes de ativar, o cliente escolhe a região (servidor) da conta.
        await message.reply(
            "<b>Escolha a região da sua conta</b>\n"
            f"ID: <code>{uid}</code>\n\n"
            "Toque na sigla do servidor do seu Free Fire "
            "(ex.: BR = Brasil, IND = Índia).",
            reply_markup=_region_keyboard(int(order["id"])),
        )
        return

    if product.delivery == "likesystem_2k":
        if not await db.transition_order_status(
            int(order["id"]), "awaiting_id", "paid"
        ):
            return
        oid = order["id"]
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(text="Enviar agora", callback_data=f"ls2k:now:{oid}"),
        )
        kb.row(
            InlineKeyboardButton(
                text="Reservar para as 04:10", callback_data=f"ls2k:reserve:{oid}"
            ),
        )
        kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
        await message.reply(
            "<b>2000 LIKES</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"ID: <code>{uid}</code>\n"
            f"Pedido: <code>#{oid}</code>\n\n"
            "<b>Enviar agora</b> — os likes são enviados na hora.\n"
            "<b>Reservar para as 04:10</b> — envio programado no reset "
            "diário (horário de Brasília).\n\n"
            "Se o envio falhar, o valor volta para o seu saldo.",
            reply_markup=kb.as_markup(),
        )
        return

    if product.delivery == "ffhub_like_once":
        await db.update_order_status(order["id"], "paid")
        sending = await message.reply("Enviando seus likes...")
        result = await ffhub_shop.send_paid_likes(uid)

        if not result.ok:
            try:
                await sending.delete()
            except Exception:  # noqa: BLE001
                pass
            fresh = await db.get_order(int(order["id"])) or order
            # Estorna ao saldo quando é seguro; senão vai para análise.
            await api_orders.handle_failure(fresh, result, field="ID")
            return

        data = result.data if isinstance(result.data, dict) else {}
        parsed_like = parse_like_delivery(data)
        sent = parsed_like["sent"]
        sent_display = sent if sent is not None else "—"
        nick = parsed_like["nickname"]

        await db.update_order_status(order["id"], "delivered", str(data))
        await db.decrement_stock(order["product_code"])

        await sending.edit_text(
            "<b>LIKE2 ENVIADO</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Jogador: <b>{nick}</b>\n"
            f"ID: <code>{uid}</code>\n"
            f"Enviados: <b>+{sent_display}</b>\n\n"
            "Pedido concluído com sucesso.",
            reply_markup=back_home(),
        )
        return


async def _activate_autolike(
    message: Message,
    db: Database,
    config: Config,
    autosystem_likes_api: AutoSystemLikesApi,
    order: dict,
    uid: str,
    region: str,
) -> None:
    """Cria a assinatura (220 ou 500/1000) depois que a região foi escolhida."""
    user_id = int(order["user_id"])
    product = config.products.get(order["product_code"])
    if not product:
        await db.update_order_status(order["id"], "failed")
        await message.answer(
            "Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return
    days = int(order.get("plan_days") or product.days or 0)

    if product.delivery == "autosystem_autolike":
        if not 1 <= days <= 90:
            await db.update_order_status(order["id"], "failed")
            await message.reply(
                "O período deste pedido está inválido. Fale com o suporte."
            )
            return

        if not autosystem_likes_api.enabled:
            await db.update_order_status(order["id"], "failed")
            await message.reply(
                "O serviço não está configurado no momento. "
                "Fale com o suporte."
            )
            return

        await db.create_autosystem_autolike_subscription(
            order_id=order["id"],
            user_id=user_id,
            game_id=uid,
            days_total=days,
        )
        await db.set_autolike_region(order_id=order["id"], region=region)
        await db.update_order_status(order["id"], "active")
        await db.decrement_stock(order["product_code"])

        await send_fancy(
            message.bot,
            db,
            message.chat.id,
            activation_text(
                plan="220 LIKE",
                uid=uid,
                region=region,
                days=days,
                per_send="220 likes",
            ),
            reply_markup=back_home(),
        )
        return

    if not 1 <= days <= 365:
        await db.update_order_status(order["id"], "failed")
        await message.reply(
            "O período deste pedido está inválido. Fale com o suporte."
        )
        return

    await db.create_ffhub_autolike_subscription(
        order_id=order["id"],
        user_id=user_id,
        game_id=uid,
        days_total=days,
    )
    await db.set_autolike_region(order_id=order["id"], region=region)
    await db.update_order_status(order["id"], "active")

    await send_fancy(
        message.bot,
        db,
        message.chat.id,
        activation_text(
            plan="500/1000+ LIKE",
            uid=uid,
            region=region,
            days=days,
            per_send="500 a 1.000 likes",
        ),
        reply_markup=back_home(),
    )


def _region_keyboard(order_id: int) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=code, callback_data=f"alreg:{order_id}:{code}")
        for code in REGIONS
    ]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
    rows.append(
        [InlineKeyboardButton(text="Cancelar", callback_data="cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("alreg:"))
async def choose_autolike_region(
    callback: CallbackQuery,
    db: Database,
    config: Config,
    autosystem_likes_api: AutoSystemLikesApi,
) -> None:
    try:
        _, raw_order, region = (callback.data or "").split(":", 2)
        order_id = int(raw_order)
    except ValueError:
        await callback.answer()
        return
    region = region.upper()
    order = await db.get_order(order_id)
    if (
        region not in REGIONS
        or not order
        or int(order["user_id"]) != callback.from_user.id
        or order.get("status") != "awaiting_id"
        or not order.get("game_id")
    ):
        await callback.answer("Esse cadastro já foi concluído.")
        return

    await callback.answer(f"Região {region} selecionada")
    if not callback.message:
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    await _activate_autolike(
        callback.message,
        db,
        config,
        autosystem_likes_api,
        order,
        str(order["game_id"]),
        region,
    )


class Like2kFailure(Exception):
    """Falha no envio 2K já tratada (devolução ou análise).

    ``client_text`` é a mensagem pronta para o cliente, sem detalhe do
    provedor. ``kind``: "refunded" (valor devolvido) ou "review" (análise).
    """

    def __init__(self, kind: str, client_text: str) -> None:
        super().__init__(kind)
        self.kind = kind
        self.client_text = client_text


def _failure_is_definite(result) -> bool:
    """True quando dá para afirmar que nada foi enviado (devolve integral).

    Timeout/rede (status 0), 408, 429 e 5xx são incertos: o envio pode ter
    acontecido, então o pedido vai para análise em vez de estorno cego.
    """
    if getattr(result, "incerto", False):
        return False
    status = int(getattr(result, "status", 0) or 0)
    if status == 0 or status in {408, 429} or status >= 500:
        return False
    return True


async def _alert_2k_admins(bot: Bot, config, order: dict, detail: str) -> None:
    admin_ids = getattr(config, "admin_ids", ()) or ()
    for admin_id in admin_ids:
        try:
            await bot.send_message(
                int(admin_id),
                "<b>2000 Likes: pedido precisa de atenção</b>\n"
                f"Pedido: <code>#{order['id']}</code>\n"
                f"Cliente: <code>{order['user_id']}</code>\n"
                f"ID: <code>{order.get('game_id') or ''}</code>\n"
                f"Detalhe: <code>{html.escape(detail)[:500]}</code>\n\n"
                f"Resolver: <code>/reembolsar {order['id']}</code> ou "
                f"<code>/concluir {order['id']}</code>",
            )
        except Exception:  # noqa: BLE001
            pass


async def deliver_likesystem_2k(
    bot: Bot,
    db: Database,
    likesystem_api: LikeSystemApi,
    order: dict,
    config=None,
) -> str:
    """Envia 2.000 likes (500 por envio, em fila) e retorna o comprovante.

    Idempotente: a transição paid/reserved -> sending é atômica, então
    toque duplo, watcher e clique simultâneos nunca enviam duas vezes.
    Falha definitiva devolve o valor integral ao saldo (uma vez, via
    credit_wallet idempotente por pedido) e levanta Like2kFailure
    "refunded". Falha incerta marca review, avisa os donos e levanta
    Like2kFailure "review". O cliente nunca vê erro do provedor.
    """
    from decimal import Decimal

    from app.utils import format_price

    order_id = int(order["id"])
    uid = str(order["game_id"])
    claimed = False
    for from_status in ("paid", "reserved"):
        if await db.transition_order_status(order_id, from_status, "sending"):
            claimed = True
            break
    if not claimed:
        fresh = await db.get_order(order_id) or order
        raise Like2kFailure(
            "review" if fresh.get("status") == "review" else "refunded",
            "<b>Este pedido já foi processado.</b>\n\n"
            f"Pedido: <code>#{order_id}</code>\n"
            "Confira em <b>Meus pedidos</b>. Se algo estiver errado, "
            "fale com o suporte informando o número do pedido.",
        )

    likes_before = None
    nickname = "Jogador"
    try:
        info_before = await likesystem_api.player_info(uid)
        if info_before.ok and isinstance(info_before.data, dict):
            basic = info_before.data.get("basicInfo") or {}
            likes_before = basic.get("liked")
            nickname = str(basic.get("nickname") or nickname)
    except Exception:  # noqa: BLE001
        pass

    result = await likesystem_api.send_likes(uid, amount=2000)

    if not result.ok:
        detail = str(result.data or result.error or "")[:1000]
        logger.warning(
            "2K falhou pedido=%s status=%s erro=%s",
            order_id, result.status, result.error,
        )
        amount = Decimal(str(order.get("amount") or 0)).quantize(Decimal("0.01"))
        if _failure_is_definite(result):
            # Parcial confirmado (ex.: 1.000 de 2.000 e o painel travou):
            # devolve só a parte que faltou, proporcional aos likes.
            entregues = 0
            if isinstance(result.data, dict):
                try:
                    entregues = max(0, min(2000, int(
                        result.data.get("likes_sent") or 0)))
                except (TypeError, ValueError):
                    entregues = 0
            if entregues > 0:
                faltam = 2000 - entregues
                refund = (amount * Decimal(faltam) / Decimal(2000)).quantize(
                    Decimal("0.01"))
                cents = int((refund * 100).to_integral_value())
                new_balance = await db.credit_wallet(
                    int(order["user_id"]),
                    cents,
                    order_id=order_id,
                    description=(
                        f"Estorno parcial do pedido #{order_id} "
                        f"({entregues} de 2000 Likes entregues)"
                    ),
                )
                await db.update_order_status(order_id, "partial", detail)
                await db.decrement_stock(order["product_code"])
                fmt = lambda v: f"{int(v):,}".replace(",", ".")  # noqa: E731
                raise Like2kFailure(
                    "refunded",
                    "<b>Entrega parcial — 2000 LIKES</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"Pedido: <code>#{order_id}</code>\n"
                    f"ID: <code>{uid}</code>\n"
                    f"Likes entregues: <b>+{fmt(entregues)}</b>\n\n"
                    "Não foi possível completar os 2.000 agora. "
                    f"O valor proporcional aos {fmt(faltam)} likes que "
                    f"faltaram, <b>R$ {format_price(refund)}</b>, foi "
                    "devolvido ao seu saldo no bot.\n"
                    f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>",
                )
            cents = int((amount * 100).to_integral_value())
            new_balance = await db.credit_wallet(
                int(order["user_id"]),
                cents,
                order_id=order_id,
                description=f"Estorno do pedido #{order_id} (2000 Likes)",
            )
            await db.update_order_status(order_id, "refunded", detail)
            if (
                not likesystem_api.configured
                or getattr(result, "nao_configurado", False)
                or getattr(result, "credencial", False)
            ):
                await _alert_2k_admins(
                    bot, config, order,
                    "Usuário/senha do Like System ausentes ou recusados. "
                    "Confira em Painel do dono > Chaves e URLs > "
                    "Usuário Like System / Senha Like System.",
                )
            raise Like2kFailure(
                "refunded",
                "<b>Não foi possível enviar os 2.000 likes agora.</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Pedido: <code>#{order_id}</code>\n"
                f"ID: <code>{uid}</code>\n\n"
                f"O valor de <b>R$ {format_price(amount)}</b> foi devolvido "
                "integralmente ao seu saldo no bot.\n"
                f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>\n\n"
                "Você pode tentar a compra de novo quando quiser.",
            )
        await db.update_order_status(order_id, "review", detail)
        await _alert_2k_admins(bot, config, order, detail)
        raise Like2kFailure(
            "review",
            "<b>Seu pedido ficou em análise.</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Pedido: <code>#{order_id}</code>\n"
            f"ID: <code>{uid}</code>\n\n"
            "O envio não foi confirmado. Nossa equipe vai verificar e, "
            "se os likes não tiverem sido entregues, o valor volta para "
            "o seu saldo. Você será avisado aqui.",
        )

    data = result.data if isinstance(result.data, dict) else {}
    nickname = str(data.get("player_nickname") or nickname)

    likes_after = None
    try:
        info_after = await likesystem_api.player_info(uid)
        if info_after.ok and isinstance(info_after.data, dict):
            basic = info_after.data.get("basicInfo") or {}
            likes_after = basic.get("liked")
    except Exception:  # noqa: BLE001
        pass

    await db.update_order_status(order_id, "delivered", str(data)[:2000])
    await db.decrement_stock(order["product_code"])

    def _fmt(value) -> str:
        return f"{int(value):,}".replace(",", ".")

    lines = [
        "<b>COMPROVANTE — 2000 LIKES</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"Nick: <b>{html.escape(nickname)}</b>",
        f"ID: <code>{uid}</code>",
        f"Pedido: <code>#{order_id}</code>",
    ]
    # Só números reais: medidos antes/depois ou informados na entrega.
    if likes_before is not None:
        lines.append(f"Likes antes: <b>{_fmt(likes_before)}</b>")
    sent = None
    if likes_before is not None and likes_after is not None:
        sent = int(likes_after) - int(likes_before)
    elif data.get("likes_sent") is not None:
        try:
            sent = int(data["likes_sent"])
        except (TypeError, ValueError):
            sent = None
    if sent is not None:
        lines.append(f"Likes enviados: <b>+{_fmt(sent)}</b>")
    if likes_after is not None:
        lines.append(f"Likes depois: <b>{_fmt(likes_after)}</b>")
    lines += ["━━━━━━━━━━━━━━━━━━━━", "Pedido concluído. Obrigado pela compra!"]
    return "\n".join(lines)


@router.callback_query(F.data.startswith("ls2k:now:"))
async def cb_ls2k_now(
    cb: CallbackQuery,
    db: Database,
    config: Config,
    likesystem_api: LikeSystemApi,
) -> None:
    await cb.answer()
    try:
        order_id = int((cb.data or "").split(":")[-1])
    except ValueError:
        return
    order = await db.get_order(order_id)
    if (
        not order
        or int(order["user_id"]) != cb.from_user.id
        or order["status"] != "paid"
    ):
        await cb.message.edit_text(
            "Pedido não encontrado ou já processado. Confira em "
            "<b>Meus pedidos</b>.",
            reply_markup=back_home(),
        )
        return

    sending = await cb.message.edit_text("Enviando 2.000 likes, só um instante...")
    try:
        receipt = await deliver_likesystem_2k(
            cb.bot, db, likesystem_api, order, config
        )
    except Like2kFailure as exc:
        await sending.edit_text(exc.client_text, reply_markup=back_home())
        return
    await sending.edit_text(receipt, reply_markup=back_home())


@router.callback_query(F.data.startswith("ls2k:reserve:"))
async def cb_ls2k_reserve(
    cb: CallbackQuery,
    db: Database,
) -> None:
    await cb.answer()
    try:
        order_id = int((cb.data or "").split(":")[-1])
    except ValueError:
        return
    order = await db.get_order(order_id)
    if (
        not order
        or int(order["user_id"]) != cb.from_user.id
        or not await db.transition_order_status(order_id, "paid", "reserved")
    ):
        await cb.message.edit_text(
            "Pedido não encontrado ou já processado. Confira em "
            "<b>Meus pedidos</b>.",
            reply_markup=back_home(),
        )
        return

    await cb.message.edit_text(
        "<b>RESERVADO — 2000 LIKES</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"ID: <code>{order['game_id']}</code>\n"
        f"Pedido: <code>#{order_id}</code>\n"
        "Envio programado: <b>04:10 (horário de Brasília)</b>\n\n"
        "Você recebe o comprovante aqui assim que os likes forem enviados. "
        "Se algo falhar, o valor volta para o seu saldo e você é avisado.",
        reply_markup=back_home(),
    )
