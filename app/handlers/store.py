"""Handler da loja: fluxo de compra com pagamento PIX (Mercado Pago)."""
from __future__ import annotations

import base64
import html
import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app import binance_pay, texts
from app.catalog import (
    gift_price_for_user,
    price_for_user,
    reseller_discount_percent,
    resolve_product,
    resolve_products,
)
from app.config import Config
from app.database import Database
from app.delivery import DeliveryService
from app.i18n import user_lang
from app.ob56 import eh_produto_like, likes_desligados
from app.keyboards.inline import (
    autolike_days_menu,
    back_home,
    cancel_only,
    checkout_menu,
    main_menu,
    payment_pending,
    reseller_area_menu,
)
from app.handlers.binance import (
    ask_binance_user_for_plan,
    balance_method_text,
    binance_unavailable_text,
    topup_method_menu,
)
from app.services.ffhub_shop import FFHubShopApi
from app.services.passe import PasseApi
from app.services.payments.base import PaymentGateway, PaymentStatus
from app.states import CustomerPlanFlow, PurchaseFlow
from app.ui import edit_screen
from app.utils import clean_game_id, extract_nick, format_price, is_valid_game_id

logger = logging.getLogger(__name__)

router = Router(name="store")


AUTOLIKE_CODES = {"autolike220", "autolike500", "autolike720", "autolike2220"}

# Produto removido da venda: callback antigo responde removido, sem cobrar.
REMOVED_CODES = {"likes2k"}
REMOVED_TEXT = (
    "<b>Este produto foi removido.</b>\n\n"
    "O envio avulso de 2.000 likes não é mais vendido. Nada foi cobrado.\n"
    "Veja o <b>Auto Like 720</b> e o <b>Auto Like 2220</b> no menu Comprar."
)

# Toque duplo no checkout não cria dois pedidos/cobranças.
import asyncio as _asyncio

_checkout_locks: dict[int, _asyncio.Lock] = {}


def _money(value: Decimal) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"))


def _to_cents(value: Decimal) -> int:
    return int((_money(value) * 100).to_integral_value())


def _from_cents(value: int) -> Decimal:
    return (Decimal(int(value)) / Decimal(100)).quantize(Decimal("0.01"))


async def _ack(query: CallbackQuery, text: str | None = None) -> None:
    try:
        await query.answer(text)
    except Exception:  # noqa: BLE001
        logger.debug("Callback já respondido ou expirado: %s", query.data)


async def _customer_callback_error(
    query: CallbackQuery,
    action: str,
    exc: Exception,
) -> None:
    logger.exception(
        "Erro no menu cliente | action=%s user=%s data=%s",
        action,
        query.from_user.id,
        query.data,
        exc_info=exc,
    )
    try:
        await query.message.answer(
            "<b>Não consegui abrir essa opção agora.</b>\n\n"
            "Tente novamente pelo <code>/start</code>. "
            "Se continuar, avise o suporte."
        )
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao avisar erro do menu cliente")


async def _remember_payment_message(
    db: Database,
    order_id: int,
    message: Message,
) -> None:
    try:
        await db.set_order_payment_message(
            order_id,
            int(message.chat.id),
            int(message.message_id),
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Falha ao salvar referência da mensagem PIX pedido=%s",
            order_id,
        )


async def _effective_price(
    db: Database,
    rp,
    user_id: int,
) -> tuple[Decimal, bool, Decimal]:
    price, is_reseller, discount = await price_for_user(db, rp, user_id)
    return _money(price), is_reseller, discount


async def _show_autolike_category(
    query: CallbackQuery,
    db: Database,
    config: Config,
    code: str,
) -> None:
    rp = await resolve_product(config, db, code)
    if not rp:
        await query.message.answer("Produto não encontrado.")
        return

    unit_price, is_reseller, discount = await _effective_price(
        db, rp, query.from_user.id
    )

    if not rp.service_ready:
        await edit_screen(
            query,
            "<b>Serviço temporariamente indisponível.</b>\n\n"
            "A integração necessária ainda não está configurada.",
            back_home(),
        )
        return

    if unit_price <= 0:
        await edit_screen(
            query,
            "<b>Preço ainda não configurado.</b>\n\n"
            "Esse serviço será liberado em breve.",
            back_home(),
        )
        return

    if rp.stock == 0:
        await edit_screen(query, texts.OUT_OF_STOCK, back_home())
        return

    if code == "autolike720":
        title = "<b>AUTO LIKE 720</b>"
        rate = "<b>720 likes por dia</b>"
        provider_text = (
            "Envio diário automático às <b>06:10</b> (horário de Brasília).\n"
            "Acompanhe cada envio, com antes e depois, em <b>Meus envios</b>."
        )
    elif code == "autolike2220":
        title = "<b>AUTO LIKE 2220</b>"
        rate = "<b>2.220 likes por dia</b>"
        provider_text = (
            "Envio diário automático às <b>04:10</b> (horário de Brasília).\n"
            "Acompanhe cada envio, com antes e depois, em <b>Meus envios</b>."
        )
    elif code == "autolike220":
        title = "<b>AUTO LIKE 220</b>"
        rate = "<b>220 likes por dia</b>"
        provider_text = "Envio diário automático às <b>04:00</b>."
    else:
        title = "<b>AUTO LIKE 500</b>"
        rate = "<b>aproximadamente 500 a 1.000 likes por dia</b>"
        provider_text = "Envio diário automático às <b>05:00</b>."

    reseller_line = (
        f"\nRevendedor: <b>{discount}% de desconto aplicado</b>"
        if is_reseller and discount > 0
        else ""
    )

    await edit_screen(
        query,
        f"{title}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Você recebe {rate} durante o período escolhido.\n"
        f"{provider_text}\n\n"
        "Escolha entre <b>1 e 90 dias</b>.\n"
        "Você pode usar os atalhos abaixo ou escolher qualquer número, "
        "como 33, 46 ou 73 dias.\n\n"
        f"Valor por dia: <b>R$ {format_price(unit_price)}</b>"
        f"{reseller_line}\n\n"
        "O total é calculado automaticamente antes de gerar o PIX.",
        autolike_days_menu(code),
    )
    

async def _show_dynamic_confirmation(
    target: Message | CallbackQuery,
    db: Database,
    config: Config,
    user_id: int,
    code: str,
    days: int,
) -> None:
    rp = await resolve_product(config, db, code)
    if not rp:
        return
    unit_price, is_reseller, discount = await _effective_price(db, rp, user_id)
    total = _money(unit_price * Decimal(days))
    balance = _from_cents(await db.get_balance_cents(user_id))

    if code == "autolike720":
        daily = "720 likes/dia às 06:10"
    elif code == "autolike2220":
        daily = "2.220 likes/dia às 04:10"
    elif code == "autolike220":
        daily = "220 likes/dia"
    else:
        daily = "aprox. 500–1.000 likes/dia"

    text = (
        "<b>CONFIRMAR PLANO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Serviço: <b>{rp.title}</b>\n"
        f"Entrega: <b>{daily}</b>\n"
        f"Período: <b>{days} dias</b>\n"
        f"Valor/dia: <b>R$ {format_price(unit_price)}</b>\n"
        f"Total: <b>R$ {format_price(total)}</b>\n"
        f"Seu saldo: <b>R$ {format_price(balance)}</b>"
    )
    if is_reseller and discount > 0:
        text += f"\nDesconto revenda: <b>{discount}%</b>"
    text += "\n\nEscolha como deseja pagar:"

    kb = checkout_menu(code, ref_value=str(days), allow_balance=True)
    if isinstance(target, CallbackQuery):
        await edit_screen(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb)


async def _create_pix_order(
    query: CallbackQuery,
    db: Database,
    gateway: PaymentGateway,
    *,
    product_code: str,
    amount: Decimal,
    description: str,
    game_id: str = "",
    plan_days: int = 0,
    metadata: str = "{}",
) -> None:
    if not getattr(gateway, "configured", True):
        await edit_screen(
            query,
            "<b>O pagamento ainda não está configurado.</b>\n\n"
            "Tente novamente mais tarde.",
            back_home(),
        )
        return

    try:
        await query.message.edit_text("Gerando pagamento PIX...")
    except Exception:
        pass

    order_id = await db.create_order(
        user_id=query.from_user.id,
        product_code=product_code,
        game_id=game_id,
        amount=str(_money(amount)),
        plan_days=plan_days,
        metadata=metadata,
        paid_with="pix",
    )

    try:
        charge = await gateway.create_pix(
            amount=_money(amount),
            description=description,
            external_reference=str(order_id),
            payer_email=f"user{query.from_user.id}@bottg.com",
            payer_name=query.from_user.first_name or "Cliente",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Erro ao gerar PIX para pedido %s", order_id)
        await db.update_order_status(order_id, "failed", str(exc))
        error_text = (
            "<b>Não consegui gerar o PIX.</b>\n\n"
            "O sistema de pagamento recusou a cobrança ou a integração "
            "ainda não está pronta.\n\n"
            f"Pedido: <code>#{order_id}</code>\n"
            "Tente novamente em alguns instantes. Se continuar, avise o suporte."
        )
        try:
            await edit_screen(query, error_text, back_home())
        except Exception:
            await query.message.answer(error_text, reply_markup=back_home())
        return

    await db.set_order_payment(order_id, charge.payment_id)

    from app.services.payments.mercadopago import pix_caption

    caption = pix_caption(
        description, amount, charge.qr_code,
        getattr(charge, "expires_at", 0), order_id=order_id,
    )
    kb = payment_pending(charge.payment_id, charge.qr_code)

    if charge.qr_code_base64:
        try:
            img_bytes = base64.b64decode(charge.qr_code_base64)
            photo = BufferedInputFile(img_bytes, filename="pix.png")
            try:
                await query.message.delete()
            except Exception:
                pass
            payment_message = await query.message.answer_photo(
                photo,
                caption=caption,
                reply_markup=kb,
            )
            await _remember_payment_message(db, order_id, payment_message)
            return
        except Exception:  # noqa: BLE001
            logger.warning("Falha ao decodificar QR base64; enviando somente texto")

    # Fallback quando o Mercado Pago não devolver imagem base64.
    # O menu principal normalmente é uma animação, então não dá para usar
    # edit_text diretamente nela.
    msg = query.message
    if getattr(msg, "animation", None) or getattr(msg, "photo", None) \
            or getattr(msg, "document", None) or getattr(msg, "video", None):
        try:
            await msg.delete()
        except Exception:
            pass
        payment_message = await msg.answer(caption, reply_markup=kb)
        await _remember_payment_message(db, order_id, payment_message)
    else:
        edited = await msg.edit_text(caption, reply_markup=kb)
        payment_message = edited if isinstance(edited, Message) else msg
        await _remember_payment_message(db, order_id, payment_message)


# ---------- Novo menu cliente ----------
@router.callback_query(F.data == "shop:auto220")
async def shop_auto220(query: CallbackQuery, db: Database, config: Config) -> None:
    await _ack(query)
    try:
        await _show_autolike_category(query, db, config, "autolike220")
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "auto220", exc)


@router.callback_query(F.data == "shop:auto500")
async def shop_auto500(query: CallbackQuery, db: Database, config: Config) -> None:
    await _ack(query)
    try:
        await _show_autolike_category(query, db, config, "autolike500")
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "auto500", exc)


@router.callback_query(F.data == "shop:auto720")
async def shop_auto720(query: CallbackQuery, db: Database, config: Config) -> None:
    await _ack(query)
    try:
        await _show_autolike_category(query, db, config, "autolike720")
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "auto720", exc)


@router.callback_query(F.data == "shop:auto2220")
async def shop_auto2220(query: CallbackQuery, db: Database, config: Config) -> None:
    await _ack(query)
    try:
        await _show_autolike_category(query, db, config, "autolike2220")
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "auto2220", exc)


@router.callback_query(F.data.startswith("days:"))
async def choose_preset_days(
    query: CallbackQuery,
    db: Database,
    config: Config,
) -> None:
    await _ack(query)
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.message.answer("Opção inválida.")
        return
    code = parts[1]
    try:
        days = int(parts[2])
    except ValueError:
        await query.message.answer("Quantidade de dias inválida.")
        return
    if code not in AUTOLIKE_CODES or not 1 <= days <= 90:
        await query.message.answer("Escolha entre 1 e 90 dias.")
        return
    await _show_dynamic_confirmation(
        query, db, config, query.from_user.id, code, days
    )


@router.callback_query(F.data.startswith("dayscustom:"))
async def choose_custom_days(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await _ack(query)
    code = query.data.split(":", 1)[1]
    if code not in AUTOLIKE_CODES:
        await query.message.answer("Produto inválido.")
        return

    await db.set_customer_pending_input(
        query.from_user.id,
        "custom_days",
        code,
        ttl_seconds=600,
    )
    await state.set_state(CustomerPlanFlow.waiting_days)
    await state.update_data(custom_plan_code=code)
    await query.message.answer(
        "<b>ESCOLHER PERÍODO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Digite quantos dias você quer contratar.\n"
        "Pode ser qualquer número entre <b>1 e 90</b>, por exemplo: "
        "<code>33</code> ou <code>46</code>.\n"
        f"\nREF: DAYS:{code}",
        reply_markup=ForceReply(
            selective=True,
            input_field_placeholder="Ex.: 33",
        ),
    )


@router.message(
    F.chat.type == "private",
    F.text.regexp(r"^\s*(?:[1-9]|[1-8][0-9]|90)\s*$"),
)
async def custom_days_persistent_input(
    message: Message,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    pending = await db.get_customer_pending_input(message.from_user.id)
    if not pending or pending.get("action") != "custom_days":
        # Não é a resposta do período: deixa outros handlers tratarem o número.
        raise SkipHandler

    code = str(pending.get("value") or "")
    if code not in AUTOLIKE_CODES:
        await db.clear_customer_pending_input(message.from_user.id)
        await state.clear()
        return

    try:
        days = int((message.text or "").strip())
    except ValueError:
        return

    if not 1 <= days <= 90:
        await message.reply("O período permitido é de <b>1 a 90 dias</b>.")
        return

    await db.clear_customer_pending_input(message.from_user.id)
    await state.clear()
    await _show_dynamic_confirmation(
        message,
        db,
        config,
        message.from_user.id,
        code,
        days,
    )


@router.message(
    F.reply_to_message.text.regexp(r"REF:\s*DAYS:(autolike220|autolike500)")
)
async def custom_days_reply(
    message: Message,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    import re

    replied = message.reply_to_message.text or ""
    match = re.search(r"REF:\s*DAYS:(autolike220|autolike500)", replied)
    if not match:
        return

    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.reply("Envie somente um número de <b>1 a 90</b>.")
        return
    if not 1 <= days <= 90:
        await message.reply("O período permitido é de <b>1 a 90 dias</b>.")
        return

    await db.clear_customer_pending_input(message.from_user.id)
    await state.clear()
    await _show_dynamic_confirmation(
        message, db, config, message.from_user.id, match.group(1), days
    )


@router.message(CustomerPlanFlow.waiting_days, F.text.regexp(r"^(?!/).+"))
async def custom_days_state(
    message: Message,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    data = await state.get_data()
    code = str(data.get("custom_plan_code") or "")
    if code not in AUTOLIKE_CODES:
        await state.clear()
        return
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.reply("Envie somente um número de <b>1 a 90</b>.")
        return
    if not 1 <= days <= 90:
        await message.reply("O período permitido é de <b>1 a 90 dias</b>.")
        return

    await db.clear_customer_pending_input(message.from_user.id)
    await state.clear()
    await _show_dynamic_confirmation(
        message, db, config, message.from_user.id, code, days
    )


@router.callback_query(F.data == "shop:likes2k")
async def shop_likes2k(
    query: CallbackQuery,
    db: Database,
    config: Config,
) -> None:
    """Botão antigo do 2000 Likes avulso: removido, sem cobrar nada."""
    await _ack(query)
    await edit_screen(query, REMOVED_TEXT, back_home())


@router.callback_query(F.data == "shop:passe")
async def shop_passe(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    await _ack(query)
    try:
        rp = await resolve_product(config, db, "passe")
        if not rp:
            await query.message.answer("Produto indisponível.")
            return

        price, is_reseller, discount = await _effective_price(
            db, rp, query.from_user.id
        )
        if not rp.service_ready:
            await edit_screen(
                query,
                "<b>Passe de Elite temporariamente indisponível.</b>\n\n"
                "A integração de entrega ainda não está configurada.",
                back_home(),
            )
            return

        if price <= 0 or rp.stock == 0:
            await edit_screen(query, texts.OUT_OF_STOCK, back_home())
            return

        await state.set_state(PurchaseFlow.waiting_id)
        await state.update_data(product_code="passe")
        reseller_line = (
            f"\nDesconto revenda: <b>{discount}%</b>"
            if is_reseller and discount > 0
            else ""
        )
        await edit_screen(
            query,
            "<b>PASSE DE ELITE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Envie o <b>ID</b> da conta que vai receber o passe.\n\n"
            f"Valor: <b>R$ {format_price(price)}</b>"
            f"{reseller_line}\n\n"
            "Depois de validar o ID, você escolhe PIX ou saldo.",
            cancel_only(),
        )
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "passe", exc)


@router.callback_query(F.data == "shop:reseller")
async def shop_reseller(
    query: CallbackQuery,
    db: Database,
    config: Config,
) -> None:
    await _ack(query)
    try:
        if await db.is_reseller(query.from_user.id):
            discount = await reseller_discount_percent(db)
            products = await resolve_products(config, db)
            p220 = products.get("autolike220")
            p500 = products.get("autolike500")
            p720 = products.get("autolike720")
            p2220 = products.get("autolike2220")

            async def reseller_price(rp):
                if not rp:
                    return Decimal("0")
                return (await _effective_price(db, rp, query.from_user.id))[0]

            p220_price = await reseller_price(p220)
            p500_price = await reseller_price(p500)
            p720_price = await reseller_price(p720)
            p2220_price = await reseller_price(p2220)

            await edit_screen(
                query,
                "<b>ÁREA DO REVENDEDOR</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Revenda ativa\n"
                f"Desconto automático: <b>{discount}% só nos likes</b>\n\n"
                "<b>Sua tabela de likes:</b>\n"
                f"Auto Like 220: <b>R$ {format_price(p220_price)}/dia</b>\n"
                f"Auto Like 500: <b>R$ {format_price(p500_price)}/dia</b>\n"
                f"Auto Like 720: <b>R$ {format_price(p720_price)}/dia</b>\n"
                f"Auto Like 2220: <b>R$ {format_price(p2220_price)}/dia</b>\n\n"
                "Passe, diamantes, presentes, VIP e aluguel do bot são "
                "preço normal, sem desconto de revendedor.\n"
                "Os likes já entram com desconto automaticamente no checkout.",
                reseller_area_menu(),
            )
            return

        rp = await resolve_product(config, db, "reseller_access")
        if not rp or rp.price <= 0:
            await edit_screen(
                query,
                "<b>REVENDA</b>\n\n"
                "O acesso de revendedor ainda não está disponível para compra.",
                back_home(),
            )
            return

        discount = await reseller_discount_percent(db)
        await edit_screen(
            query,
            "<b>ACESSO REVENDA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Depois da confirmação, sua conta recebe automaticamente a "
            "<b>tabela de revendedor</b>.\n\n"
            f"Desconto atual: <b>{discount}% só nos likes</b> (Auto Like 220, 500, 720 e 2220)\n"
            f"Acesso: <b>R$ {format_price(rp.price)}</b>\n\n"
            "O acesso fica vinculado ao seu Telegram.",
            checkout_menu("reseller_access", allow_balance=True),
        )
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "reseller", exc)


async def vip_offer_screen(
    db: Database,
    config: Config,
    user_id: int,
):
    """Tela de compra do VIP (botão Adquirir VIP do aviso de limite)."""
    rp = await resolve_product(config, db, "vip_access")
    price = Decimal("0")
    if rp and rp.available:
        price = (await _effective_price(db, rp, user_id))[0]
    if price <= 0:
        return (
            "<b>VIP</b>\n\n"
            "A compra do VIP ainda não está disponível. Fale com o suporte.",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Suporte", callback_data="menu:support")],
                    [InlineKeyboardButton(text="Menu", callback_data="nav:v2:home")],
                ]
            ),
        )

    vip = await db.get_vip(user_id)
    if not vip:
        status = "Status: <b>sem VIP ativo</b>"
    elif not int(vip.get("expires_at") or 0):
        status = "Status: <b>VIP permanente</b>"
    else:
        until = datetime.fromtimestamp(
            int(vip["expires_at"]), ZoneInfo("America/Sao_Paulo")
        ).strftime("%d/%m/%Y %H:%M")
        status = (
            f"Status: <b>VIP ativo até {until}</b>\n"
            "Comprando de novo, os dias são somados."
        )
    return (
        "<b>VIP</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Use o <code>/like</code> sem o limite semanal.\n\n"
        f"Período: <b>{rp.product.days or 30} dias</b>\n"
        f"Valor: <b>R$ {format_price(price)}</b>\n"
        f"{status}\n\n"
        "O VIP é ativado automaticamente após o pagamento.",
        checkout_menu("vip_access", allow_balance=True),
    )


@router.callback_query(F.data == "shop:vip")
async def shop_vip(
    query: CallbackQuery,
    db: Database,
    config: Config,
) -> None:
    await _ack(query)
    try:
        text, markup = await vip_offer_screen(db, config, query.from_user.id)
        await edit_screen(query, text, markup)
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "vip", exc)


@router.callback_query(F.data == "shop:balance")
async def shop_balance(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await _ack(query)
    try:
        if await binance_pay.is_available(db):
            balance = _from_cents(await db.get_balance_cents(query.from_user.id))
            await query.message.answer(
                balance_method_text(format_price(balance)),
                reply_markup=topup_method_menu(),
            )
            return
        await _ask_pix_balance_amount(query, state, db)
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "balance", exc)


@router.callback_query(F.data == "topup:pix")
async def topup_pix(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await _ack(query)
    try:
        await _ask_pix_balance_amount(query, state, db)
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "balance", exc)


async def _ask_pix_balance_amount(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    balance = _from_cents(await db.get_balance_cents(query.from_user.id))
    await state.set_state(CustomerPlanFlow.waiting_balance_amount)
    await query.message.answer(
        "<b>ADICIONAR SALDO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Saldo atual: <b>R$ {format_price(balance)}</b>\n\n"
        "Digite o valor que deseja adicionar via PIX.\n"
        "Mínimo: <b>R$ 1,00</b> · Máximo: <b>R$ 5.000,00</b>\n"
        "\nREF: BALANCE",
        reply_markup=ForceReply(
            selective=True,
            input_field_placeholder="Ex.: 20,00",
        ),
    )


async def _balance_amount_response(
    message: Message,
    state: FSMContext,
    db: Database,
    gateway: PaymentGateway,
) -> None:
    raw = (
        (message.text or "")
        .strip()
        .replace("R$", "")
        .replace(" ", "")
        .replace(",", ".")
    )
    try:
        amount = Decimal(raw).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        await message.reply("Valor inválido. Exemplo: <code>20,00</code>.")
        return

    if amount < Decimal("1.00") or amount > Decimal("5000.00"):
        await message.reply(
            "Escolha um valor entre <b>R$ 1,00 e R$ 5.000,00</b>."
        )
        return

    if not getattr(gateway, "configured", True):
        await message.reply(
            "<b>Pagamento temporariamente indisponível.</b>\n\n"
            "O pagamento ainda não está configurado."
        )
        return

    await state.clear()
    status = await message.answer(
        "<b>Gerando seu PIX...</b>\n"
        f"Valor da recarga: <b>R$ {format_price(amount)}</b>"
    )

    order_id = await db.create_order(
        user_id=message.from_user.id,
        product_code="balance_topup",
        game_id="",
        amount=str(_money(amount)),
        paid_with="pix",
    )

    try:
        charge = await gateway.create_pix(
            amount=_money(amount),
            description=f"Adicionar saldo - R$ {format_price(amount)}",
            external_reference=str(order_id),
            payer_email=f"user{message.from_user.id}@bottg.com",
            payer_name=message.from_user.first_name or "Cliente",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Erro ao gerar PIX da recarga pedido=%s", order_id)
        await db.update_order_status(order_id, "failed", str(exc))
        await status.edit_text(
            "<b>Não consegui gerar o PIX.</b>\n\n"
            "O sistema de pagamento recusou a cobrança ou a integração "
            "ainda não está pronta.\n\n"
            f"Pedido: <code>#{order_id}</code>\n"
            "Tente novamente. Se continuar, avise o suporte.",
            reply_markup=back_home(),
        )
        return

    await db.set_order_payment(order_id, charge.payment_id)

    from app.services.payments.mercadopago import pix_caption

    caption = pix_caption(
        "RECARGA DE SALDO", amount, charge.qr_code,
        getattr(charge, "expires_at", 0), order_id=order_id,
    )
    kb = payment_pending(charge.payment_id, charge.qr_code)

    if charge.qr_code_base64:
        try:
            img_bytes = base64.b64decode(charge.qr_code_base64)
            photo = BufferedInputFile(img_bytes, filename="pix_saldo.png")
            try:
                await status.delete()
            except Exception:
                pass
            payment_message = await message.answer_photo(
                photo,
                caption=caption,
                reply_markup=kb,
            )
            await _remember_payment_message(db, order_id, payment_message)
            return
        except Exception:  # noqa: BLE001
            logger.warning(
                "Falha ao decodificar QR base64 da recarga pedido=%s",
                order_id,
            )

    edited = await status.edit_text(caption, reply_markup=kb)
    payment_message = edited if isinstance(edited, Message) else status
    await _remember_payment_message(db, order_id, payment_message)


@router.message(F.reply_to_message.text.regexp(r"REF:\s*BALANCE"))
async def balance_amount_reply(
    message: Message,
    state: FSMContext,
    db: Database,
    gateway: PaymentGateway,
) -> None:
    await _balance_amount_response(message, state, db, gateway)


@router.message(CustomerPlanFlow.waiting_balance_amount, F.text.regexp(r"^(?!/).+"))
async def balance_amount_state(
    message: Message,
    state: FSMContext,
    db: Database,
    gateway: PaymentGateway,
) -> None:
    await _balance_amount_response(message, state, db, gateway)


@router.callback_query(F.data == "shop:rent")
async def shop_rent(
    query: CallbackQuery,
    db: Database,
    config: Config,
) -> None:
    await _ack(query)
    try:
        rp = await resolve_product(config, db, "bot_rental")
        if not rp:
            await query.message.answer("Produto indisponível.")
            return

        price, is_reseller, discount = await _effective_price(
            db, rp, query.from_user.id
        )
        if price <= 0:
            await edit_screen(
                query,
                "<b>ALUGAR BOT</b>\n\n"
                "O aluguel ainda não está disponível para compra.",
                back_home(),
            )
            return

        reseller_line = (
            f"\nDesconto revenda: <b>{discount}%</b>"
            if is_reseller and discount > 0
            else ""
        )
        await edit_screen(
            query,
            "<b>ALUGAR AURORA SYSTEM</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Período: <b>30 dias</b>\n"
            "Uso: <b>1 grupo</b>\n"
            "O bot ficará disponível no grupo para os comandos liberados.\n\n"
            f"Valor: <b>R$ {format_price(price)}</b>"
            f"{reseller_line}\n\n"
            "Após o pagamento, você receberá o botão para adicionar o bot ao grupo.",
            checkout_menu("bot_rental", allow_balance=True),
        )
    except Exception as exc:  # noqa: BLE001
        await _customer_callback_error(query, "rent", exc)


def _parse_checkout(data: str, prefix: str) -> tuple[str, str]:
    raw = data[len(prefix):]
    parts = raw.split(":", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


async def _checkout_details(
    db: Database,
    config: Config,
    user_id: int,
    code: str,
    ref_value: str,
    ffhub_shop: FFHubShopApi | None = None,
) -> tuple[Decimal, str, str, int, str] | None:
    """Retorna (valor, descrição, uid, dias, metadata_json)."""
    if likes_desligados() and eh_produto_like(code):
        # Trava OB56 (defesa além do middleware): checkout de like
        # não cria pedido nem debita saldo/Pix/Binance.
        return None
    if code in REMOVED_CODES:
        return None
    rp = await resolve_product(config, db, code)
    if not rp:
        return None

    if code == "gift":
        if not ffhub_shop or not rp.service_ready or rp.stock == 0:
            return None
        gift_id, _, uid = ref_value.rpartition(":")
        uid = clean_game_id(uid)
        if not gift_id or not is_valid_game_id(uid):
            return None
        item = await ffhub_shop.gift(gift_id)
        if not item or not item.available:
            return None
        price, _, _ = await gift_price_for_user(
            db, item.gift_id, item.cost, user_id
        )
        if price <= 0:
            return None
        meta = json.dumps(
            {"gift_id": item.gift_id, "gift_name": item.name},
            ensure_ascii=False,
        )
        return _money(price), f"Presente • {item.name}", uid, 0, meta

    if code == "balance_topup":
        try:
            cents = int(ref_value)
        except ValueError:
            return None
        if cents < 100 or cents > 500000:
            return None
        amount = _from_cents(cents)
        return amount, f"Adicionar saldo • R$ {format_price(amount)}", "", 0, "{}"

    price, _, _ = await _effective_price(db, rp, user_id)
    if price <= 0:
        return None

    if code in AUTOLIKE_CODES:
        try:
            days = int(ref_value)
        except ValueError:
            return None
        if not 1 <= days <= 90 or not rp.service_ready or rp.stock == 0:
            return None
        amount = _money(price * Decimal(days))
        return amount, f"{rp.title} • {days} dias", "", days, "{}"

    if code == "passe":
        uid = clean_game_id(ref_value)
        # rp.available (estoque + preço + serviço pronto/fora de venda):
        # callback antigo não compra passe indisponível/legado.
        if not is_valid_game_id(uid) or not rp.available or rp.stock == 0:
            return None
        return price, rp.title, uid, 0, "{}"

    if code == "vip_access":
        if not rp.available:
            return None
        return price, rp.title, "", rp.product.days, "{}"

    if code in {"reseller_access", "bot_rental"}:
        if rp.stock == 0:
            return None
        return price, rp.title, "", rp.product.days, "{}"

    # Diamantes, Snickers e Likes (envio único): token/UID após o pagamento.
    if rp.product.delivery in {"api_diamonds", "api_snickers", "ffhub_like_once"}:
        if not rp.available:
            return None
        return price, rp.title, "", 0, "{}"

    return None


@router.callback_query(F.data.startswith("paypix:"))
async def checkout_pix(
    query: CallbackQuery,
    db: Database,
    config: Config,
    gateway: PaymentGateway,
    ffhub_shop: FFHubShopApi,
) -> None:
    lock = _checkout_locks.setdefault(query.from_user.id, _asyncio.Lock())
    if lock.locked():
        await _ack(query, "Já estou gerando seu Pix, só um instante.")
        return
    async with lock:
        await _checkout_pix_locked(query, db, config, gateway, ffhub_shop)


async def _checkout_pix_locked(
    query: CallbackQuery,
    db: Database,
    config: Config,
    gateway: PaymentGateway,
    ffhub_shop: FFHubShopApi,
) -> None:
    await _ack(query, "Gerando Pix...")
    code, ref_value = _parse_checkout(query.data, "paypix:")
    if code in REMOVED_CODES:
        await query.message.answer(REMOVED_TEXT, reply_markup=back_home())
        return
    details = await _checkout_details(
        db, config, query.from_user.id, code, ref_value, ffhub_shop
    )
    if not details:
        await query.message.answer("Pedido inválido ou indisponível.")
        return

    amount, description, game_id, days, metadata = details
    await _create_pix_order(
        query,
        db,
        gateway,
        product_code=code,
        amount=amount,
        description=description,
        game_id=game_id,
        plan_days=days,
        metadata=metadata,
    )


@router.callback_query(F.data.startswith("paybnc:"))
async def checkout_binance(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    config: Config,
    ffhub_shop: FFHubShopApi,
) -> None:
    code, ref_value = _parse_checkout(query.data, "paybnc:")
    if code in REMOVED_CODES:
        await _ack(query)
        await query.message.answer(REMOVED_TEXT, reply_markup=back_home())
        return
    if code == "balance_topup":
        await _ack(query)
        return
    rate = await binance_pay.current_rate(db) if await binance_pay.is_available(db) else None
    if rate is None:
        await query.answer(binance_unavailable_text(), show_alert=True)
        return
    details = await _checkout_details(
        db, config, query.from_user.id, code, ref_value, ffhub_shop
    )
    if not details:
        await _ack(query)
        await query.message.answer("Pedido inválido ou indisponível.")
        return
    await _ack(query)
    amount, description, game_id, days, metadata = details
    await ask_binance_user_for_plan(
        query.message,
        state,
        product_code=code,
        description=description,
        amount_brl=amount,
        usdt=binance_pay.usdt_for_brl(amount, rate),
        game_id=game_id,
        plan_days=days,
        metadata=metadata,
    )


@router.callback_query(F.data.startswith("paybal:"))
async def checkout_balance(
    query: CallbackQuery,
    db: Database,
    config: Config,
    delivery: DeliveryService,
    ffhub_shop: FFHubShopApi,
) -> None:
    lock = _checkout_locks.setdefault(query.from_user.id, _asyncio.Lock())
    if lock.locked():
        await _ack(query, "Compra já em andamento, só um instante.")
        return
    async with lock:
        await _checkout_balance_locked(
            query, db, config, delivery, ffhub_shop
        )


async def _checkout_balance_locked(
    query: CallbackQuery,
    db: Database,
    config: Config,
    delivery: DeliveryService,
    ffhub_shop: FFHubShopApi,
) -> None:
    await _ack(query)
    code, ref_value = _parse_checkout(query.data, "paybal:")
    if code in REMOVED_CODES:
        await query.message.answer(REMOVED_TEXT, reply_markup=back_home())
        return
    if code == "balance_topup":
        await query.message.answer("Use PIX para adicionar saldo.")
        return

    details = await _checkout_details(
        db, config, query.from_user.id, code, ref_value, ffhub_shop
    )
    if not details:
        await query.message.answer("Pedido inválido ou indisponível.")
        return

    amount, description, game_id, days, metadata = details
    cents = _to_cents(amount)

    balance_cents = await db.get_balance_cents(query.from_user.id)
    if balance_cents < cents:
        falta = _from_cents(cents - balance_cents)
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        await edit_screen(
            query,
            "<b>Saldo insuficiente</b>\n\n"
            f"Total: <b>R$ {format_price(amount)}</b>\n"
            f"Seu saldo: <b>R$ {format_price(_from_cents(balance_cents))}</b>\n"
            f"Faltam: <b>R$ {format_price(falta)}</b>\n\n"
            "Adicione saldo via Pix ou pague o plano direto no Pix.",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"Adicionar R$ {format_price(falta)} via Pix",
                    callback_data="shop:balance",
                )],
                [InlineKeyboardButton(
                    text="Voltar ao menu", callback_data="menu:home",
                )],
            ]),
        )
        return

    order_id = await db.create_order(
        user_id=query.from_user.id,
        product_code=code,
        game_id=game_id,
        amount=str(amount),
        plan_days=days,
        metadata=metadata,
        paid_with="balance",
    )
    # Débito idempotente por pedido: retry/toque duplo nunca cobra 2x.
    ok, remaining, _already = await db.spend_wallet_once(
        query.from_user.id,
        cents,
        order_id=order_id,
        description=description,
    )
    if not ok:
        await db.update_order_status(order_id, "failed")
        falta = _from_cents(max(0, cents - remaining))
        await query.message.answer(
            "<b>Saldo insuficiente</b>\n\n"
            f"Seu saldo: <b>R$ {format_price(_from_cents(remaining))}</b>\n"
            f"Faltam: <b>R$ {format_price(falta)}</b>. "
            "Use <b>Adicionar saldo</b> no menu para completar via Pix."
        )
        return

    await db.update_order_status(order_id, "paid")
    await query.message.answer("Pago com saldo!")
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await delivery.fulfill_order(order_id)


# ---- 2. Usuário informa o ID do jogo ----
@router.message(PurchaseFlow.waiting_id, F.text.regexp(r"^(?!/).+"))
async def purchase_receive_id(
    message: Message,
    state: FSMContext,
    config: Config,
    db: Database,
    passe: PasseApi,
) -> None:
    game_id = clean_game_id(message.text or "")
    if not is_valid_game_id(game_id):
        await message.answer(texts.INVALID_ID, reply_markup=cancel_only())
        return

    data = await state.get_data()
    rp = await resolve_product(config, db, data.get("product_code", ""))
    if not rp:
        await state.clear()
        await message.answer(texts.GENERIC_ERROR)
        return

    if rp.delivery != "passe":
        await state.clear()
        await message.answer(
            "Esse fluxo antigo foi removido. Use o menu principal.",
            reply_markup=main_menu(False, await user_lang(db, message.from_user)),
        )
        return

    if not rp.available:
        await state.clear()
        await message.answer(
            "<b>Passe temporariamente indisponível.</b>\n\n"
            "Nada foi cobrado. Tente novamente mais tarde.",
            reply_markup=back_home(),
        )
        return

    checking = await message.answer("Validando ID...")
    info = await passe.confirmar(game_id, region=config.default_region)

    if not info.ok:
        # Nunca repassa a mensagem da integração ao cliente.
        await checking.edit_text(
            "Não foi possível validar esse ID. "
            "Confira os números e tente novamente.",
            reply_markup=cancel_only(),
        )
        return

    nick = extract_nick(info.data) if info.ok else None
    nick = info.data.get("nickname") or info.data.get("nick") or nick
    level = info.data.get("nivel") or info.data.get("level")
    account_region = info.data.get("regiao") or config.default_region
    # Nick/nível/região vêm da API: escapar antes do HTML do Telegram
    # (nick com <b>/<a> quebrava a mensagem ou injetava marcação).
    nick_line = (
        f"Nick: <b>{html.escape(str(nick or 'Não informado'))}</b>\n"
        f"Nível: <b>{html.escape(str(level or '—'))}</b>\n"
        f"Região: <b>{html.escape(str(account_region))}</b>\n"
    )

    price, is_reseller, discount = await _effective_price(
        db, rp, message.from_user.id
    )
    await state.clear()
    reseller_line = (
        f"Desconto revenda: <b>{discount}%</b>\n"
        if is_reseller and discount > 0
        else ""
    )
    await checking.edit_text(
        "<b>CONFIRMAR PEDIDO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{rp.title}</b>\n"
        f"ID: <code>{game_id}</code>\n"
        f"{nick_line}"
        f"{reseller_line}"
        f"Valor: <b>R$ {format_price(price)}</b>\n\n"
        "Escolha como deseja pagar:",
        reply_markup=checkout_menu(
            "passe",
            ref_value=game_id,
            allow_balance=True,
        ),
    )


# ---- 4. Usuário clica "Já paguei / verificar" ----
@router.callback_query(F.data.startswith("check:"))
async def cb_check(
    query: CallbackQuery,
    db: Database,
    gateway: PaymentGateway,
    delivery: DeliveryService,
) -> None:
    await _ack(query, "Verificando pagamento...")
    payment_id = query.data.split(":", 1)[1]
    order = await db.get_order_by_payment(payment_id)
    # Só o dono do pedido verifica/dispara a entrega: payment_id de
    # outra pessoa não vaza status nem força fulfill alheio.
    if not order or int(order.get("user_id") or 0) != query.from_user.id:
        await query.message.answer("Pedido não encontrado.")
        return

    if order["status"] == "delivered":
        await query.message.answer("Este pedido já foi entregue!")
        return

    # Núcleo único: reconsulta no MP e confere valor/moeda/referência
    # antes de entregar (igual webhook e polling).
    from app.webhook import handle_payment_update

    config = getattr(delivery, "config", None)
    outcome = await handle_payment_update(
        db, gateway, delivery, order, payment_id, config=config
    )
    if outcome in {"delivered", "already", "awaiting_id", "active"}:
        # Entrega/ativação já avisou o cliente na mensagem própria.
        return
    if outcome == "pending":
        await query.message.answer(
            "Pagamento ainda não identificado. Aguarde alguns segundos e tente de novo."
        )
    elif outcome == "mismatch":
        await query.message.answer(
            "Pagamento encontrado, mas com valor divergente. "
            "A equipe foi avisada e vai conferir manualmente."
        )
    elif outcome in {"failed", "review", "sending", "processing", "reserved"}:
        # Pagamento confirmado, entrega não concluiu: nunca mandar
        # gerar/pagar outro pedido.
        await query.message.answer(
            "Pagamento confirmado. A entrega está em análise pela "
            "equipe; não pague de novo. Se precisar, fale com o suporte "
            f"informando o pedido <code>#{order['id']}</code>."
        )
    else:
        await query.message.answer(
            "Pagamento não confirmado. Gere um novo pedido se necessário."
        )
