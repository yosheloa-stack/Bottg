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
from app.outgoing import keep_raw_output, reset_raw_output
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
        status = await message.reply("⏳ Processando seu pedido...")
        try:
            reply = await api_orders.submit_token(order, message.text or "")
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).exception(
                "Erro ao processar token do pedido %s", order["id"]
            )
            reply = (
                "⚠️ Não foi possível processar o pedido agora. "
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
            "⚠️ <b>UID inválido.</b>\n"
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
            "⚠️ Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return

    await db.set_order_game_id(order["id"], uid)

    if product.delivery in {"autosystem_autolike", "ffhub_autolike"}:
        # Antes de ativar, o cliente escolhe a região (servidor) da conta.
        token = keep_raw_output()  # mantém as bandeiras nos botões
        try:
            await message.reply(
                "🌍 <b>Escolha a região da sua conta</b>\n"
                f"🆔 UID: <code>{uid}</code>\n\n"
                "Toque na sigla do servidor do seu Free Fire "
                "(ex.: BR = Brasil, IND = Índia).",
                reply_markup=_region_keyboard(int(order["id"])),
            )
        finally:
            reset_raw_output(token)
        return

    if product.delivery == "likesystem_2k":
        await db.update_order_status(order["id"], "paid")
        oid = order["id"]
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(text="⚡ Enviar agora", callback_data=f"ls2k:now:{oid}"),
        )
        kb.row(
            InlineKeyboardButton(text="🕐 Reservar (04:10)", callback_data=f"ls2k:reserve:{oid}"),
        )
        await message.reply(
            f"❤️ <b>2000 Likes</b> — UID: <code>{uid}</code>\n\n"
            "Escolha como deseja receber:",
            reply_markup=kb.as_markup(),
        )
        return

    if product.delivery == "ffhub_like_once":
        await db.update_order_status(order["id"], "paid")
        sending = await message.reply("💎 Enviando seus likes...")
        result = await ffhub_shop.send_paid_likes(uid)

        if not result.ok:
            try:
                await sending.delete()
            except Exception:  # noqa: BLE001
                pass
            fresh = await db.get_order(int(order["id"])) or order
            # Estorna ao saldo quando é seguro; senão vai para análise.
            await api_orders.handle_failure(fresh, result, field="UID")
            return

        data = result.data if isinstance(result.data, dict) else {}
        parsed_like = parse_like_delivery(data)
        sent = parsed_like["sent"]
        sent_display = sent if sent is not None else "—"
        nick = parsed_like["nickname"]

        await db.update_order_status(order["id"], "delivered", str(data))
        await db.decrement_stock(order["product_code"])

        await sending.edit_text(
            "💚 <b>LIKE2 ENVIADO</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 Jogador: <b>{nick}</b>\n"
            f"🆔 UID: <code>{uid}</code>\n"
            f"❤️ Enviados: <b>+{sent_display}</b>\n\n"
            "✅ Pedido concluído com sucesso.",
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
            "⚠️ Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return
    days = int(order.get("plan_days") or product.days or 0)

    if product.delivery == "autosystem_autolike":
        if not 1 <= days <= 90:
            await db.update_order_status(order["id"], "failed")
            await message.reply(
                "⚠️ O período deste pedido está inválido. Fale com o suporte."
            )
            return

        if not autosystem_likes_api.enabled:
            await db.update_order_status(order["id"], "failed")
            await message.reply(
                "⚠️ O serviço não está configurado no momento. "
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
            "⚠️ O período deste pedido está inválido. Fale com o suporte."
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
        InlineKeyboardButton(
            text=f"{flag} {code}",
            callback_data=f"alreg:{order_id}:{code}",
        )
        for code, flag in REGIONS.items()
    ]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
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


async def deliver_likesystem_2k(
    bot: Bot,
    db: Database,
    likesystem_api: LikeSystemApi,
    order: dict,
) -> str:
    """Send 2000 likes and return the receipt text. Raises on failure."""
    uid = str(order["game_id"])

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
        await db.update_order_status(
            order["id"], "failed", str(result.data or result.error or ""),
        )
        raise RuntimeError(result.error or "Erro desconhecido")

    data = result.data if isinstance(result.data, dict) else {}
    nickname = str(data.get("player_nickname") or nickname)
    sent = data.get("likes_sent") or 2000

    likes_after = None
    try:
        info_after = await likesystem_api.player_info(uid)
        if info_after.ok and isinstance(info_after.data, dict):
            basic = info_after.data.get("basicInfo") or {}
            likes_after = basic.get("liked")
    except Exception:  # noqa: BLE001
        pass

    if likes_after is None and likes_before is not None:
        likes_after = int(likes_before) + int(sent)

    await db.update_order_status(order["id"], "delivered", str(data))
    await db.decrement_stock(order["product_code"])

    me = await bot.get_me()
    bot_link = f"https://t.me/{me.username}" if me.username else ""

    before_str = f"{likes_before:,}".replace(",", ".") if likes_before is not None else "—"
    after_str = f"{likes_after:,}".replace(",", ".") if likes_after is not None else "—"

    receipt = (
        "❤️ <b>COMPROVANTE — 2000 LIKES</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Nick: <b>{html.escape(nickname)}</b>\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📊 Likes antes: <b>{before_str}</b>\n"
        f"❤️ Likes enviados: <b>+{sent}</b>\n"
        f"📊 Likes depois: <b>{after_str}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Pedido concluído com sucesso."
    )
    if bot_link:
        receipt += f"\n\n🤖 {bot_link}"
    return receipt


@router.callback_query(F.data.startswith("ls2k:now:"))
async def cb_ls2k_now(
    cb: CallbackQuery,
    db: Database,
    likesystem_api: LikeSystemApi,
) -> None:
    await cb.answer()
    order_id = int((cb.data or "").split(":")[-1])
    order = await db.get_order(order_id)
    if not order or order["status"] != "paid":
        await cb.message.edit_text("⚠️ Pedido não encontrado ou já processado.", reply_markup=back_home())
        return

    sending = await cb.message.edit_text("❤️ Enviando 2.000 likes...")
    try:
        receipt = await deliver_likesystem_2k(cb.bot, db, likesystem_api, order)
    except RuntimeError as exc:
        await sending.edit_text(
            "⚠️ <b>Pagamento confirmado, mas o envio falhou.</b>\n\n"
            f"🆔 UID: <code>{order['game_id']}</code>\n"
            f"❌ {exc}\n\n"
            "O pedido ficou registrado para suporte.",
            reply_markup=back_home(),
        )
        return
    await sending.edit_text(receipt, reply_markup=back_home())


@router.callback_query(F.data.startswith("ls2k:reserve:"))
async def cb_ls2k_reserve(
    cb: CallbackQuery,
    db: Database,
) -> None:
    await cb.answer()
    order_id = int((cb.data or "").split(":")[-1])
    order = await db.get_order(order_id)
    if not order or order["status"] != "paid":
        await cb.message.edit_text("⚠️ Pedido não encontrado ou já processado.", reply_markup=back_home())
        return

    await db.update_order_status(order_id, "reserved")
    await cb.message.edit_text(
        "🕐 <b>RESERVADO — 2000 LIKES</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 UID: <code>{order['game_id']}</code>\n"
        "⏰ Envio programado: <b>04:10 (horário de Brasília)</b>\n\n"
        "✅ Você receberá o comprovante assim que os likes forem enviados.",
        reply_markup=back_home(),
    )
