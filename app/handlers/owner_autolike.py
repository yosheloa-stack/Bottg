"""Comando de Auto Like (220, 500, 720 e 2220) exclusivo dos donos."""
from __future__ import annotations

import html
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import Config
from app.database import Database
from app.autolike_report import REGIONS, activation_text, send_fancy
from app.owner_auth import resolve_owner_id
from app.services.ffhub_shop import FFHubShopApi, parse_like_delivery
from app.handlers.common import removal_text
from app.utils import clean_game_id, format_price

router = Router(name="owner_autolike")


TZ_BR = ZoneInfo("America/Sao_Paulo")


def _valid_uid(uid: str) -> bool:
    return uid.isdigit() and 8 <= len(uid) <= 11


def _to_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip().replace(".", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def _fmt_time(timestamp: int | None) -> str:
    if not timestamp:
        return "—"
    return datetime.fromtimestamp(int(timestamp), TZ_BR).strftime("%d/%m/%Y às %H:%M")


@router.message(Command("autolike"))
async def cmd_owner_autolike(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
    kasane500_api,
    bot: Bot,
) -> None:
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        await message.reply("<b>Comando exclusivo dos donos.</b>")
        return

    args = (command.args or "").split()
    if not args:
        await message.reply(
            "<b>AUTO LIKE • DONO</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Ativar (região BR):\n"
            "<code>/autolike 220 ID DIAS</code> — 220 likes/dia às 04:00\n"
            "<code>/autolike 500 ID DIAS</code> — aprox. 500 a 1.000 likes/dia às 05:00\n"
            "<code>/autolike 720 ID DIAS</code> — 720 likes/dia às 06:10\n"
            "<code>/autolike 2220 ID DIAS</code> — 2.220 likes/dia às 04:10\n"
            "<code>/autolike ID DIAS</code> — mesmo que o 500\n\n"
            "Exemplo:\n"
            "<code>/autolike 2220 813856263 7</code>\n\n"
            "Gerenciar (220, 500, 720 e 2220):\n"
            "<code>/autolike list</code>\n"
            "<code>/autolike status ID</code>\n"
            "<code>/autolike cancel ID</code>\n"
            "<code>/removerid</code> — remover ID de qualquer plano\n\n"
            "1 envio por dia, região BR.\n"
            "Mesmo ID + mesmo plano: os dias somam, sem duplicar envio."
        )
        return

    action = args[0].lower()

    if action in {"list", "lista"}:
        subs = []
        fetch_all = getattr(db, "active_autolikes_all", None)
        if callable(fetch_all):
            try:
                subs = list(await fetch_all(limit=90) or [])
            except Exception:  # noqa: BLE001
                subs = []
        if not subs:
            try:
                subs = list(
                    await db.active_ffhub_autolikes_with_stats(limit=50) or []
                )
            except Exception:  # noqa: BLE001
                subs = []
        if not subs:
            await message.reply(
                "<b>Auto Likes ativos</b>\n\nNenhum ativo (220, 500, 720 ou 2220)."
            )
            return

        lines = ["<b>AUTO LIKES ATIVOS</b>", "━━━━━━━━━━━━━━━━━━━━"]
        for sub in subs:
            done = int(sub.get("sends_done") or 0)
            total = int(sub.get("days_total") or 0)
            nick = html.escape(str(sub.get("nickname") or "Jogador"))
            lines.extend(
                [
                    f"<b>Auto Like {_plan_label(sub)}</b> · <b>{nick}</b>",
                    f"<code>{sub['game_id']}</code>",
                    f"Envios: <b>{done}/{total}</b> "
                    f"({max(0, total - done)} restantes)",
                    f"Próximo: <b>{_fmt_time(sub.get('next_send_at'))}</b>",
                    "",
                ]
            )
        await message.reply("\n".join(lines).rstrip())
        return

    if action in {"status", "ver"}:
        if len(args) < 2:
            await message.reply("Use: <code>/autolike status ID</code>")
            return

        uid = clean_game_id(args[1])
        if not _valid_uid(uid):
            await message.reply("ID inválido.")
            return

        subs = []
        fetch = getattr(db, "autolike_subscriptions_for", None)
        if callable(fetch):
            try:
                subs = list(await fetch(game_id=uid, limit=10) or [])
            except Exception:  # noqa: BLE001
                subs = []
        if not subs:
            sub = await db.get_ffhub_autolike_status(uid)
            subs = [sub] if sub else []
        if not subs:
            await message.reply(
                "Nenhum Auto Like (220, 500, 720 ou 2220) encontrado para esse ID."
            )
            return

        lines = ["<b>STATUS DO AUTO LIKE</b>", "━━━━━━━━━━━━━━━━━━━━"]
        for sub in subs:
            done = int(sub.get("sends_done") or 0)
            total = int(sub.get("days_total") or 0)
            remaining = max(0, total - done)
            nick = html.escape(str(sub.get("nickname") or "Jogador"))
            status_label = {
                "active": "Ativo",
                "completed": "Concluído",
                "cancelled": "Cancelado",
            }.get(str(sub.get("status")), str(sub.get("status") or "—"))
            lines.extend(
                [
                    f"<b>Auto Like {_plan_label(sub)}</b>",
                    f"Nick: <b>{nick}</b>",
                    f"ID: <code>{uid}</code>",
                    f"Status: <b>{status_label}</b>",
                    f"Envios: <b>{done}/{total}</b>",
                    f"Restantes: <b>{remaining}</b>",
                ]
            )
            if sub.get("total_likes_sent") is not None:
                lines.append(
                    f"Total enviado: <b>+{int(sub.get('total_likes_sent') or 0)}</b>"
                )
            if sub.get("last_likes_before") is not None:
                lines.append(f"Likes antes: <b>{sub['last_likes_before']}</b>")
            if sub.get("last_likes_after") is not None:
                lines.append(f"Likes depois: <b>{sub['last_likes_after']}</b>")
            if sub.get("status") == "active":
                lines.append(
                    f"Próximo envio: <b>{_fmt_time(sub.get('next_send_at'))}</b>"
                )
            lines.append(f"Cadastrado: <b>{_fmt_time(sub.get('created_at'))}</b>")
            lines.append("")

        await message.reply("\n".join(lines).rstrip())
        return

    if action in {"cancel", "cancelar", "del", "remove"}:
        if len(args) < 2:
            await message.reply(
                "Use: <code>/autolike cancel ID</code>"
            )
            return
        uid = clean_game_id(args[1])
        if not _valid_uid(uid):
            await message.reply("ID inválido.")
            return

        text, markup = await _removal_menu_for_uid(db, uid)
        await message.reply(text, reply_markup=markup)
        return

    # /autolike [220|500|720|2220] ID DIAS [BR] — sem plano, é o 500 (compat).
    plan = "500"
    rest = args
    if args[0] in {"220", "500", "720", "2220"}:
        plan = args[0]
        rest = args[1:]
    if not rest:
        await message.reply(
            "Use: <code>/autolike 220 ID DIAS</code>, "
            "<code>/autolike 500 ID DIAS</code>, "
            "<code>/autolike 720 ID DIAS</code> ou "
            "<code>/autolike 2220 ID DIAS</code>"
        )
        return

    uid = clean_game_id(rest[0])
    if not _valid_uid(uid):
        await message.reply(
            "ID inválido.\n"
            "Use: <code>/autolike ID DIAS</code>"
        )
        return

    if len(rest) < 2:
        await message.reply(
            "Informe a quantidade de dias.\n"
            "Exemplo: <code>/autolike 813856263 7</code>"
        )
        return

    try:
        days = int(rest[1])
    except ValueError:
        await message.reply("A quantidade de dias precisa ser um número.")
        return

    max_days = 365 if plan == "500" else 90
    if not 1 <= days <= max_days:
        await message.reply(f"Use entre <b>1 e {max_days} dias</b>.")
        return

    region = rest[2].upper() if len(rest) >= 3 else "BR"
    if region != "BR":
        # O envio diário não recebe outra região: trava BR dizendo na tela.
        await message.reply(
            "<b>Região não disponível.</b>\n\n"
            "Os envios de Auto Like funcionam somente para contas da "
            "região <b>BR</b> no momento. Nada foi ativado."
        )
        return

    provider = {"220": "autosystem", "500": "ffhub", "720": "kasane720", "2220": "reserva2220"}[plan]
    plan_label, per_send = {
        "220": ("220 LIKE", "220 likes"),
        "500": ("500/1000+ LIKE", "500 a 1.000 likes"),
        "720": ("720 LIKE", "720 likes"),
        "2220": ("2220 LIKE", "2.220 likes"),
    }[plan]

    if plan == "500" and not kasane500_api.configured:
        await message.reply(
            "<b>Serviço do Auto Like 500 não configurado.</b>\n"
            "Falta a chave de serviço da kasane (BOTTG_SERVICE_KEY)."
        )
        return

    notify_chat_id = (
        message.chat.id
        if message.chat.type in {"group", "supergroup"}
        else None
    )
    notify_thread_id = (
        message.message_thread_id
        if notify_chat_id is not None
        else None
    )

    # Mesmo ID + mesmo plano já ativo: soma dias, nunca duplica o envio.
    existing = None
    fetch = getattr(db, "autolike_subscriptions_for", None)
    if callable(fetch):
        try:
            for row in await fetch(game_id=uid, limit=10) or []:
                if (
                    str(row.get("provider") or "") == provider
                    and str(row.get("status") or "active") == "active"
                ):
                    existing = row
                    break
        except Exception:  # noqa: BLE001
            existing = None

    if existing is not None:
        extended = False
        for name in (
            "extend_autolike_subscription",
            "add_autolike_days",
            "extend_autolike_days",
        ):
            extend = getattr(db, name, None)
            if callable(extend):
                try:
                    await extend(int(existing["id"]), days)
                    extended = True
                except TypeError:
                    try:
                        await extend(
                            subscription_id=int(existing["id"]), days=days
                        )
                        extended = True
                    except Exception:  # noqa: BLE001
                        extended = False
                except Exception:  # noqa: BLE001
                    extended = False
                break
        if extended:
            total = int(existing.get("days_total") or 0) + days
            done = int(existing.get("sends_done") or 0)
            await message.reply(
                f"<b>Auto Like {plan}: dias somados</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"ID: <code>{uid}</code>\n"
                f"Assinatura: <code>#{existing['id']}</code>\n"
                f"Dias adicionados: <b>+{days}</b>\n"
                f"Envios: <b>{done}/{total}</b> "
                f"({max(0, total - done)} restantes)\n"
                f"Próximo envio: <b>{_fmt_time(existing.get('next_send_at'))}</b>"
            )
            return
        if plan != "500":
            await message.reply(
                f"<b>Esse ID já possui Auto Like {plan} ativo.</b>\n\n"
                f"ID: <code>{uid}</code>\n"
                f"Assinatura: <code>#{existing['id']}</code>\n\n"
                "Os dias não foram somados automaticamente nesta ativação "
                "manual. Use "
                f"<code>/autolike status {uid}</code> para consultar."
            )
            return
        # 500: segue para o create do dono, que vincula o grupo de avisos.

    if plan == "500":
        sub_id, created = await db.create_owner_ffhub_autolike_subscription(
            user_id=owner_id,
            game_id=uid,
            days_total=days,
            notify_chat_id=notify_chat_id,
            notify_thread_id=notify_thread_id,
        )
        if sub_id and (created or len(rest) >= 3):
            await db.set_autolike_region(subscription_id=int(sub_id), region=region)

        if not created:
            extra = (
                "\n<b>Notificações deste Auto Like vinculadas a este grupo.</b>"
                if notify_chat_id is not None
                else ""
            )
            await message.reply(
                "<b>Esse ID já possui Auto Like 500 ativo.</b>\n\n"
                f"ID: <code>{uid}</code>\n"
                f"Assinatura: <code>#{sub_id}</code>"
                f"{extra}\n\n"
                "Os dias não foram somados automaticamente nesta ativação "
                "manual.\n"
                f"Use <code>/autolike status {uid}</code> para consultar."
            )
            return
        next_send_ts = None
        sub = await db.get_ffhub_autolike_status(uid)
        if sub:
            next_send_ts = sub.get("next_send_at")
    else:
        # 220/720/2220 manual do dono: pedido sintético negativo único; a
        # criação soma dias se já houver assinatura ativa do mesmo dono.
        synthetic_order_id = -int(time.time() * 1000)
        try:
            if plan == "220":
                result = await db.create_autosystem_autolike_subscription(
                    order_id=synthetic_order_id,
                    user_id=owner_id,
                    game_id=uid,
                    days_total=days,
                )
            else:
                create = getattr(db, f"create_autolike{plan}_subscription", None)
                if not callable(create):
                    await message.reply(
                        f"<b>Auto Like {plan} ainda não está ligado no banco.</b>\n"
                        "Nada foi ativado."
                    )
                    return
                result = await create(
                    order_id=synthetic_order_id,
                    user_id=owner_id,
                    game_id=uid,
                    days_total=days,
                )
        except Exception:  # noqa: BLE001
            await message.reply(
                f"<b>Não consegui ativar o Auto Like {plan} agora.</b>\n"
                "Nada foi ativado. Tente novamente em instantes."
            )
            return
        sub_id = int(result[0]) if isinstance(result, (tuple, list)) else int(result)
        await db.set_autolike_region(subscription_id=int(sub_id), region=region)
        next_send_ts = None
        get_sub = getattr(db, "get_autolike_subscription", None)
        if callable(get_sub):
            try:
                sub = await get_sub(int(sub_id))
            except Exception:  # noqa: BLE001
                sub = None
            if sub:
                next_send_ts = sub.get("next_send_at")
        if not next_send_ts and plan in {"720", "2220"}:
            now = datetime.now(TZ_BR)
            _h, _m = (6, 10) if plan == "720" else (4, 10)
            target = now.replace(hour=_h, minute=_m, second=0, microsecond=0)
            if now >= target:
                target += timedelta(days=1)
            next_send_ts = int(target.timestamp())

    footer = (
        "As entregas também serão avisadas neste grupo."
        if notify_chat_id is not None
        else "As entregas serão avisadas no privado."
    )
    if plan in {"720", "2220"}:
        _hora = "06:10" if plan == "720" else "04:10"
        footer = f"Envio diário às <b>{_hora}</b> (horário de Brasília).\n" + footer
    await send_fancy(
        bot,
        db,
        message.chat.id,
        activation_text(
            plan=plan_label,
            uid=uid,
            region=region,
            days=days,
            per_send=per_send,
            next_send_ts=int(next_send_ts) if next_send_ts else None,
            footer=footer,
        ),
        reply_to_message_id=message.message_id,
        **(
            {"message_thread_id": message.message_thread_id}
            if message.is_topic_message and message.message_thread_id
            else {}
        ),
    )


# ---------- Remover ID do Auto Like 220 / 500 / 720 / 2220 ----------
PLAN_LABEL = {"ffhub": "500", "autosystem": "220", "kasane720": "720", "reserva2220": "2220"}


def _plan_label(sub: dict) -> str:
    raw = str(sub.get("provider") or sub.get("product_code") or "ffhub").lower()
    if "2220" in raw:
        return "2220"
    if "720" in raw:
        return "720"
    if "220" in raw or "autosystem" in raw:
        return "220"
    return PLAN_LABEL.get(raw, "500")


def _removed_text(uid: str, removed: list[dict]) -> str:
    if not removed:
        return "Esse ID não está cadastrado em nenhum Auto Like ativo (220, 500, 720 ou 2220)."
    lines = [
        "<b>ID removido do Auto Like</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"ID: <code>{uid}</code>",
    ]
    for sub in removed:
        nick = str(sub.get("nickname") or "").strip()
        lines.append(
            f"Plano: <b>Auto Like {_plan_label(sub)}</b>"
            + (f" · {html.escape(nick)}" if nick else "")
        )
        lines.append(f"Cliente: <code>{sub.get('user_id')}</code>")
        lines.append(
            f"Dias restantes: <b>{int(sub.get('days_left') or 0)}</b> · "
            f"Estorno pro saldo dele: "
            f"<b>R$ {format_price(int(sub.get('refund_cents') or 0) / 100)}</b>"
        )
    lines.append("")
    lines.append("Esse ID não recebe mais likes automáticos. Cliente avisado.")
    return "\n".join(lines)


async def _notify_client_removed(bot: Bot, db: Database, result: dict) -> None:
    """Avisa o cliente (no idioma dele) da remoção pelo dono + estorno."""
    from types import SimpleNamespace

    from app.i18n import user_lang

    try:
        lang = await user_lang(
            db, SimpleNamespace(id=int(result["user_id"]), language_code=None)
        )
        await bot.send_message(
            int(result["user_id"]),
            removal_text(lang, result, "removed_by_owner_notice"),
        )
    except Exception:  # noqa: BLE001 - cliente pode ter bloqueado o bot
        pass


async def _removal_menu_for_uid(
    db: Database, uid: str
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Planos ativos daquele ID, pra dono confirmar um a um com estorno."""
    subs = [
        sub
        for sub in await db.autolike_subscriptions_for(game_id=uid, limit=20)
        if sub.get("status") == "active"
        and int(sub.get("sends_done") or 0) < int(sub.get("days_total") or 0)
    ]
    if not subs:
        return _removed_text(uid, []), None
    lines = [
        "<b>REMOVER ID DO AUTO LIKE</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"ID: <code>{uid}</code>",
        "Toque no plano que deseja remover (cliente é avisado e estornado):",
        "",
    ]
    rows = []
    for sub in subs:
        plan = _plan_label(sub)
        quote = await db.autolike_refund_quote(int(sub["id"])) or {}
        done = int(sub.get("sends_done") or 0)
        total = int(sub.get("days_total") or 0)
        lines.append(
            f"• <b>{plan}</b> · {done}/{total} · cliente "
            f"<code>{sub.get('user_id')}</code> · estorno "
            f"R$ {format_price(int(quote.get('refund_cents') or 0) / 100)}"
        )
        rows.append(
            [InlineKeyboardButton(
                text=f"Remover {plan} · {uid}",
                callback_data=f"alrm:ask:{sub['id']}",
            )]
        )
    rows.append([InlineKeyboardButton(text="Fechar", callback_data="alrm:close")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _removal_menu(db: Database) -> tuple[str, InlineKeyboardMarkup | None]:
    subs = await db.active_autolikes_all(limit=90)
    if not subs:
        return "<b>REMOVER ID DO AUTO LIKE</b>\n\nNenhum ID ativo no 220, 500, 720 ou 2220.", None

    lines = [
        "<b>REMOVER ID DO AUTO LIKE</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        "Toque no ID que deseja remover.",
        "Ou use: <code>/removerid ID</code>",
        "",
    ]
    rows = []
    for sub in subs:
        plan = _plan_label(sub)
        nick = str(sub.get("nickname") or "").strip()
        done = int(sub.get("sends_done") or 0)
        total = int(sub.get("days_total") or 0)
        quote = await db.autolike_refund_quote(int(sub["id"])) or {}
        lines.append(
            f"• <b>{plan}</b> · <code>{sub['game_id']}</code>"
            + (f" · {html.escape(nick)}" if nick else "")
            + f" · {done}/{total}"
            + f" · cliente <code>{sub.get('user_id')}</code>"
            + f" · estorno R$ {format_price(int(quote.get('refund_cents') or 0) / 100)}"
        )
        label = f"{plan} · {sub['game_id']}"
        if nick:
            label += f" · {nick[:16]}"
        rows.append(
            [InlineKeyboardButton(text=label, callback_data=f"alrm:ask:{sub['id']}")]
        )
    rows.append([InlineKeyboardButton(text="Fechar", callback_data="alrm:close")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("removerid", "rmid", "removerautolike"))
async def cmd_remove_autolike_id(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
    bot: Bot,
) -> None:
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        await message.reply("<b>Comando exclusivo dos donos.</b>")
        return

    arg = (command.args or "").strip()
    if arg:
        uid = clean_game_id(arg.split()[0])
        if not _valid_uid(uid):
            await message.reply("ID inválido.")
            return
        text, markup = await _removal_menu_for_uid(db, uid)
        await message.reply(text, reply_markup=markup)
        return

    text, markup = await _removal_menu(db)
    await message.reply(text, reply_markup=markup)


@router.callback_query(F.data.startswith("alrm:"))
async def cb_remove_autolike_id(
    call: CallbackQuery,
    config: Config,
    db: Database,
    bot: Bot,
) -> None:
    if not call.from_user or call.from_user.id not in config.admin_ids:
        await call.answer("Exclusivo dos donos.", show_alert=True)
        return

    parts = (call.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "close":
        await call.answer()
        try:
            await call.message.delete()
        except Exception:  # noqa: BLE001
            pass
        return

    if action == "list":
        text, markup = await _removal_menu(db)
        await call.answer()
        await call.message.edit_text(text, reply_markup=markup)
        return

    try:
        sub_id = int(parts[2])
    except (IndexError, ValueError):
        await call.answer()
        return

    sub = await db.get_autolike_subscription(sub_id)
    if not sub or sub.get("status") != "active":
        await call.answer("Esse ID já não está ativo.", show_alert=True)
        text, markup = await _removal_menu(db)
        await call.message.edit_text(text, reply_markup=markup)
        return

    if action == "ask":
        await call.answer()
        quote = await db.autolike_refund_quote(sub_id) or {}
        nick = str(quote.get("nickname") or sub.get("nickname") or "").strip()
        await call.message.edit_text(
            "<b>Confirmar remoção?</b>\n\n"
            f"Plano: <b>Auto Like {_plan_label(sub)}</b>\n"
            + (f"Nick: <b>{html.escape(nick)}</b>\n" if nick else "")
            + f"ID: <code>{sub['game_id']}</code>\n"
            f"Cliente: <code>{sub.get('user_id')}</code>\n"
            f"Envios: <b>{int(sub.get('sends_done') or 0)}/{int(sub.get('days_total') or 0)}</b>\n"
            f"Dias restantes: <b>{int(quote.get('days_left') or 0)}</b>\n"
            f"Estorno pro saldo do cliente: "
            f"<b>R$ {format_price(int(quote.get('refund_cents') or 0) / 100)}</b>\n\n"
            "Depois de remover, esse ID para de receber likes e o cliente "
            "é avisado com o estorno.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Sim, remover e estornar",
                            callback_data=f"alrm:do:{sub_id}",
                        ),
                        InlineKeyboardButton(
                            text="Voltar", callback_data="alrm:list"
                        ),
                    ]
                ]
            ),
        )
        return

    if action == "do":
        result = await db.remove_autolike_subscription(
            sub_id, removed_by="owner", actor_user_id=call.from_user.id
        )
        removed = (
            [result] if result and not result.get("already_removed") else []
        )
        if removed:
            await _notify_client_removed(bot, db, result)
        await call.answer("ID removido." if removed else "Já estava removido.")
        await call.message.edit_text(
            _removed_text(str(sub["game_id"]), removed),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Remover outro ID", callback_data="alrm:list"
                        )
                    ]
                ]
            ),
        )
        return

    await call.answer()
