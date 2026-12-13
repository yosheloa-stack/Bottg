"""Handlers comuns: /start, menu, navegação, cancelar, suporte, pedidos."""
from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ForceReply, Message

from app import texts
from app.config import Config
from app.database import Database
from app.i18n import LANGUAGE_FIRST, t, user_lang, welcome_text
from app.outgoing import set_current_language
from app.keyboards.inline import back_home, cancel_only, language_menu, main_menu, products_menu
from app.states import PurchaseFlow
from app.ui import edit_screen, send_menu
from app.utils import format_price, payment_method_label

async def group_help_text(bot: Bot) -> str:
    """Instruções curtas para grupos, com /comando@bot (outros bots no grupo)."""
    try:
        me = await bot.me()
        mention = f"@{me.username}" if me.username else ""
    except Exception:  # noqa: BLE001
        mention = ""
    return (
        "<b>Estou ativo neste grupo!</b>\n\n"
        f"<code>/like{mention} SEU_ID</code> — envio de likes\n"
        f"<code>/id{mention}</code> — seu ID do Telegram\n\n"
        "Compras e aluguel do bot: abra meu privado e envie /start."
    )


router = Router(name="common")


async def _menu_media(db: Database, config: Config) -> str:
    override = (await db.get_owner_setting("MENU_MEDIA") or "").strip()
    return override or config.menu_banner


async def _customer_welcome(
    db: Database, config: Config, user_id: int, lang: str, name: str = ""
) -> str:
    return await welcome_text(db, config.shop_name, user_id, lang, name)


def _is_admin(user_id: int, config: Config) -> bool:
    return user_id in config.admin_ids


# Deep link https://t.me/BOT?start=vip (botão Adquirir VIP do aviso de limite do /like).
@router.message(CommandStart(deep_link=True, magic=F.args == "vip"), F.chat.type == "private")
async def cmd_start_vip(
    message: Message,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    from app.handlers.store import vip_offer_screen

    await state.clear()
    if message.from_user:
        await db.upsert_user(
            message.from_user.id,
            message.from_user.username,
            message.from_user.first_name,
        )
    text, markup = await vip_offer_screen(db, config, message.from_user.id)
    await message.answer(text, reply_markup=markup)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    state: FSMContext,
    db: Database,
    config: Config,
    bot: Bot,
) -> None:
    await state.clear()

    # Deep link de aluguel: https://t.me/BOT?startgroup=rent_ID
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if message.chat.type in {"group", "supergroup"}:
        if payload.startswith("rent_") and message.from_user:
            try:
                rental_id = int(payload.split("_", 1)[1])
            except (ValueError, IndexError):
                rental_id = 0

            if rental_id and await db.bind_bot_rental(
                rental_id,
                message.from_user.id,
                message.chat.id,
            ):
                rental = await db.get_bot_rental(rental_id)
                expires_text = "—"
                if rental:
                    expires_text = datetime.fromtimestamp(
                        int(rental["expires_at"]),
                        ZoneInfo("America/Sao_Paulo"),
                    ).strftime("%d/%m/%Y às %H:%M")
                await message.answer(
                    "<b>AURORA SYSTEM ATIVADO NESTE GRUPO</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"Licença: <code>#{rental_id}</code>\n"
                    f"Válida até: <b>{expires_text}</b>\n\n"
                    "O aluguel foi vinculado a este grupo."
                )
            else:
                await message.answer(
                    "Não consegui vincular essa licença a este grupo.\n"
                    "Confirme que você está usando a conta que comprou o aluguel."
                )
            return

        # /start no grupo: responde em vez de ficar mudo.
        await message.reply(await group_help_text(bot))
        return

    await db.upsert_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.first_name,
    )
    # Primeiro acesso: pergunta o idioma antes de mostrar o menu.
    if not await db.get_user_language(message.from_user.id):
        lang = await user_lang(db, message.from_user)
        await message.answer(LANGUAGE_FIRST, reply_markup=language_menu(lang))
        return

    lang = await user_lang(db, message.from_user)
    await send_menu(
        message,
        await _menu_media(db, config),
        await _customer_welcome(db, config, message.from_user.id, lang, message.from_user.first_name or ""),
        main_menu(False, lang),
    )


@router.message(Command("menu"))
async def cmd_menu(
    message: Message,
    state: FSMContext,
    config: Config,
    bot: Bot,
    db: Database,
) -> None:
    await state.clear()
    lang = await user_lang(db, message.from_user)
    if message.chat.type != "private":
        await message.reply(t(lang, "menu_private_only"))
        return
    await send_menu(
        message,
        await _menu_media(db, config),
        await _customer_welcome(db, config, message.from_user.id, lang, message.from_user.first_name or ""),
        main_menu(False, lang),
    )


async def _open_customer_home(
    query: CallbackQuery,
    state: FSMContext,
    config: Config,
    db: Database,
) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    await state.clear()
    await db.clear_customer_pending_input(query.from_user.id)
    lang = await user_lang(db, query.from_user)
    await edit_screen(
        query,
        await _customer_welcome(db, config, query.from_user.id, lang, query.from_user.first_name or ""),
        main_menu(False, lang),
    )


@router.callback_query(F.data == "menu:products")
async def cb_products(query: CallbackQuery, db: Database, config: Config) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    lang = await user_lang(db, query.from_user)
    prices: dict[str, float] = {}
    try:
        from app.catalog import price_for_user, resolve_products

        resolved = await resolve_products(config, db)
        for code in (
            "autolike220", "autolike500", "likes2k", "passe",
            "bot_rental", "reseller_access",
        ):
            rp = resolved.get(code)
            if rp:
                price, _, _ = await price_for_user(db, rp, query.from_user.id)
                prices[code] = float(price)
    except Exception:  # noqa: BLE001
        prices = {}
    balance = await db.get_balance_cents(query.from_user.id)
    text = t(lang, "products_title") + (
        f"\n\nSeu saldo: <b>R$ {format_price(balance / 100)}</b>"
    )
    await edit_screen(query, text, products_menu(lang, prices))


@router.callback_query(F.data == "menu:lang")
async def cb_language(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    lang = await user_lang(db, query.from_user)
    await edit_screen(query, t(lang, "language_title"), language_menu(lang))


@router.callback_query(F.data.regexp(r"^lang:(pt|es|en)$"))
async def cb_set_language(
    query: CallbackQuery,
    state: FSMContext,
    config: Config,
    db: Database,
) -> None:
    lang = query.data.split(":", 1)[1]
    await db.set_user_language(query.from_user.id, lang)
    set_current_language(query.from_user.id, lang)
    try:
        await query.answer(t(lang, "language_saved"))
    except Exception:
        pass
    msg = query.message
    if msg and not (msg.animation or msg.photo or msg.document or msg.video):
        # Veio da pergunta de idioma (texto puro): troca pelo menu com banner.
        await state.clear()
        try:
            await msg.delete()
        except Exception:
            pass
        await send_menu(
            msg,
            await _menu_media(db, config),
            await _customer_welcome(db, config, query.from_user.id, lang, query.from_user.first_name or ""),
            main_menu(False, lang),
        )
        return
    await _open_customer_home(query, state, config, db)


@router.message(Command("idioma", "language", "lang"))
async def cmd_language(message: Message, state: FSMContext, db: Database) -> None:
    if not message.from_user:
        return
    lang = await user_lang(db, message.from_user)
    if message.chat.type != "private":
        await message.reply(t(lang, "menu_private_only"))
        return
    await state.clear()
    await message.answer(t(lang, "language_title"), reply_markup=language_menu(lang))


@router.callback_query(F.data == "shop:giftcard")
async def cb_giftcard(
    query: CallbackQuery,
    db: Database,
) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    await db.set_customer_pending_input(
        query.from_user.id,
        "gift_card",
        "",
        ttl_seconds=600,
    )
    await query.message.answer(
        "<b>RESGATAR GIFT CARD</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Responda esta mensagem com o código do Gift Card.\n\n"
        "Exemplo: <code>AURORA-ABCD-1234</code>\n"
        "\nREF: GIFT",
        reply_markup=ForceReply(
            selective=True,
            input_field_placeholder="Digite o código",
        ),
    )


async def _redeem_gift(
    message: Message,
    db: Database,
    code: str,
) -> None:
    ok, reason, amount_cents, balance_cents = await db.redeem_gift_card(
        code,
        message.from_user.id,
    )
    await db.clear_customer_pending_input(message.from_user.id)
    if not ok:
        await message.reply(f"{reason}")
        return

    await message.reply(
        "<b>GIFT CARD RESGATADO!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Crédito recebido: <b>R$ {format_price(amount_cents / 100)}</b>\n"
        f"Saldo atual: <b>R$ {format_price(balance_cents / 100)}</b>\n\n"
        "O valor já pode ser usado nas compras do bot.",
        reply_markup=back_home(),
    )


@router.message(F.reply_to_message.text.regexp(r"REF:\s*GIFT"))
async def giftcard_reply(
    message: Message,
    db: Database,
) -> None:
    if not message.from_user:
        return
    code = (message.text or "").strip()
    if not code:
        await message.reply("Envie o código do Gift Card.")
        return
    await _redeem_gift(message, db, code)


@router.message(
    F.chat.type == "private",
    F.text.regexp(r"(?i)^\s*AURORA-[A-Z0-9]{4}-[A-Z0-9]{4}\s*$"),
)
async def giftcard_plain_code(
    message: Message,
    db: Database,
) -> None:
    # Cliente mandou o código sem usar "Responder" na mensagem do bot.
    if not message.from_user:
        return
    await _redeem_gift(message, db, (message.text or "").strip())


@router.message(Command("resgatar"))
async def cmd_redeem_giftcard(
    message: Message,
    db: Database,
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "Use: <code>/resgatar CODIGO</code>"
        )
        return
    await _redeem_gift(message, db, parts[1].strip())


@router.callback_query(
    F.data.regexp(r"^(?:nav:v2:passe|shop:passe)$")
)
async def cb_passe_entry(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    config: Config,
) -> None:
    # Responde o callback primeiro para nunca deixar o botão carregando.
    try:
        await query.answer()
    except Exception:
        pass

    try:
        await db.clear_customer_pending_input(query.from_user.id)
        await state.clear()

        product = config.products.get("passe")
        if not product:
            await query.message.answer(
                "Passe de Elite indisponível no momento.",
                reply_markup=back_home(),
            )
            return

        private_key = await db.get_owner_setting("PASSE_API_KEY")
        if not (private_key or config.passe_api_key):
            await edit_screen(
                query,
                "<b>Passe de Elite temporariamente indisponível.</b>\n\n"
                "Volte em alguns minutos ou fale com o suporte em "
                "<b>Ajuda e suporte</b>. Nada foi cobrado.",
                back_home(),
            )
            return

        from app.catalog import price_for_user, resolve_product

        rp = await resolve_product(config, db, "passe")
        price_line = ""
        if rp:
            price, _, _ = await price_for_user(db, rp, query.from_user.id)
            balance = await db.get_balance_cents(query.from_user.id)
            price_line = (
                f"Valor: <b>R$ {format_price(price)}</b>\n"
                f"Seu saldo: <b>R$ {format_price(balance / 100)}</b>\n\n"
            )
        await state.set_state(PurchaseFlow.waiting_id)
        await state.update_data(product_code="passe")
        await edit_screen(
            query,
            "<b>PASSE DE ELITE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{price_line}"
            "Envie agora o <b>ID</b> da conta que vai receber o passe "
            "(só números).\n\n"
            "Depois de conferir o ID, você confirma e escolhe pagar "
            "com Pix ou saldo.",
            cancel_only(),
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Falha ao abrir Passe de Elite user=%s",
            query.from_user.id,
        )
        try:
            await query.message.answer(
                "Não consegui abrir o Passe de Elite agora. "
                "Tente novamente pelo /start.",
                reply_markup=back_home(),
            )
        except Exception:
            pass


@router.callback_query(F.data == "nav:v2:home")
async def cb_home_v2(
    query: CallbackQuery,
    state: FSMContext,
    config: Config,
    db: Database,
) -> None:
    await _open_customer_home(query, state, config, db)


@router.callback_query(F.data == "menu:home")
async def cb_home_legacy(
    query: CallbackQuery,
    state: FSMContext,
    config: Config,
    db: Database,
) -> None:
    # Só para mensagens antigas que ainda estejam no histórico.
    await _open_customer_home(query, state, config, db)


@router.callback_query(F.data == "noop:unavailable")
async def cb_unavailable(query: CallbackQuery) -> None:
    await query.answer(
        "Este plano ainda não está disponível para compra.",
        show_alert=True,
    )


@router.callback_query(F.data == "menu:like_info")
async def cb_like_info(query: CallbackQuery) -> None:
    await edit_screen(query, texts.LIKE_PRIVATE_BLOCKED, back_home())
    await query.answer()


@router.callback_query(F.data == "menu:my_id")
async def cb_my_id(query: CallbackQuery) -> None:
    await edit_screen(
        query,
        "<b>Seu ID do Telegram</b>\n\n"
        f"<code>{query.from_user.id}</code>\n\n"
        "Toque e segure no número para copiar.",
        back_home(),
    )
    await query.answer()


@router.message(Command("ativarbot"))
async def cmd_activate_rental(
    message: Message,
    db: Database,
) -> None:
    if message.chat.type not in {"group", "supergroup"} or not message.from_user:
        await message.reply(
            "Use este comando dentro do grupo que vai receber o bot."
        )
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "Use: <code>/ativarbot ID_DA_LICENÇA</code>"
        )
        return
    try:
        rental_id = int(parts[1].strip().lstrip("#"))
    except ValueError:
        await message.reply("ID de licença inválido.")
        return

    ok = await db.bind_bot_rental(
        rental_id,
        message.from_user.id,
        message.chat.id,
    )
    if not ok:
        await message.reply(
            "Essa licença não está disponível para sua conta ou já expirou."
        )
        return

    await message.reply(
        "<b>ALUGUEL ATIVADO NESTE GRUPO</b>\n"
        f"Licença: <code>#{rental_id}</code>"
    )


@router.message(Command("id", "meuid"))
async def cmd_my_id(message: Message) -> None:
    await message.reply(
        "<b>Seu ID do Telegram</b>\n\n"
        f"<code>{message.from_user.id}</code>"
    )


ORDER_STATUS_LABELS = {
    "pending": "Aguardando pagamento",
    "paid": "Pago, preparando",
    "awaiting_id": "Pago, aguardando seu ID",
    "active": "Ativo",
    "delivered": "Entregue",
    "partial": "Entregue parcialmente, diferença devolvida",
    "failed": "Não concluído",
    "expired": "Expirado",
    "sending": "Enviando",
    "processing": "Processando",
    "review": "Em análise pela equipe",
    "refunded": "Valor devolvido ao saldo",
    "reserved": "Reservado para as 04:10",
}


@router.callback_query(F.data == "menu:orders")
async def cb_orders(query: CallbackQuery, db: Database, config: Config) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    orders = await db.recent_orders(limit=100)
    mine = [o for o in orders if o["user_id"] == query.from_user.id][:10]
    if not mine:
        text = (
            "<b>MEUS PEDIDOS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Você ainda não tem pedidos.\n\n"
            "Toque em <b>Comprar</b> no menu para fazer o primeiro."
        )
    else:
        lines = [
            "<b>MEUS PEDIDOS</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            "Seus últimos pedidos, do mais recente:",
            "",
        ]
        for o in mine:
            product = config.products.get(o["product_code"])
            title = product.title if product else o["product_code"]
            if o["product_code"] in {"kasane_produto", "gift"}:
                import json as _json

                try:
                    _meta = _json.loads(o.get("metadata") or "{}")
                    _name = _meta.get("nome") or _meta.get("gift_name")
                    if _name:
                        title = html.escape(str(_name))
                except (TypeError, ValueError):
                    pass
            status = ORDER_STATUS_LABELS.get(o["status"], o["status"])
            uid = str(o.get("game_id") or "").strip()
            days = int(o.get("plan_days") or 0)
            detail = []
            if uid:
                detail.append(f"ID <code>{html.escape(uid)}</code>")
            if days > 0:
                detail.append(f"{days} dias")
            detail.append(payment_method_label(o.get("paid_with")))
            lines.append(
                f"<b>#{o['id']} — {title}</b>\n"
                f"R$ {format_price(float(o['amount']))} · {' · '.join(detail)}\n"
                f"Status: <b>{status}</b>"
            )
            lines.append("")
        lines.append(
            "Dúvida sobre um pedido? Toque em <b>Ajuda e suporte</b> "
            "e informe o número (#)."
        )
        text = "\n".join(lines).rstrip()
    await edit_screen(query, text, back_home())


@router.callback_query(F.data == "cancel")
async def cb_cancel(
    query: CallbackQuery,
    state: FSMContext,
    config: Config,
    db: Database,
) -> None:
    await state.clear()
    lang = await user_lang(db, query.from_user)
    await edit_screen(
        query,
        await _customer_welcome(db, config, query.from_user.id, lang, query.from_user.first_name or ""),
        main_menu(False, lang),
    )
    await query.answer(t(lang, "cancelled"))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(texts.CANCELLED)
