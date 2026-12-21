"""Layout estilizado do Auto Like 220 e relatório diário de envios.

Emojis animados (custom emoji): o Telegram só renderiza custom emoji enviados
por bots que tenham um username colecionável comprado no Fragment. O bot já
fica preparado: o dono responde, com /emojis, a uma mensagem que contenha os
emojis premium desejados; cada emoji comum dos layouts passa a ser trocado
pela versão animada correspondente. Se o Telegram recusar, a mensagem é
reenviada com os emojis normais.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import datetime, timedelta

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import Message

from app.announcements import _acquire_markup, _target, _user_label
from app.config import Config
from app.database import Database
from app.database.db import BRAZIL_TZ
from app.owner_auth import resolve_owner_id

logger = logging.getLogger(__name__)
router = Router(name="autolike_report")

EMOJI_SETTING = "CUSTOM_EMOJI_MAP"
REPORT_SETTING = "AUTOLIKE_REPORT_LAST_DATE"
REPORT_HOUR, REPORT_MINUTE = 23, 55
LINE = "━" * 20

# Regiões (servidores do Free Fire) oferecidas no cadastro do ID, em ordem.
REGIONS: dict[str, str] = {
    "BR": "", "IND": "", "US": "", "NA": "", "SAC": "",
    "ME": "", "ID": "", "TH": "", "VN": "",
    "SG": "", "PK": "", "BD": "", "TW": "",
    "RU": "", "EU": "",
}
_FLAGS = {**REGIONS, "IN": "", "SA": "", "LATAM": ""}


def region_flag(region: str | None) -> str:
    """Sigla da região (sem bandeira: o bot não usa emoji)."""
    return (region or "BR").upper()


# --------------------------------------------------------------- texto bold
def bold(text: str) -> str:
    """Texto puro (layout limpo, sem letras estilizadas)."""
    return text


def _fmt(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def progress_bar(done: int, total: int, size: int = 10) -> str:
    pct = 100 if total <= 0 else max(0, min(100, round(done * 100 / total)))
    filled = round(pct * size / 100)
    return f"{'▰' * filled}{'▱' * (size - filled)} {pct}%"


# ------------------------------------------------------------ custom emoji
def _norm(s: str) -> str:
    return s.replace("", "")


async def _emoji_map(db: Database) -> dict[str, str]:
    raw = await db.get_owner_setting(EMOJI_SETTING)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except ValueError:
        return {}


def apply_custom_emoji(text: str, mapping: dict[str, str]) -> str:
    if not mapping:
        return text
    keys = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(
        "|".join("?".join(map(re.escape, k)) + "?" for k in keys)
    )
    # Não troca dentro de tags HTML (atributos, etc.).
    parts = re.split(r"(<[^>]+>)", text)
    for i, part in enumerate(parts):
        if part.startswith("<"):
            continue
        parts[i] = pattern.sub(
            lambda m: (
                f'<tg-emoji emoji-id="{mapping[_norm(m.group(0))]}">'
                f"{m.group(0)}</tg-emoji>"
            ),
            part,
        )
    return "".join(parts)


async def edit_fancy(target: Message, db: Database, text: str, **kwargs) -> None:
    """Edita a mensagem com o layout limpo (sem emoji)."""
    await target.edit_text(text, **kwargs)


async def send_fancy(bot: Bot, db: Database, chat_id: int, text: str, **kwargs) -> None:
    """Envia o layout limpo (sem emoji, pelo filtro de saída normal)."""
    await bot.send_message(chat_id, text, **kwargs)


@router.message(Command("emojis"))
async def cmd_emojis(message: Message, bot: Bot, config: Config, db: Database) -> None:
    if await resolve_owner_id(message, bot, config) is None:
        return
    arg = (message.text or "").split(maxsplit=1)
    if len(arg) > 1 and arg[1].strip().lower() in {"limpar", "reset", "off"}:
        await db.set_owner_setting(EMOJI_SETTING, "{}")
        await message.reply("Emojis animados removidos. Layouts voltam aos emojis normais.")
        return

    src = message.reply_to_message
    entities = (src.entities or src.caption_entities or []) if src else []
    body = (src.text or src.caption or "") if src else ""
    found: dict[str, str] = {}
    for ent in entities:
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            found[_norm(ent.extract_from(body))] = ent.custom_emoji_id
    if not found:
        mapping = await _emoji_map(db)
        await message.reply(
            "<b>Emojis animados dos layouts</b>\n\n"
            "Responda com <code>/emojis</code> a uma mensagem que tenha os emojis "
            "premium que você quer usar (ex.: ). "
            "Cada um substitui o emoji comum igual nos layouts.\n"
            "<code>/emojis limpar</code> remove tudo.\n\n"
            f"Configurados agora: <b>{len(mapping)}</b>\n\n"
            "O Telegram só mostra emoji animado enviado por bot se o bot tiver "
            "um username colecionável comprado no Fragment. Sem isso, aparecem os "
            "emojis normais."
        )
        return
    mapping = await _emoji_map(db)
    mapping.update(found)
    await db.set_owner_setting(EMOJI_SETTING, json.dumps(mapping, ensure_ascii=False))
    await message.reply(
        f"<b>{len(found)}</b> emoji(s) salvos: {' '.join(found)}\n"
        f"Total configurado: <b>{len(mapping)}</b>"
    )


# ------------------------------------------------- layout Auto Like 220/500
# Modelo 3 Minimalista (Yosh escolheu no /previewlike 18/12): sucesso enxuto,
# emoji Premium colorido igual função, blockquote expandable, assinatura em
# letras. Cliente vê só total medido — sem etapa, sem nome de fornecedor.
def _nick_real(nickname) -> str:
    nick = str(nickname or "").strip()
    return "" if nick.lower() in {"", "jogador"} else nick


def _linhas_contador(before, after, sent: int, *, hoje: bool) -> list[str]:
    """Recibo um item por linha (Yosh 19/12): antes, depois e total
    separados, nunca tudo junto numa linha só."""
    from app.premium import emoji_premium as e

    sufixo = " hoje" if hoje else ""
    linhas = []
    if before is not None:
        linhas.append(f"{e('likes')} Antes: <b>{_fmt(before)}</b>")
    if after is not None:
        linhas.append(f"{e('likes')} Depois: <b>{_fmt(after)}</b>")
    linhas.append(
        f"{e('presente')} Total recebido{sufixo}: <b>+{_fmt(sent)}</b>"
    )
    return linhas


def autolike_layout_text(
    *,
    plan: str = "220 LIKE",
    title: str = "AUTOLIKE SEND SUCCESS",
    nickname: str,
    uid: str,
    region: str,
    sent: int,
    before: int | None,
    after: int | None,
    done: int,
    total: int,
    client_label: str | None = None,
    accumulated: int | None = None,
    elapsed: float | None = None,
) -> str:
    from app.premium import emoji_premium as e
    from app.premium import titulo_letras

    nick = _nick_real(nickname)
    eh_like = (title or "").strip().upper().startswith("LIKE SEND")
    restantes = max(0, int(total) - int(done)) if total else 0
    if eh_like:
        linhas = [f"{e('likes')} <b>Like enviado</b>"]
        if nick:
            linhas.append(f"{e('conta')} Nick: <b>{html.escape(nick)}</b>")
        linhas.append(f"{e('conta')} ID: <code>{html.escape(str(uid))}</code>")
        linhas += _linhas_contador(before, after, sent, hoje=False)
        linhas += [
            "",
            "<blockquote expandable>"
            f"{e('verificar')} Entrega conferida antes e depois\n"
            f"{e('autolike')} Quer todo dia? Ativa o Auto Like no bot"
            "</blockquote>",
            titulo_letras("AURORA"),
        ]
        return "\n".join(linhas)
    plano_num = re.search(r"[\d.]+", str(plan or ""))
    por_dia = plano_num.group(0) if plano_num else _fmt(sent)
    proximo = (
        f"{e('historico')} Próximo envio automático amanhã"
        if restantes > 0 else f"{e('historico')} Plano concluído"
    )
    extra = ""
    if accumulated is not None:
        extra = f"\n{e('presente')} Total acumulado: <b>+{_fmt(accumulated)}</b>"
    linhas = [f"{e('autolike')} <b>Auto Like ativo</b>"]
    if nick:
        linhas.append(f"{e('conta')} Nick: <b>{html.escape(nick)}</b>")
    linhas.append(f"{e('conta')} ID: <code>{html.escape(str(uid))}</code>")
    linhas.append(f"{e('presente')} Plano: <b>{por_dia} likes/dia</b>")
    linhas += _linhas_contador(before, after, sent, hoje=True)
    if total and total > 1:
        linhas.append(
            f"{e('historico')} Dias restantes: <b>{restantes}</b>"
        )
    linhas += [
        "",
        "<blockquote expandable>"
        f"{proximo}{extra}"
        "</blockquote>",
        titulo_letras("AURORA"),
    ]
    return "\n".join(linhas)


# Compatibilidade com o nome antigo.
autolike220_text = autolike_layout_text


async def announce_autolike_layout(
    bot: Bot, db: Database, *, user_id: int, **fields
) -> None:
    target = await _target(db)
    if not target:
        return
    chat_id, thread_id = target
    text = autolike_layout_text(**fields)
    kwargs = {"reply_markup": await _acquire_markup(bot)}
    if thread_id is not None:
        kwargs["message_thread_id"] = thread_id
    await send_fancy(bot, db, chat_id, text, **kwargs)


announce_autolike220 = announce_autolike_layout


# ------------------------------------------- comprovante de cadastro (ativação)
def activation_text(
    *,
    plan: str,
    uid: str,
    region: str,
    days: int,
    per_send: str,
    next_send_ts: int | None = None,
    footer: str | None = None,
    nickname: str | None = None,
    level: int | None = None,
    likes_before: int | None = None,
) -> str:
    """Cadastro Auto Like no Modelo 3: nick/nível/likes só quando a
    verificação de ID retornou — campo ausente é omitido, nunca inventado."""
    from app.database.db import next_autolike_send_epoch
    from app.premium import emoji_premium as e
    from app.premium import titulo_letras

    region = (region or "BR").upper()
    nxt = datetime.fromtimestamp(
        int(next_send_ts or next_autolike_send_epoch()), BRAZIL_TZ
    )
    nick = _nick_real(nickname)
    nick_txt = f" · <b>{html.escape(nick)}</b>" if nick else ""
    detalhes = [f"{e('conta')} ID: <code>{html.escape(str(uid))}</code>"]
    if level is not None:
        detalhes.append(f"{e('verificar')} Nível: <b>{int(level)}</b>")
    detalhes.append(
        f"{e('globo')} Região: <b>{html.escape(region)}</b>"
    )
    if likes_before is not None:
        detalhes.append(
            f"{e('likes')} Likes agora: <b>{_fmt(int(likes_before))}</b>"
        )
    detalhes.append(
        f"{e('historico')} Primeiro envio: "
        f"<b>{nxt.strftime('%d/%m/%Y')} • {nxt.strftime('%H:%M')}</b>"
    )
    linhas = [
        f"{e('autolike')} <b>Auto Like ativo</b>{nick_txt}",
        f"{e('presente')} <b>{html.escape(str(per_send))}/dia</b> "
        f"· {e('historico')} <b>{int(days)} dias</b> restantes",
        "",
        "<blockquote expandable>" + "\n".join(detalhes) + "</blockquote>",
        titulo_letras("AURORA"),
    ]
    if footer:
        linhas += ["", footer]
    return "\n".join(linhas)


# ------------------------------------------------------------ relatório diário
def _day_bounds(day: datetime) -> tuple[int, int]:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


# Modalidades do relatório (Yosh 19/12): todas as atuais, uma por bloco.
_REPORT_MODALIDADES = [
    ("autosystem", "AUTO LIKE 220"),
    ("ffhub", "AUTO LIKE 500"),
    ("kasane720", "AUTO LIKE 720"),
    ("reserva2220", "AUTO LIKE 2.220"),
]
# Disparo único pedido pelo Yosh em 20/12: envios de hoje no grupo.
REPORT_TODAY_GROUP_DATE = "2026-12-20"
REPORT_TODAY_GROUP_SETTING = "AUTOLIKE_REPORT_TODAY_GROUP_SENT"


async def build_daily_report(db: Database, day: datetime) -> str:
    start, end = _day_bounds(day)
    summary = await db.autolike_daily_summary(start, end)
    vazio = {"sends": 0, "uids": 0, "likes": 0}
    blocos = [
        (rotulo, summary.get(chave, vazio))
        for chave, rotulo in _REPORT_MODALIDADES
    ]
    total_likes = sum(s["likes"] for _r, s in blocos)
    total_sends = sum(s["sends"] for _r, s in blocos)
    agora = datetime.now(BRAZIL_TZ)
    parcial = (
        day.date() == agora.date()
        and (agora.hour, agora.minute) < (REPORT_HOUR, REPORT_MINUTE)
    )
    titulo = (
        "ENVIOS DE HOJE ATE AGORA" if parcial else "RELATORIO FINAL DO DIA"
    )
    linhas = [
        LINE,
        f"<b>{bold(titulo)}</b> ",
        f"<b>{bold('AUTO LIKE')}</b> • {day.strftime('%d/%m/%Y')}",
    ]
    for rotulo, s in blocos:
        linhas += [
            "",
            f"<b>{bold(rotulo)}</b>",
            f" {bold('ENVIOS')} {_fmt(s['sends'])} ({_fmt(s['uids'])} IDs)",
            f" {bold('LIKES')} <b>+{_fmt(s['likes'])}</b>",
        ]
    linhas += [
        "",
        f"{bold('TOTAL ENVIOS')} {_fmt(total_sends)}",
        f"{bold('TOTAL LIKES')} <b>+{_fmt(total_likes)}</b>",
        LINE,
    ]
    return "\n".join(linhas)


async def send_daily_report(
    bot: Bot, db: Database, config: Config, day: datetime,
    *, group_only: bool = False,
) -> bool:
    """Manda o relatório; devolve True se foi pro grupo."""
    text = await build_daily_report(db, day)
    for admin_id in ([] if group_only else config.admin_ids):
        try:
            await send_fancy(bot, db, int(admin_id), text)
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao enviar relatório diário ao dono %s", admin_id)
    target = await _target(db)
    if target:
        chat_id, thread_id = target
        kwargs = {"reply_markup": await _acquire_markup(bot)}
        if thread_id is not None:
            kwargs["message_thread_id"] = thread_id
        try:
            await send_fancy(bot, db, chat_id, text, **kwargs)
            return True
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao enviar relatório diário no grupo %s", chat_id)
    return False


async def watch_daily_report(bot: Bot, db: Database, config: Config) -> None:
    """Envia o relatório final do dia às 23:55 (horário de Brasília)."""
    while True:
        try:
            now = datetime.now(BRAZIL_TZ)
            today = now.strftime("%Y-%m-%d")
            # Pedido único do Yosh (20/12): envios de hoje no grupo, uma
            # vez só — a marca no banco impede duplicar em restart.
            # Depois das 23:55 o relatório final já cobre o grupo, então
            # o disparo único não repete a mesma mensagem.
            if (
                today == REPORT_TODAY_GROUP_DATE
                and (now.hour, now.minute) < (REPORT_HOUR, REPORT_MINUTE)
                and (
                    await db.get_owner_setting(REPORT_TODAY_GROUP_SETTING) or ""
                ) != today
            ):
                if await send_daily_report(
                    bot, db, config, now, group_only=True
                ):
                    await db.set_owner_setting(
                        REPORT_TODAY_GROUP_SETTING, today
                    )
                    logger.info(
                        "Relatório dos envios de hoje disparado no grupo "
                        "(pedido único 20/12, trava anti-duplicado)."
                    )
            if (now.hour, now.minute) >= (REPORT_HOUR, REPORT_MINUTE):
                if (await db.get_owner_setting(REPORT_SETTING) or "") != today:
                    await db.set_owner_setting(REPORT_SETTING, today)
                    await send_daily_report(bot, db, config, now)
        except Exception:  # noqa: BLE001
            logger.exception("Erro no relatório diário do Auto Like")
        await asyncio.sleep(30)


@router.message(Command("relatorio"))
async def cmd_relatorio(message: Message, bot: Bot, config: Config, db: Database) -> None:
    """/relatorio (hoje) ou /relatorio ontem — só para os donos."""
    if await resolve_owner_id(message, bot, config) is None:
        await message.reply("<b>Comando exclusivo dos donos.</b>")
        return
    day = datetime.now(BRAZIL_TZ)
    texto = (message.text or "").lower()
    if "ontem" in texto:
        day -= timedelta(days=1)
    if "grupo" in texto:
        foi = await send_daily_report(bot, db, config, day, group_only=True)
        if foi and day.strftime("%Y-%m-%d") == REPORT_TODAY_GROUP_DATE:
            await db.set_owner_setting(
                REPORT_TODAY_GROUP_SETTING, REPORT_TODAY_GROUP_DATE
            )
        await message.reply(
            "Relatório enviado no grupo." if foi
            else "Grupo de anúncios não configurado ou envio falhou."
        )
        return
    await send_fancy(bot, db, message.chat.id, await build_daily_report(db, day))


# ------------------------------------------------ comprovante de compra (vendas)
_METHOD_STYLE = {
    "pix": ("", "PIX", ""),
    "binance": ("", "BINANCE USDT", ""),
    "balance": ("", "SALDO", ""),
    "manual": ("", "MANUAL", ""),
}


def purchase_layout_text(
    *,
    method: str,
    client_label: str,
    product: str,
    quantity: str = "",
    amount_brl: str,
    usdt: str = "",
    binance_user: str = "",
    order_id: int | None = None,
    client_id: int | None = None,
    uid: str = "",
) -> str:
    """Layout do aviso de compra. Campos de dono (conta Binance, pedido) só se passados."""
    now = datetime.now(BRAZIL_TZ)
    icon, name, badge = _METHOD_STYLE.get(
        (method or "pix").lower(), ("", (method or "PIX").upper(), "")
    )
    client = client_label + (f" (<code>{int(client_id)}</code>)" if client_id else "")
    lines = [
        LINE,
        f"<b>{bold('NEW PURCHASE')}</b> ",
        f"{icon} <b>{bold('PAID WITH ' + name)}</b> {badge}",
        f"{bold('CLIENTE')} {client}",
        f"{bold('PRODUTO')} <b>{html.escape(product)}</b>",
    ]
    if quantity:
        lines.append(f"{bold('PLANO')} {html.escape(quantity)}")
    if uid:
        lines.append(f"{bold('ID')} <code>{html.escape(uid)}</code>")
    lines.append(f"{bold('VALOR')} <b>R$ {html.escape(amount_brl)}</b>")
    lines.append(f"{icon} {bold('PAGAMENTO')} <b>{name}</b> {badge}")
    if usdt:
        lines.append(f"{bold('RECEBIDO')} <b>{html.escape(usdt)} USDT</b>")
    if binance_user:
        lines.append(f"{bold('CONTA BINANCE')} <code>{html.escape(binance_user)}</code>")
    if order_id is not None:
        lines.append(f"{bold('PEDIDO')} <code>#{int(order_id)}</code>")
    lines.append(f"{bold('STATUS')} <b>{bold('PAYMENT CONFIRMED')}</b>")
    lines.append(
        f"{bold('TIME (BR)')} {now.strftime('%d/%m/%Y')} • {now.strftime('%H:%M')}"
    )
    lines.append(LINE)
    return "\n".join(lines)
