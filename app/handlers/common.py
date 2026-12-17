"""Handlers comuns: /start, menu, navegação, cancelar, suporte, pedidos."""
from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ForceReply, Message

from app import texts
from app.config import Config
from app.database import Database
from app.i18n import LANGUAGE_FIRST, t, user_lang, welcome_text
from app.outgoing import set_current_language
from app.keyboards.inline import (
    account_menu,
    autolike_menu,
    back_home,
    back_to,
    cancel_only,
    checkout_menu,
    language_menu,
    main_menu,
    products_menu,
)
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
    return await welcome_text(db, "Aurora System", user_id, lang, name)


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
    prices = await _resolve_prices(
        db,
        config,
        query.from_user.id,
        (
            "autolike220",
            "autolike500",
            "autolike720",
            "autolike2220",
            "passe",
            "bot_rental",
            "reseller_access",
        ),
    )
    balance = await db.get_balance_cents(query.from_user.id)
    text = t(lang, "products_title") + "\n\n" + t(
        lang, "balance", balance=format_price(balance / 100)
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
    # Callback antigo (mensagens velhas): Passe vende pela Loja de
    # produtos kasane, sem chave local. Nada é cobrado aqui.
    try:
        await query.answer()
    except Exception:
        pass
    await db.clear_customer_pending_input(query.from_user.id)
    await state.clear()
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    await edit_screen(
        query,
        "<b>PASSE DE ELITE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "O Passe de Elite fica na <b>Loja de produtos</b>, com "
        "pagamento por Pix ou saldo.",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="Abrir Passe de Elite", callback_data="kp:cat:passe"
            )],
            [InlineKeyboardButton(text="‹ Voltar", callback_data="menu:products")],
        ]),
    )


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
    lang = await user_lang(db, query.from_user)
    orders_by_user = getattr(db, "orders_by_user", None)
    if callable(orders_by_user):
        mine = list(await orders_by_user(query.from_user.id, limit=10) or [])
    else:
        orders = await db.recent_orders(limit=100)
        mine = [o for o in orders if o["user_id"] == query.from_user.id][:10]
    if not mine:
        text = t(lang, "orders_empty")
    else:
        lines = [
            t(lang, "orders_title"),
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
    await edit_screen(query, text, back_home(lang))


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


# ---------------------------------------------------------------------------
# Auto Like (hub), Minha conta, Meus envios e confirmação do 2220
# ---------------------------------------------------------------------------
BR_TZ = ZoneInfo("America/Sao_Paulo")
MY_SENDS_PAGE_SIZE = 8
SEND_HISTORY_PAGE_SIZE = 7


async def _resolve_prices(
    db: Database, config: Config, user_id: int, codes: tuple[str, ...]
) -> dict[str, float]:
    """Preço por item com fallback isolado: um item falhar não apaga os outros."""
    prices: dict[str, float] = {}
    try:
        from app.catalog import price_for_user, resolve_products

        resolved = await resolve_products(config, db)
    except Exception:  # noqa: BLE001
        return prices
    for code in codes:
        try:
            rp = resolved.get(code)
            if not rp:
                continue
            price, _, _ = await price_for_user(db, rp, user_id)
            if price is not None and float(price) > 0:
                prices[code] = float(price)
        except Exception:  # noqa: BLE001
            continue
    return prices


def _field(row, *names, default=None):
    for name in names:
        if isinstance(row, dict):
            value = row.get(name)
        else:
            value = getattr(row, name, None)
        if value is not None and value != "":
            return value
    return default


def _as_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip().replace(".", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def autolike_plan_label(sub) -> str:
    """Nome do plano a partir de provider/product_code (220/500/720/2220)."""
    raw = str(
        _field(sub, "provider", "product_code", "plan", "delivery", default="")
    ).lower()
    if "2220" in raw:
        return "Auto Like 2220"
    if "720" in raw:
        return "Auto Like 720"
    if "220" in raw or "autosystem" in raw:
        return "Auto Like 220"
    if "500" in raw or "ffhub" in raw:
        return "Auto Like 500"
    return "Auto Like"


def _fmt_ts(value) -> str:
    ts = _as_int(value)
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, BR_TZ).strftime("%d/%m/%Y às %H:%M")


def _fmt_num(value) -> str:
    number = _as_int(value)
    if number is None:
        return "—"
    return f"{number:,}".replace(",", ".")


def _status_label(sub, lang: str) -> str:
    status = str(_field(sub, "status", default="active") or "active").lower()
    key = {
        "active": "status_active",
        "completed": "status_completed",
        "cancelled": "status_cancelled",
        "canceled": "status_cancelled",
    }.get(status)
    return t(lang, key) if key else status


def _sub_days(sub) -> tuple[int, int, int]:
    done = _as_int(_field(sub, "sends_done", "days_done", "done")) or 0
    total = _as_int(_field(sub, "days_total", "total_days", "days")) or 0
    return done, total, max(0, total - done)


def format_my_sends(subs, lang: str = "pt", page: int = 0):
    """Tela Meus envios: assinaturas por ID, paginada. Nunca quebra vazia."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    subs = list(subs or [])
    if not subs:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t(lang, "btn_autolike"), callback_data="menu:autolike"
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=t(lang, "btn_home"), callback_data="nav:v2:home"
                    )
                ],
            ]
        )
        return t(lang, "my_sends_empty"), markup

    pages = max(1, (len(subs) + MY_SENDS_PAGE_SIZE - 1) // MY_SENDS_PAGE_SIZE)
    page = max(0, min(int(page or 0), pages - 1))
    chunk = subs[page * MY_SENDS_PAGE_SIZE : (page + 1) * MY_SENDS_PAGE_SIZE]

    lines = [t(lang, "my_sends_title"), ""]
    rows = []
    for sub in chunk:
        plan = autolike_plan_label(sub)
        nick = str(_field(sub, "nickname", "nick", default="") or "").strip()
        game_id = str(_field(sub, "game_id", "uid", default="") or "")
        done, total, left = _sub_days(sub)
        lines.append(f"<b>{plan}</b>" + (f" · {html.escape(nick)}" if nick else ""))
        lines.append(f"ID: <code>{html.escape(game_id)}</code>")
        lines.append(
            f"{t(lang, 'lbl_days_done')}: <b>{done}/{total}</b> "
            f"({left} {t(lang, 'lbl_days_left')})"
        )
        lines.append(
            f"{t(lang, 'lbl_next_send')}: "
            f"<b>{_fmt_ts(_field(sub, 'next_send_at', 'next_send'))}</b>"
        )
        lines.append(f"{t(lang, 'lbl_status')}: <b>{_status_label(sub, lang)}</b>")
        lines.append("")
        short = plan.replace("Auto Like ", "")
        label = f"{short} · {game_id}" + (f" · {nick[:18]}" if nick else "")
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"menu:send:{_field(sub, 'id', default=0)}:0",
                )
            ]
        )
    if pages > 1:
        lines.append(t(lang, "page_line", page=page + 1, pages=pages))
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton(
                    text=t(lang, "btn_prev"),
                    callback_data=f"menu:my_sends:{page - 1}",
                )
            )
        if page < pages - 1:
            nav.append(
                InlineKeyboardButton(
                    text=t(lang, "btn_next"),
                    callback_data=f"menu:my_sends:{page + 1}",
                )
            )
        if nav:
            rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton(
                text=t(lang, "btn_autolike"), callback_data="menu:autolike"
            ),
            InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"),
        ]
    )
    return "\n".join(lines).rstrip(), InlineKeyboardMarkup(inline_keyboard=rows)


def _stage_values(row) -> tuple[int | None, int | None]:
    """Primeira/segunda etapa do 2220: colunas próprias ou JSON do raw_result."""
    stage1 = _as_int(
        _field(
            row,
            "stage1_sent",
            "first_stage_sent",
            "etapa1_sent",
            "primeira_etapa",
            "reserva_sent",
        )
    )
    stage2 = _as_int(
        _field(
            row,
            "stage2_sent",
            "second_stage_sent",
            "etapa2_sent",
            "segunda_etapa",
            "big_sent",
        )
    )
    if stage1 is not None and stage2 is not None:
        return stage1, stage2
    raw = _field(row, "raw_result", "raw", "detail")
    data = None
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            import json as _json

            data = _json.loads(raw)
        except (TypeError, ValueError):
            data = None
    if isinstance(data, dict):
        if stage1 is None:
            stage1 = _as_int(
                _field(
                    data,
                    "stage1_sent",
                    "first_stage_sent",
                    "etapa1",
                    "primeira_etapa",
                    "reserva_sent",
                    "reserva",
                )
            )
        if stage2 is None:
            stage2 = _as_int(
                _field(
                    data,
                    "stage2_sent",
                    "second_stage_sent",
                    "etapa2",
                    "segunda_etapa",
                    "big_sent",
                    "likes_2k",
                )
            )
    return stage1, stage2


def format_send_detail(sub, history, lang: str = "pt", page: int = 0):
    """Detalhe de um plano: resumo + histórico por dia paginado.

    Recibo sempre pelo delta medido (antes/depois) quando houver contador;
    no 2220 mostra antes/primeira etapa/segunda etapa/total/depois.
    """
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from app.services.likes import measured_delta

    plan = autolike_plan_label(sub)
    nick = str(_field(sub, "nickname", "nick", default="") or "").strip()
    game_id = str(_field(sub, "game_id", "uid", default="") or "")
    done, total, left = _sub_days(sub)
    lines = [
        f"<b>{plan.upper()}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    if nick:
        lines.append(f"{t(lang, 'lbl_nick')}: <b>{html.escape(nick)}</b>")
    lines.append(f"ID: <code>{html.escape(game_id)}</code>")
    lines.append(
        f"{t(lang, 'lbl_days_done')}: <b>{done}/{total}</b> "
        f"({left} {t(lang, 'lbl_days_left')})"
    )
    lines.append(
        f"{t(lang, 'lbl_next_send')}: "
        f"<b>{_fmt_ts(_field(sub, 'next_send_at', 'next_send'))}</b>"
    )
    lines.append(f"{t(lang, 'lbl_status')}: <b>{_status_label(sub, lang)}</b>")
    refund_cents = _as_int(_field(sub, "refund_cents"))
    if refund_cents:
        lines.append(
            f"{t(lang, 'lbl_refund')}: <b>R$ {format_price(refund_cents / 100)}</b>"
        )
    lines.append("")

    history = list(history or [])
    pages = max(
        1, (len(history) + SEND_HISTORY_PAGE_SIZE - 1) // SEND_HISTORY_PAGE_SIZE
    )
    page = max(0, min(int(page or 0), pages - 1))
    if not history:
        lines.append(t(lang, "history_empty"))
    else:
        chunk = history[
            page * SEND_HISTORY_PAGE_SIZE : (page + 1) * SEND_HISTORY_PAGE_SIZE
        ]
        for row in chunk:
            when = _field(row, "sent_at", "created_at", "date")
            when_text = (
                _fmt_ts(when) if _as_int(when) else str(when or "—")
            )
            before = _as_int(_field(row, "likes_before", "before"))
            after = _as_int(_field(row, "likes_after", "after"))
            delta = measured_delta(before, after)
            lines.append(f"<b>{html.escape(when_text)}</b>")
            if "2220" in plan or "720" in plan:
                stage1, stage2 = _stage_values(row)
                total_sent = delta
                if total_sent is None:
                    total_sent = _as_int(
                        _field(row, "total_sent", "likes_sent", "sent")
                    )
                if total_sent is None and stage1 is not None and stage2 is not None:
                    total_sent = stage1 + stage2
                lines.append(f"{t(lang, 'lbl_before')}: <b>{_fmt_num(before)}</b>")
                lines.append(f"{t(lang, 'lbl_stage1')}: <b>+{_fmt_num(stage1)}</b>")
                lines.append(f"{t(lang, 'lbl_stage2')}: <b>+{_fmt_num(stage2)}</b>")
                lines.append(f"{t(lang, 'lbl_total')}: <b>+{_fmt_num(total_sent)}</b>")
                lines.append(f"{t(lang, 'lbl_after')}: <b>{_fmt_num(after)}</b>")
            else:
                sent = delta
                if sent is None:
                    sent = _as_int(_field(row, "likes_sent", "sent", "total_sent"))
                lines.append(f"{t(lang, 'lbl_before')}: <b>{_fmt_num(before)}</b>")
                lines.append(f"{t(lang, 'lbl_sent')}: <b>+{_fmt_num(sent)}</b>")
                lines.append(f"{t(lang, 'lbl_after')}: <b>{_fmt_num(after)}</b>")
            lines.append("")
        if pages > 1:
            lines.append(t(lang, "page_line", page=page + 1, pages=pages))

    sub_id = _field(sub, "id", default=0)
    rows = []
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton(
                    text=t(lang, "btn_prev"),
                    callback_data=f"menu:send:{sub_id}:{page - 1}",
                )
            )
        if page < pages - 1:
            nav.append(
                InlineKeyboardButton(
                    text=t(lang, "btn_next"),
                    callback_data=f"menu:send:{sub_id}:{page + 1}",
                )
            )
        if nav:
            rows.append(nav)
    if str(_field(sub, "status", default="active")).lower() == "active" and left > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_remove_id"),
                    callback_data=f"menu:rmask:{sub_id}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t(lang, "btn_back_plain"), callback_data="menu:my_sends"
            ),
            InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"),
        ]
    )
    return "\n".join(lines).rstrip(), InlineKeyboardMarkup(inline_keyboard=rows)


def removal_text(lang: str, quote, key: str) -> str:
    """Comprovante/aviso de remoção com estorno (cliente, pt/es/en)."""
    nick = str(_field(quote, "nickname", "nick", default="") or "").strip()
    return t(
        lang,
        key,
        plan=autolike_plan_label(quote),
        nick_line=(f"\n{t(lang, 'lbl_nick')}: <b>{html.escape(nick)}</b>" if nick else ""),
        game_id=html.escape(str(_field(quote, "game_id", default="") or "")),
        days_left=int(_field(quote, "days_left", default=0) or 0),
        refund_days=int(_field(quote, "refund_days", default=0) or 0),
        refund=format_price(int(_field(quote, "refund_cents", default=0) or 0) / 100),
        balance=format_price(int(_field(quote, "balance_cents", default=0) or 0) / 100),
    )


async def _fetch_my_subs(db: Database, user_id: int) -> list:
    """Assinaturas do usuário (220/500/720/2220), com fallback gracioso."""
    subs: list = []
    seen = set()
    fetchers = []
    main = getattr(db, "autolike_subscriptions_for", None)
    if callable(main):
        fetchers.append(lambda: main(user_id=user_id, limit=100))
    extra = getattr(db, "autolike2220_subscriptions_for", None)
    if callable(extra):
        fetchers.append(lambda: extra(user_id=user_id, limit=100))
    extra720 = getattr(db, "autolike720_subscriptions_for", None)
    if callable(extra720):
        fetchers.append(lambda: extra720(user_id=user_id, limit=100))
    for fetch in fetchers:
        try:
            rows = await fetch()
        except Exception:  # noqa: BLE001
            continue
        for row in rows or []:
            key = (
                _field(row, "id"),
                str(_field(row, "provider", default="")),
                str(_field(row, "game_id", default="")),
            )
            if key in seen:
                continue
            seen.add(key)
            subs.append(row)
    subs.sort(
        key=lambda s: (
            0 if str(_field(s, "status", default="active")).lower() == "active" else 1,
            _as_int(_field(s, "next_send_at")) or 0,
            -(_as_int(_field(s, "id")) or 0),
        )
    )
    # Nick vem do histórico quando a assinatura não traz.
    for sub in subs[:24]:
        if isinstance(sub, dict) and not sub.get("nickname"):
            try:
                history = await _fetch_history(db, sub, limit=1)
            except Exception:  # noqa: BLE001
                history = []
            if history:
                nick = _field(history[0], "nickname", "nick")
                if nick:
                    sub["nickname"] = nick
    return subs


async def _fetch_history(db: Database, sub, limit: int = 200) -> list:
    sub_id = _as_int(_field(sub, "id"))
    if not sub_id:
        return []
    fetchers = []
    plan_label = autolike_plan_label(sub)
    if "2220" in plan_label:
        extra = getattr(db, "autolike2220_history", None)
        if callable(extra):
            fetchers.append(extra)
    if "720" in plan_label and "2220" not in plan_label:
        extra720 = getattr(db, "autolike720_history", None)
        if callable(extra720):
            fetchers.append(extra720)
    main = getattr(db, "autolike_history", None)
    if callable(main):
        fetchers.append(main)
    for fetch in fetchers:
        try:
            rows = await fetch(sub_id, limit=limit)
        except TypeError:
            try:
                rows = await fetch(sub_id)
            except Exception:  # noqa: BLE001
                continue
        except Exception:  # noqa: BLE001
            continue
        if rows:
            return list(rows)
    return []


async def _show_my_sends(query: CallbackQuery, db: Database, page: int = 0) -> None:
    lang = await user_lang(db, query.from_user)
    subs = await _fetch_my_subs(db, query.from_user.id)
    text, markup = format_my_sends(subs, lang, page)
    await edit_screen(query, text, markup)


@router.callback_query(F.data == "menu:autolike")
async def cb_autolike_hub(query: CallbackQuery, db: Database, config: Config) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    lang = await user_lang(db, query.from_user)
    prices = await _resolve_prices(
        db,
        config,
        query.from_user.id,
        ("autolike220", "autolike500", "autolike720", "autolike2220"),
    )
    balance = await db.get_balance_cents(query.from_user.id)
    text = t(lang, "autolike_title") + "\n\n" + t(
        lang, "balance", balance=format_price(balance / 100)
    )
    await edit_screen(query, text, autolike_menu(lang, prices))


@router.callback_query(F.data == "menu:account")
async def cb_account(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    lang = await user_lang(db, query.from_user)
    balance = await db.get_balance_cents(query.from_user.id)
    reseller = await db.is_reseller(query.from_user.id)
    text = t(
        lang,
        "account_title",
        balance=format_price(balance / 100),
        reseller=t(lang, "reseller_on") if reseller else t(lang, "reseller_off"),
        telegram_id=query.from_user.id,
    )
    await edit_screen(query, text, account_menu(lang))


@router.message(Command("conta", "minhaconta"), F.chat.type == "private")
async def cmd_account(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    lang = await user_lang(db, message.from_user)
    balance = await db.get_balance_cents(message.from_user.id)
    reseller = await db.is_reseller(message.from_user.id)
    text = t(
        lang,
        "account_title",
        balance=format_price(balance / 100),
        reseller=t(lang, "reseller_on") if reseller else t(lang, "reseller_off"),
        telegram_id=message.from_user.id,
    )
    await message.answer(text, reply_markup=account_menu(lang))


@router.callback_query(F.data == "menu:my_sends")
async def cb_my_sends(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    await _show_my_sends(query, db, 0)


@router.callback_query(F.data.regexp(r"^menu:my_sends:(\d+)$"))
async def cb_my_sends_page(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    page = int((query.data or "").rsplit(":", 1)[1])
    await _show_my_sends(query, db, page)


@router.callback_query(F.data.regexp(r"^menu:send:(\d+):(\d+)$"))
async def cb_send_detail(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    parts = (query.data or "").split(":")
    sub_id, page = int(parts[2]), int(parts[3])
    lang = await user_lang(db, query.from_user)
    subs = await _fetch_my_subs(db, query.from_user.id)
    sub = next((s for s in subs if _as_int(_field(s, "id")) == sub_id), None)
    if sub is None:
        # Só enxerga os próprios envios.
        text, markup = format_my_sends(subs, lang, 0)
        await edit_screen(query, text, markup)
        return
    history = await _fetch_history(db, sub, limit=200)
    text, markup = format_send_detail(sub, history, lang, page)
    await edit_screen(query, text, markup)


@router.callback_query(F.data.regexp(r"^menu:rmask:(\d+)$"))
async def cb_remove_ask(query: CallbackQuery, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    sub_id = int((query.data or "").rsplit(":", 1)[1])
    lang = await user_lang(db, query.from_user)
    subs = await _fetch_my_subs(db, query.from_user.id)
    sub = next((x for x in subs if _as_int(_field(x, "id")) == sub_id), None)
    if sub is None or str(_field(sub, "status", default="")).lower() != "active":
        text, markup = format_my_sends(subs, lang, 0)
        await edit_screen(query, text, markup)
        return
    quote = await db.autolike_refund_quote(sub_id)
    if not quote:
        text, markup = format_my_sends(subs, lang, 0)
        await edit_screen(query, text, markup)
        return
    if not quote.get("nickname") and sub.get("nickname"):
        quote["nickname"] = sub["nickname"]
    text = t(lang, "remove_title") + "\n" + removal_text(lang, quote, "remove_body")
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_remove_yes"),
                    callback_data=f"menu:rmdo:{sub_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_cancel"),
                    callback_data=f"menu:send:{sub_id}:0",
                )
            ],
        ]
    )
    await edit_screen(query, text, markup)


@router.callback_query(F.data.regexp(r"^menu:rmdo:(\d+)$"))
async def cb_remove_do(
    query: CallbackQuery, db: Database, config: Config, bot: Bot
) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    sub_id = int((query.data or "").rsplit(":", 1)[1])
    lang = await user_lang(db, query.from_user)
    subs = await _fetch_my_subs(db, query.from_user.id)
    sub = next((x for x in subs if _as_int(_field(x, "id")) == sub_id), None)
    if sub is None:
        text, markup = format_my_sends(subs, lang, 0)
        await edit_screen(query, text, markup)
        return
    result = await db.remove_autolike_subscription(
        sub_id, removed_by="client", actor_user_id=query.from_user.id
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_my_sends"), callback_data="menu:my_sends"
                ),
                InlineKeyboardButton(
                    text=t(lang, "btn_home"), callback_data="nav:v2:home"
                ),
            ]
        ]
    )
    if not result or result.get("already_removed"):
        await edit_screen(query, t(lang, "already_removed"), markup)
        return
    if not result.get("nickname") and sub.get("nickname"):
        result["nickname"] = sub["nickname"]
    await edit_screen(query, removal_text(lang, result, "removed_receipt"), markup)
    # Aviso ao dono: quem removeu, plano, ID, dias e estorno.
    owner_text = (
        "<b>Cliente removeu ID do Auto Like</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Cliente: <code>{query.from_user.id}</code>"
        + (f" (@{html.escape(query.from_user.username)})" if query.from_user.username else "")
        + f"\nPlano: <b>{autolike_plan_label(result)}</b>"
        + (f"\nNick: <b>{html.escape(str(result['nickname']))}</b>" if result.get("nickname") else "")
        + f"\nID: <code>{result.get('game_id')}</code>"
        + f"\nDias restantes: <b>{int(result.get('days_left') or 0)}</b>"
        + f"\nEstorno pro saldo dele: <b>R$ {format_price(int(result.get('refund_cents') or 0) / 100)}</b>"
    )
    for admin_id in config.admin_ids:
        if int(admin_id) == int(query.from_user.id):
            continue
        try:
            await bot.send_message(int(admin_id), owner_text)
        except Exception:  # noqa: BLE001
            pass


@router.message(Command("meusenvios"), F.chat.type == "private")
async def cmd_my_sends(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    lang = await user_lang(db, message.from_user)
    subs = await _fetch_my_subs(db, message.from_user.id)
    text, markup = format_my_sends(subs, lang, 0)
    await message.answer(text, reply_markup=markup)


# ---------------------------------------------------------------------------
# Auto Like 720/2220: confirmação antes de cobrar (preço do catálogo/config).
# O checkout em si (paypix/paybal:autolike720|2220:<dias>) é o fluxo existente.
# ---------------------------------------------------------------------------
_PLANOS_1301 = {
    "autolike720": ("auto720_unavailable", "confirm_720_body", "shop:auto720"),
    "autolike2220": ("auto2220_unavailable", "confirm_2220_body", "shop:auto2220"),
}


async def _show_1301_confirmation(
    target, db: Database, config: Config, days: int, code: str = "autolike2220"
) -> None:
    from decimal import Decimal

    unavailable_key, body_key, back_callback = _PLANOS_1301[code]
    user = target.from_user
    lang = await user_lang(db, user)
    unavailable_markup = back_to("menu:autolike", lang=lang, with_home=True)
    try:
        from app.catalog import price_for_user, resolve_product

        rp = await resolve_product(config, db, code)
    except Exception:  # noqa: BLE001
        rp = None
    # Sem produto, sem credencial (service_ready) ou sem preço: indisponível
    # e nada é cobrado.
    if (
        not rp
        or not getattr(rp, "service_ready", True)
        or getattr(rp, "stock", -1) == 0
    ):
        text = t(lang, unavailable_key)
        if isinstance(target, CallbackQuery):
            await edit_screen(target, text, unavailable_markup)
        else:
            await target.answer(text, reply_markup=unavailable_markup)
        return
    try:
        unit_price, _, _ = await price_for_user(db, rp, user.id)
    except Exception:  # noqa: BLE001
        unit_price = Decimal("0")
    if unit_price is None or Decimal(str(unit_price)) <= 0:
        text = t(lang, unavailable_key)
        if isinstance(target, CallbackQuery):
            await edit_screen(target, text, unavailable_markup)
        else:
            await target.answer(text, reply_markup=unavailable_markup)
        return

    unit = Decimal(str(unit_price)).quantize(Decimal("0.01"))
    total = (unit * Decimal(days)).quantize(Decimal("0.01"))
    balance_cents = await db.get_balance_cents(user.id)
    balance = (Decimal(balance_cents) / Decimal(100)).quantize(Decimal("0.01"))
    missing = total - balance
    text = (
        t(lang, "confirm_title")
        + "\n━━━━━━━━━━━━━━━━━━━━\n"
        + t(
            lang,
            body_key,
            days=days,
            unit=format_price(unit),
            total=format_price(total),
            balance=format_price(balance),
        )
    )
    if missing > 0:
        text += "\n\n" + t(lang, "missing_balance", amount=format_price(missing))
    text += "\n\n" + t(lang, "region_br_only")
    markup = checkout_menu(
        code,
        ref_value=str(days),
        allow_balance=True,
        back_callback=back_callback,
        lang=lang,
        add_balance=missing > 0,
    )
    if isinstance(target, CallbackQuery):
        await edit_screen(target, text, markup)
    else:
        await target.answer(text, reply_markup=markup)


async def _show_2220_confirmation(target, db: Database, config: Config, days: int) -> None:
    await _show_1301_confirmation(target, db, config, days, "autolike2220")


@router.callback_query(F.data.regexp(r"^days:(autolike720|autolike2220):(\d+)$"))
async def cb_1301_days(query: CallbackQuery, db: Database, config: Config) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    parts = (query.data or "").split(":")
    code, days = parts[1], int(parts[2])
    if not 1 <= days <= 90:
        lang = await user_lang(db, query.from_user)
        await query.answer(t(lang, "invalid_days"), show_alert=True)
        return
    await _show_1301_confirmation(query, db, config, days, code)


# Nome histórico do handler do 2220.
cb_2220_days = cb_1301_days


@router.callback_query(F.data.regexp(r"^dayscustom:(autolike720|autolike2220)$"))
async def cb_1301_custom_days(query: CallbackQuery, state: FSMContext, db: Database) -> None:
    try:
        await query.answer()
    except Exception:
        pass
    code = (query.data or "").split(":", 1)[1]
    lang = await user_lang(db, query.from_user)
    await db.set_customer_pending_input(
        query.from_user.id, f"{code}_days", code, ttl_seconds=600
    )
    await state.clear()
    ref = "A720DAYS" if code == "autolike720" else "A2220DAYS"
    await query.message.answer(
        t(lang, "choose_period_title") + f"\n\nREF: {ref}",
        reply_markup=ForceReply(
            selective=True,
            input_field_placeholder="Ex.: 33",
        ),
    )


cb_2220_custom_days = cb_1301_custom_days


@router.message(
    F.chat.type == "private",
    F.text.regexp(r"^\s*(?:[1-9]|[1-8][0-9]|90)\s*$"),
)
async def msg_1301_custom_days(
    message: Message, state: FSMContext, db: Database, config: Config
) -> None:
    if not message.from_user:
        raise SkipHandler
    pending = await db.get_customer_pending_input(message.from_user.id)
    if not pending or pending.get("action") not in {
        "autolike720_days", "autolike2220_days",
    }:
        # Não é a resposta do período do 720/2220: outros fluxos tratam o número.
        raise SkipHandler
    code = str(pending.get("value") or pending["action"].rsplit("_days", 1)[0])
    if code not in _PLANOS_1301:
        raise SkipHandler
    days = int((message.text or "").strip())
    await db.clear_customer_pending_input(message.from_user.id)
    await state.clear()
    await _show_1301_confirmation(message, db, config, days, code)


msg_2220_custom_days = msg_1301_custom_days


@router.message(F.reply_to_message.text.regexp(r"REF:\s*A(720|2220)DAYS"))
async def msg_1301_custom_days_reply(
    message: Message, state: FSMContext, db: Database, config: Config
) -> None:
    if not message.from_user:
        return
    import re

    match = re.search(r"REF:\s*A(720|2220)DAYS", message.reply_to_message.text or "")
    code = "autolike720" if match and match.group(1) == "720" else "autolike2220"
    lang = await user_lang(db, message.from_user)
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.reply(t(lang, "invalid_days"))
        return
    if not 1 <= days <= 90:
        await message.reply(t(lang, "invalid_days"))
        return
    await db.clear_customer_pending_input(message.from_user.id)
    await state.clear()
    await _show_1301_confirmation(message, db, config, days, code)


msg_2220_custom_days_reply = msg_1301_custom_days_reply
