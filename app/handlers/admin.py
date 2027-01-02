"""Painel administrativo: produtos (preço/estoque), estatísticas, estoque API, broadcast.

Todas as ações são restritas aos IDs em ADMIN_IDS.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
import string
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ForceReply, Message

from app.catalog import resolve_product, resolve_products
from app.config import DIAMOND_PACKS, Config
from app.database import Database
from app.owner_auth import resolve_owner_id
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.keyboards.inline import back_home


def admin_panel() -> InlineKeyboardMarkup:
    """Botão de volta ao painel guiado do dono."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="‹ Painel do dono", callback_data="own:home")]
        ]
    )
from app.services.autolike import AutoLikeApi
from app.services.autosystem_likes import AutoSystemLikesApi
from app.services.ffhub_shop import FFHubShopApi
from app.services.hublike import HublikeApi
from app.produtos_loja import (
    CAT_OFF_PREFIX,
    OFF_PREFIX,
    PRICE_PREFIX,
    price_cents_for,
    set_dima_price,
)
from app.services.kasane_products import TIPOS, KasaneProductsApi, KasaneUnavailable
from app.services.likes import LikesApi
from app.services.passe import PasseApi
from app.services.payments import MercadoPagoGateway
from app.services.support_ai import SquareCloudAI
from app.states import AdminBroadcast, AdminPrice, AdminStock, OwnerSetting
from app.ui import edit_screen
from app.utils import format_price

logger = logging.getLogger(__name__)

router = Router(name="admin")
OWNER_IDS = {8204579375, 8669377135}

OWNER_SETTING_LABELS = {
    "FFHUB_API_KEY": "FFHub API Key",
    "LIKES_API_KEY": "Likes API Key",
    "AUTOSYSTEM_API_KEY": "AutoSystem API Key",
    "PASSE_API_KEY": "Passe API Key",
    "MERCADOPAGO_ACCESS_TOKEN": "Mercado Pago Access Token",
    "SQUARECLOUD_AI_KEY": "Square Cloud AI Key (suporte)",
}


def _is_admin(user_id: int, config: Config) -> bool:
    return user_id in config.admin_ids


async def _deny(query: CallbackQuery) -> None:
    await query.answer("Sem permissão.", show_alert=True)


PRODUCT_ALIASES = {
    "220": "autolike220",
    "auto220": "autolike220",
    "autolike220": "autolike220",
    "500": "autolike500",
    "auto500": "autolike500",
    "autolike500": "autolike500",
    "720": "autolike720",
    "auto720": "autolike720",
    "autolike720": "autolike720",
    "2220": "autolike2220",
    "auto2220": "autolike2220",
    "autolike2220": "autolike2220",
    "revenda": "reseller_access",
    "reseller": "reseller_access",
    "aluguel": "bot_rental",
    "bot": "bot_rental",
    "passe": "passe",
    "vip": "vip_access",
    "likes2k": "likes2k",
    "2k": "likes2k",
    "2000": "likes2k",
    # Legado
    "7": "like2_7d",
    "7d": "like2_7d",
    "15": "like2_15d",
    "15d": "like2_15d",
    "30": "like2_30d",
    "30d": "like2_30d",
    "unico": "like2_single",
    "único": "like2_single",
    "single": "like2_single",
    "like2": "like2_single",
    "likes": "like2_single",
    "snickers": "snickers",
}


def _parse_price(raw: str) -> Decimal | None:
    normalized = (
        (raw or "")
        .strip()
        .upper()
        .replace("R$", "")
        .replace(" ", "")
        .replace(",", ".")
    )
    try:
        value = Decimal(normalized)
        if value <= 0:
            return None
        return value.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _parse_stock(raw: str) -> int | None:
    try:
        value = int((raw or "").strip().replace(" ", ""))
    except ValueError:
        return None
    if value < -1:
        return None
    return value


def _resolve_product_code(raw: str) -> str:
    key = (raw or "").strip().lower()
    # Diamantes: dima620, dima_620, diamantes620, 620d
    match = re.fullmatch(r"(?:dima|diamantes?|dm)_?(\d+)|(\d+)d(?:ima)?", key)
    if match:
        return f"dima_{match.group(1) or match.group(2)}"
    return PRODUCT_ALIASES.get(key, key)


async def _save_price(
    message: Message,
    db: Database,
    config: Config,
    code: str,
    value: Decimal,
) -> None:
    await db.set_price(code, f"{value:.2f}")
    rp = await resolve_product(config, db, code)
    logger.info(
        "ADMIN preço salvo | user=%s produto=%s valor=%s",
        message.from_user.id if message.from_user else None,
        code,
        value,
    )
    if not rp:
        await message.answer("Preço salvo, mas o produto não foi localizado.")
        return
    service_line = (
        f"\nServiço: <b>{rp.service_issue or 'integração não configurada'}</b>"
        if not rp.service_ready
        else ""
    )
    await message.answer(
        "<b>PREÇO SALVO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{rp.title}</b>\n"
        f"Novo preço: <b>R$ {format_price(rp.price)}</b>\n"
        f"Estoque real: <b>{rp.stock_label}</b>"
        f"{service_line}\n\n"
        "A alteração já está salva no banco desta aplicação."
    )


async def _save_stock(
    message: Message,
    db: Database,
    config: Config,
    code: str,
    value: int,
) -> None:
    await db.set_stock(code, value)
    rp = await resolve_product(config, db, code)
    logger.info(
        "ADMIN estoque salvo | user=%s produto=%s estoque=%s",
        message.from_user.id if message.from_user else None,
        code,
        value,
    )
    if not rp:
        await message.answer("Estoque salvo, mas o produto não foi localizado.")
        return
    service_line = (
        f"\nServiço: <b>{rp.service_issue or 'integração não configurada'}</b>"
        if not rp.service_ready
        else ""
    )
    await message.answer(
        "<b>ESTOQUE SALVO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{rp.title}</b>\n"
        f"Novo estoque: <b>{rp.stock_label}</b>\n"
        f"Preço atual: <b>R$ {format_price(rp.price)}</b>"
        f"{service_line}\n\n"
        "A alteração já está salva no banco desta aplicação."
    )


# ---------- Entrada ----------
@router.message(Command("admin"))
async def cmd_admin(message: Message, config: Config, bot: Bot) -> None:
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        return
    if message.chat.type != "private":
        await message.reply("Abra o painel no privado do bot, por segurança.")
        return
    from app.handlers.owner_panel import open_panel

    await open_panel(message)


# ---------- Atalhos diretos de dono (sem FSM) ----------
@router.message(Command("preco"))
async def cmd_set_price_direct(
    message: Message,
    config: Config,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    raw_parts = (message.text or "").split()
    if len(raw_parts) >= 2 and raw_parts[1].lower() in {"produto", "categoria"}:
        await _set_loja_price(message, db, kasane_produtos, raw_parts)
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.reply(
            "Use: <code>/preco 220 0,60</code>\n"
            "Produtos: <code>220</code>, <code>500</code>, <code>720</code>, "
            "<code>2220</code>, <code>passe</code>, "
            "<code>revenda</code>, <code>aluguel</code>, <code>vip</code>, "
            "<code>likes</code>, <code>snickers</code> ou <code>dima620</code> (diamantes)."
        )
        return
    code = _resolve_product_code(parts[1])
    if code == "likes2k":
        await message.reply(
            "<b>2000 Likes avulso foi removido da venda.</b>\n"
            "Preço não alterado. Planos atuais: <code>/preco 720 14,00</code> "
            "e <code>/preco 2220 14,00</code>."
        )
        return
    value = _parse_price(parts[2])
    if value is None:
        await message.reply("Preço inválido.")
        return
    if code.startswith("dima_"):
        # Diamantes: um preço só, valendo na Loja de produtos e no menu
        # antigo. Aceita também pacotes que só existem na loja (1001, 1276).
        qty = int(code.split("_", 1)[1])
        await set_dima_price(db, qty, value)
        logger.info(
            "ADMIN preço salvo | user=%s produto=%s valor=%s loja=dima:%s",
            message.from_user.id if message.from_user else None,
            code,
            value,
            qty,
        )
        await message.reply(
            "<b>PREÇO SALVO</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Produto: <b>{qty} Diamantes</b>\n"
            f"Novo preço: <b>R$ {format_price(value)}</b>\n"
            "Já vale na Loja de produtos e no menu de diamantes."
        )
        return
    if code not in config.products:
        await message.reply("Produto inválido.")
        return
    await _save_price(message, db, config, code, value)


async def _set_loja_price(
    message: Message,
    db: Database,
    kasane_produtos: KasaneProductsApi,
    parts: list[str],
) -> None:
    """Preço/desativação dos produtos da loja (kasane), sem código."""
    kind = parts[1].lower()
    if kind == "categoria":
        if len(parts) < 4 or parts[2].lower() not in TIPOS or parts[3].lower() not in {"off", "on"}:
            await message.reply(
                "Use: <code>/preco categoria dima|passe|ninja|item|pacote off|on</code>"
            )
            return
        tipo, action = parts[2].lower(), parts[3].lower()
        await db.set_owner_setting(f"{CAT_OFF_PREFIX}{tipo}", "1" if action == "off" else "")
        await message.reply(
            f"{'' if action == 'off' else ''} Categoria <b>{tipo}</b> "
            f"{'desativada' if action == 'off' else 'reativada'} na loja."
        )
        return
    if len(parts) < 4:
        await message.reply(
            "Use: <code>/preco produto CHAVE 9,90</code> · "
            "<code>/preco produto CHAVE reset|off|on</code>\n"
            "Veja as chaves em <code>/catalogoloja</code>."
        )
        return
    chave, action = parts[2], parts[3].lower()
    # Aceita dima_200 / dima200 como dima:200 (chave do catálogo da loja).
    dima_match = re.fullmatch(r"dima[:_]?(\d+)", chave.lower())
    if dima_match:
        chave = f"dima:{dima_match.group(1)}"
    if action == "reset":
        if dima_match:
            await set_dima_price(db, int(dima_match.group(1)), None)
        else:
            await db.set_owner_setting(f"{PRICE_PREFIX}{chave}", "")
        await message.reply(f"Produto <code>{html.escape(chave)}</code> voltou ao preço padrão.")
        return
    if action in {"off", "on"}:
        await db.set_owner_setting(f"{OFF_PREFIX}{chave}", "1" if action == "off" else "")
        await message.reply(
            f"{'' if action == 'off' else ''} Produto <code>{html.escape(chave)}</code> "
            f"{'desativado' if action == 'off' else 'reativado'}."
        )
        return
    value = _parse_price(parts[3])
    if value is None:
        await message.reply("Preço inválido.")
        return
    if dima_match:
        await set_dima_price(db, int(dima_match.group(1)), value)
    else:
        await db.set_owner_setting(f"{PRICE_PREFIX}{chave}", f"{value:.2f}")
    warn = ""
    try:
        products = await kasane_produtos.catalog(f"tg-{message.from_user.id}")
        product = next((p for p in products if p.chave == chave), None)
        if product is None:
            warn = "\nChave não encontrada no catálogo atual (confira em /catalogoloja)."
        elif product.custo_centavos and int(value * 100) < product.custo_centavos:
            warn = f"\nAbaixo do custo (R$ {format_price(product.custo_centavos / 100)})."
    except KasaneUnavailable:
        warn = "\nCatálogo indisponível agora; preço salvo mesmo assim."
    await message.reply(
        f"Preço do produto <code>{html.escape(chave)}</code>: "
        f"<b>R$ {format_price(value)}</b>{warn}"
    )


@router.message(Command("catalogoloja"))
async def cmd_catalogo_loja(
    message: Message,
    config: Config,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    try:
        products = await kasane_produtos.catalog(
            f"tg-{message.from_user.id}", force=True
        )
    except KasaneUnavailable as exc:
        await message.reply(
            f"Catálogo da loja indisponível (status {exc.status} {exc.code})."
        )
        return
    lines = ["<b>CATÁLOGO DA LOJA</b>", "chave · produto · custo venda", ""]
    for product in products:
        cents = await price_cents_for(db, product, 0)
        custo = (
            f"R$ {format_price(product.custo_centavos / 100)}"
            if product.custo_centavos
            else "sem custo"
        )
        venda = f"<b>R$ {format_price(cents / 100)}</b>" if cents else "fora de venda"
        flag = "divergente · " if product.divergente else ""
        lines.append(
            f"{flag}<code>{html.escape(product.chave)}</code> · "
            f"[{product.tipo}] {html.escape(product.nome)} · {custo} {venda}"
        )
    lines += [
        "",
        "Ajustar: <code>/preco produto CHAVE 9,90|reset|off|on</code>",
        "Categoria: <code>/preco categoria item off|on</code>",
    ]
    text = "\n".join(lines)
    for i in range(0, len(text), 3800):
        await message.answer(text[i:i + 3800])


@router.message(Command("estoque"))
async def cmd_set_stock_direct(
    message: Message,
    config: Config,
    db: Database,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    raw_parts = (message.text or "").split()
    if len(raw_parts) >= 4 and raw_parts[1].lower() == "produto":
        chave = raw_parts[2]
        value = _parse_stock(raw_parts[3])
        if value is None:
            await message.reply("Use <code>/estoque produto CHAVE 0</code> (desativa) ou <code>-1</code> (reativa).")
            return
        await db.set_owner_setting(f"{OFF_PREFIX}{chave}", "1" if value == 0 else "")
        await message.reply(
            f"{'' if value == 0 else ''} Produto da loja <code>{html.escape(chave)}</code> "
            f"{'desativado' if value == 0 else 'reativado'}."
        )
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.reply(
            "Use: <code>/estoque 220 -1</code>\n"
            "Use <code>-1</code> para ilimitado.\n"
            "Loja: <code>/estoque produto CHAVE 0|-1</code>"
        )
        return
    code = _resolve_product_code(parts[1])
    if code == "likes2k":
        await message.reply("<b>2000 Likes avulso foi removido da venda.</b>")
        return
    if code not in config.products:
        await message.reply("Produto inválido.")
        return
    value = _parse_stock(parts[2])
    if value is None:
        await message.reply("Estoque inválido.")
        return
    await _save_stock(message, db, config, code, value)


@router.message(Command("produtos"))
async def cmd_products_status(
    message: Message,
    config: Config,
    db: Database,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    products = await resolve_products(config, db)
    saved = await db.all_owner_settings()
    ffhub_ok = bool((saved.get("FFHUB_API_KEY") or config.ffhub_api_key or "").strip())
    mp_ok = bool(
        (saved.get("MERCADOPAGO_ACCESS_TOKEN") or config.mp_access_token or "").strip()
    )
    lines = [
        "<b>DIAGNÓSTICO DOS PRODUTOS</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"Instância: <code>{config.webhook_public_url or 'sem URL pública'}</code>",
        f"FFHub: <b>{'Configurada' if ffhub_ok else 'Não configurada'}</b>",
        f"Mercado Pago: <b>{'Configurado' if mp_ok else 'Não configurado'}</b>",
        "",
    ]
    discount = await db.get_owner_setting("RESELLER_DISCOUNT_PERCENT") or "20"
    lines.append(f"Desconto revenda: <b>{discount}% só nos likes 220/500/720/2220</b>")
    gift_markup = await db.get_owner_setting("GIFT_MARKUP_PERCENT") or "30"
    lines.append(
        f"Presentes: margem <b>{gift_markup}%</b> sobre o custo "
        "(detalhes em <code>/catalogo</code>)"
    )
    lines.append("")
    for code in (
        "autolike220",
        "autolike500",
        "autolike720",
        "autolike2220",
        "passe",
        "reseller_access",
        "bot_rental",
        "vip_access",
        "like2_single",
        "snickers",
        *(f"dima_{q}" for q in DIAMOND_PACKS),
    ):
        rp = products.get(code)
        if not rp:
            continue
        lines.extend(
            [
                f"<b>{rp.title}</b>",
                f"• Código: <code>{code}</code>",
                f"• Preço: <b>R$ {format_price(rp.price)}</b>",
                f"• Estoque real: <b>{rp.stock_label}</b>",
                f"• Serviço: <b>{'OK' if rp.service_ready else rp.service_issue}</b>",
                f"• Venda: <b>{'LIBERADA' if rp.available else 'BLOQUEADA'}</b>",
                "",
            ]
        )
    text = "\n".join(lines)
    while text:
        cut = text.rfind("\n\n", 0, 3800) if len(text) > 3800 else len(text)
        if cut <= 0:
            cut = min(len(text), 3800)
        await message.reply(text[:cut])
        text = text[cut:].lstrip("\n")


@router.message(Command("descontorevenda"))
async def cmd_reseller_discount(
    message: Message,
    config: Config,
    db: Database,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "Use: <code>/descontorevenda 20</code>\n"
            "Aceito de 0 a 80%. Vale só nos likes 220/500/720/2220."
        )
        return
    try:
        value = Decimal(parts[1].replace(",", "."))
    except (InvalidOperation, ValueError):
        await message.reply("Percentual inválido.")
        return
    if value < 0 or value > 80:
        await message.reply("Use um desconto entre 0 e 80%.")
        return

    value = value.quantize(Decimal("0.01"))
    await db.set_owner_setting("RESELLER_DISCOUNT_PERCENT", str(value))
    await message.reply(
        "<b>DESCONTO DE REVENDA ATUALIZADO</b>\n"
        f"Novo desconto automático: <b>{value}% só nos likes 220/500/720/2220</b>"
    )


@router.message(Command("setkey"))
async def cmd_setkey(
    message: Message,
    config: Config,
    db: Database,
    likes_api: LikesApi,
    autosystem_likes_api: AutoSystemLikesApi,
    ffhub_shop: FFHubShopApi,
    passe: PasseApi,
    gateway: MercadoPagoGateway,
    support_ai: SquareCloudAI,
    hublike_api: HublikeApi,
    kasane_produtos=None,
    reserva_kasane=None,
    kasane_etapas=None,
    scarpe720=None,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return
    if message.chat.type != "private":
        await message.reply(
            "Por segurança, envie <code>/setkey</code> somente no privado do bot."
        )
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.reply(
            "Use no privado:\n"
            "<code>/setkey ffhub SUA_CHAVE</code>\n"
            "<code>/setkey autosystem SUA_CHAVE</code>\n"
            "<code>/setkey bottg CHAVE_SERVICO_KASANE</code>\n"
            "<code>/setkey mp ACCESS_TOKEN</code>\n"
            "<code>/setkey passe SUA_CHAVE</code>\n"
            "<code>/setkey ia SUA_CHAVE</code>\n"
            "<code>/setkey hublike URL</code>\n"
            "<code>/setkey hublike_key CHAVE</code>\n"
            "<code>/setkey ls_usuario USUARIO_LIKE_SYSTEM</code>\n"
            "<code>/setkey ls_senha SENHA_LIKE_SYSTEM</code>"
        )
        return

    alias = parts[1].strip().lower()
    value = parts[2].strip()
    mapping = {
        "ffhub": "FFHUB_API_KEY",
        "autosystem": "AUTOSYSTEM_API_KEY",
        "mp": "MERCADOPAGO_ACCESS_TOKEN",
        "mercadopago": "MERCADOPAGO_ACCESS_TOKEN",
        "passe": "PASSE_API_KEY",
        "likes": "LIKES_API_KEY",
        "bottg": "BOTTG_SERVICE_KEY",
        "kasane_url": "KASANE_URL",
        "ia": "SQUARECLOUD_AI_KEY",
        "ai": "SQUARECLOUD_AI_KEY",
        "hublike": "HUBLIKE_URL",
        "hublike_key": "HUBLIKE_KEY",
        "ls_usuario": "LS_USUARIO",
        "ls_senha": "LS_SENHA",
    }
    key = mapping.get(alias)
    if not key or not value:
        await message.reply("Tipo de chave inválido.")
        return
    if key in {"LS_USUARIO", "LS_SENHA"} and value == "-":
        value = ""  # limpa: Scarpe volta pra kasane
    if key == "MERCADOPAGO_ACCESS_TOKEN":
        # Token MP nunca em texto puro no SQLite: só env na Square.
        try:
            await message.delete()
        except Exception:
            pass
        await message.reply(
            "<b>Token do Mercado Pago não é salvo no banco.</b>\n\n"
            "Defina <code>MERCADOPAGO_ACCESS_TOKEN</code> nas variáveis de "
            "ambiente do app na Square Cloud e reinicie. Depois apague o "
            "valor antigo do painel e rotacione o token."
        )
        return

    await db.set_owner_setting(key, value)
    if key == "FFHUB_API_KEY":
        ffhub_shop._key = value
    elif key == "AUTOSYSTEM_API_KEY":
        autosystem_likes_api._key = value
    elif key == "MERCADOPAGO_ACCESS_TOKEN":
        gateway._token = value
    elif key == "PASSE_API_KEY":
        passe._key = value
    elif key == "LIKES_API_KEY":
        likes_api._key = value
    elif key in {"BOTTG_SERVICE_KEY", "KASANE_URL"}:
        # Aplica na hora em todos os clientes kasane (loja + etapas
        # 720/2220): disponibilidade passa a valer sem reiniciar.
        for api in (kasane_produtos, reserva_kasane, kasane_etapas):
            if api is None:
                continue
            if key == "BOTTG_SERVICE_KEY":
                if hasattr(api, "set_key"):
                    api.set_key(value)
                else:
                    api._key = value
            else:
                if hasattr(api, "set_base"):
                    api.set_base(value)
                else:
                    api._base = value.rstrip("/")
            if hasattr(api, "_cache"):
                api._cache = []
                api._cache_at = 0.0
    elif key == "SQUARECLOUD_AI_KEY":
        support_ai._key = value
    elif key == "HUBLIKE_URL":
        hublike_api.base_url = value
    elif key == "HUBLIKE_KEY":
        hublike_api.api_key = value
    elif key in {"LS_USUARIO", "LS_SENHA"} and scarpe720 is not None:
        if key == "LS_USUARIO":
            scarpe720.set_usuario(value)
        else:
            scarpe720.set_senha(value)

    try:
        await message.delete()
    except Exception:
        pass
    await message.bot.send_message(
        message.chat.id,
        "<b>Chave atualizada e aplicada.</b>\n"
        "O valor enviado foi removido da conversa quando possível."
    )

    if key == "SQUARECLOUD_AI_KEY":
        # Testa a chave na hora para o dono saber se a IA vai funcionar.
        masked = f"{value[:6]}…{value[-4:]}" if len(value) > 12 else "curta demais"
        result = await support_ai.chat(
            [{"role": "user", "content": "Responda apenas: ok"}], max_tokens=10
        )
        if result.ok:
            text = f"IA testada e funcionando (chave {masked})."
        else:
            text = (
                f"A Square Cloud recusou a chave {masked}: <code>{result.error}</code>\n"
                "Use uma API key com o escopo <code>ai:chat</code> e sem nenhuma "
                "aplicação marcada em Recursos."
            )
        await message.bot.send_message(message.chat.id, text)


@router.message(Command("giftcard"))
async def cmd_giftcard(
    message: Message,
    config: Config,
    db: Database,
) -> None:
    if not message.from_user or not _is_admin(message.from_user.id, config):
        return

    parts = (message.text or "").split()
    if len(parts) >= 2 and parts[1].lower() in {"revoke", "revogar", "cancelar"}:
        if len(parts) < 3:
            await message.reply("Use: <code>/giftcard revoke CODIGO</code>")
            return
        ok = await db.revoke_gift_card(parts[2])
        await message.reply(
            "Gift Card revogado."
            if ok
            else "Gift Card não encontrado."
        )
        return

    if len(parts) >= 2 and parts[1].lower() in {"status", "ver"}:
        if len(parts) < 3:
            await message.reply("Use: <code>/giftcard status CODIGO</code>")
            return
        card = await db.get_gift_card(parts[2])
        if not card:
            await message.reply("Gift Card não encontrado.")
            return
        await message.reply(
            "<b>GIFT CARD</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Código: <code>{card['code']}</code>\n"
            f"Valor: <b>R$ {format_price(int(card['amount_cents']) / 100)}</b>\n"
            f"Usos: <b>{card['uses_count']}/{card['max_uses']}</b>\n"
            f"Status: <b>{'Ativo' if int(card['is_active']) else 'Revogado'}</b>"
        )
        return

    if len(parts) < 2:
        await message.reply(
            "Use:\n"
            "<code>/giftcard 20</code> — R$ 20, 1 uso\n"
            "<code>/giftcard 20 5</code> — R$ 20, 5 usos"
        )
        return

    value = _parse_price(parts[1])
    if value is None:
        await message.reply("Valor inválido.")
        return

    max_uses = 1
    if len(parts) >= 3:
        try:
            max_uses = int(parts[2])
        except ValueError:
            await message.reply("Quantidade de usos inválida.")
            return
        if not 1 <= max_uses <= 1000:
            await message.reply("Use entre 1 e 1000 usos.")
            return

    alphabet = string.ascii_uppercase + string.digits
    for _ in range(20):
        code = (
            "AURORA-"
            + "".join(secrets.choice(alphabet) for _ in range(4))
            + "-"
            + "".join(secrets.choice(alphabet) for _ in range(4))
        )
        if not await db.get_gift_card(code):
            break
    else:
        await message.reply("Não consegui gerar um código único agora.")
        return

    amount_cents = int((value * 100).to_integral_value())
    await db.create_gift_card(
        code,
        amount_cents,
        message.from_user.id,
        max_uses=max_uses,
    )
    await message.reply(
        "<b>GIFT CARD GERADO</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"<code>{code}</code>\n"
        f"Valor: <b>R$ {format_price(value)}</b>\n"
        f"Usos: <b>{max_uses}</b>\n\n"
        "O cliente pode usar:\n"
        f"<code>/resgatar {code}</code>"
    )


@router.message(Command("anuncios"))
async def cmd_announcements_group(
    message: Message,
    config: Config,
    db: Database,
    bot: Bot,
) -> None:
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        return

    parts = (message.text or "").split(maxsplit=1)
    action = parts[1].strip().lower() if len(parts) > 1 else ""

    if action in {"off", "desligar", "disable"}:
        await db.set_owner_setting("ANNOUNCEMENT_CHAT_ID", "")
        await db.set_owner_setting("ANNOUNCEMENT_THREAD_ID", "")
        await message.reply("Avisos públicos desativados.")
        return

    if action in {"status", "ver"}:
        chat_id = await db.get_owner_setting("ANNOUNCEMENT_CHAT_ID")
        thread_id = await db.get_owner_setting("ANNOUNCEMENT_THREAD_ID")
        await message.reply(
            "<b>GRUPO DE ANÚNCIOS</b>\n"
            f"Chat: <code>{chat_id or 'não configurado'}</code>\n"
            f"Tópico: <code>{thread_id or '—'}</code>"
        )
        return

    if message.chat.type not in {"group", "supergroup"}:
        await message.reply(
            "Envie <code>/anuncios</code> dentro do grupo onde quer receber "
            "os avisos de compras e envios."
        )
        return

    thread_id = message.message_thread_id
    await db.set_owner_setting("ANNOUNCEMENT_CHAT_ID", str(message.chat.id))
    await db.set_owner_setting(
        "ANNOUNCEMENT_THREAD_ID",
        str(thread_id) if thread_id is not None else "",
    )
    await message.reply(
        "<b>GRUPO DE ANÚNCIOS CONFIGURADO</b>\n\n"
        "Compras confirmadas e envios de Auto Like serão publicados aqui "
        "com o botão <b>Adquirir</b>."
    )


@router.message(Command("setmenu"))
async def cmd_set_menu_media(
    message: Message,
    config: Config,
    db: Database,
    bot: Bot,
) -> None:
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id is None:
        return

    parts = (message.text or "").split(maxsplit=1)
    action = parts[1].strip().lower() if len(parts) > 1 else ""
    if action in {"reset", "padrao", "padrão"}:
        await db.set_owner_setting("MENU_MEDIA", "")
        await message.reply("Mídia do menu voltou ao padrão.")
        return

    replied = message.reply_to_message
    if not replied:
        await message.reply(
            "Responda uma <b>foto, GIF ou vídeo</b> com <code>/setmenu</code>.\n"
            "Para restaurar: <code>/setmenu reset</code>"
        )
        return

    media = ""
    label = ""
    if replied.animation:
        media = f"tg:animation:{replied.animation.file_id}"
        label = "GIF"
    elif replied.video:
        media = f"tg:video:{replied.video.file_id}"
        label = "vídeo"
    elif replied.photo:
        media = f"tg:photo:{replied.photo[-1].file_id}"
        label = "foto"

    if not media:
        await message.reply("Responda uma foto, GIF ou vídeo válido.")
        return

    await db.set_owner_setting("MENU_MEDIA", media)
    await message.reply(
        f"<b>{label.capitalize()} do menu atualizado.</b>\n"
        "O próximo <code>/start</code> já usa essa mídia."
    )


# ---------- Estatísticas ----------
@router.callback_query(F.data == "admin:stats")
async def cb_stats(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_admin(query.from_user.id, config):
        return await _deny(query)
    users = await db.count_users()
    vips = await db.count_active_vips()
    vip2s = await db.count_active_vip2s()
    total = await db.count_orders()
    delivered = await db.count_orders("delivered")
    pending = await db.count_orders("pending")
    failed = await db.count_orders("failed")
    text = (
        "<b>Estatísticas</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Usuários: <b>{users}</b>\n"
        f"VIPs ativos: <b>{vips}</b>\n"
        f"VIP2 ativos: <b>{vip2s}</b>\n"
        f"Pedidos totais: <b>{total}</b>\n"
        f"Entregues: <b>{delivered}</b>\n"
        f"Pendentes: <b>{pending}</b>\n"
        f"Falhas: <b>{failed}</b>"
    )
    await edit_screen(query, text, admin_panel())
    await query.answer()


# ---------- Estoque da API de Passe ----------
@router.callback_query(F.data == "admin:estoque")
async def cb_estoque(query: CallbackQuery, config: Config, passe: PasseApi) -> None:
    if not _is_admin(query.from_user.id, config):
        return await _deny(query)
    await query.answer("Consultando estoque...")
    result = await passe.estoque()
    if not result.ok:
        text = "<b>Estoque Passe (API)</b>\n\nNão foi possível consultar."
    else:
        d = result.data if isinstance(result.data, dict) else {}
        passes = d.get("passes") or d.get("disponivel") or d.get("estoque") or "?"
        diamonds = d.get("diamonds") or d.get("diamantes") or "?"
        accounts = d.get("contas") or d.get("accounts") or "?"
        text = (
            "<b>Estoque Passe (API)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Passes disponíveis: <b>{passes}</b>\n"
            f"Diamantes: <b>{diamonds}</b>\n"
            f"Contas: <b>{accounts}</b>"
        )
    await edit_screen(query, text, admin_panel())


# ---------- Broadcast ----------
@router.callback_query(F.data == "admin:broadcast")
async def cb_broadcast_start(
    query: CallbackQuery, state: FSMContext, config: Config
) -> None:
    if not _is_admin(query.from_user.id, config):
        return await _deny(query)
    await state.set_state(AdminBroadcast.waiting_message)
    await edit_screen(
        query,
        "<b>Broadcast</b>\n\n"
        "Envie a mensagem que será disparada para todos os usuários.\n"
        "Use /cancel para abortar.",
        back_home(),
    )
    await query.answer()


@router.message(AdminBroadcast.waiting_message, F.text.regexp(r"^(?!/).+"))
async def broadcast_send(
    message: Message, state: FSMContext, config: Config, db: Database, bot: Bot
) -> None:
    if not _is_admin(message.from_user.id, config):
        return
    await state.clear()
    user_ids = await db.all_user_ids()
    await message.answer(f"Enviando para {len(user_ids)} usuários...")

    sent, failed = 0, 0
    for uid in user_ids:
        try:
            await message.copy_to(uid)
            sent += 1
        except Exception:  # noqa: BLE001
            failed += 1
        await asyncio.sleep(0.05)

    await message.answer(
        f"Broadcast concluído.\nEnviados: <b>{sent}</b> · Falhas: <b>{failed}</b>",
        reply_markup=admin_panel(),
    )


# ---------------------------------------------------------------------------
# Moderação: /banir e /desbanir (Yosh 02/01)
# Grupo: dono ou admin do grupo, alvo por resposta/ID/@username.
# PV (só dono): /banir <ID ou @username> [motivo] remove a pessoa de
# TODOS os grupos onde o bot é admin com permissão de banir, sem avisar
# em nenhum grupo; /banir <ID_GRUPO> <ID ou @username> [motivo] = 1 grupo.
# Confirmação por botão no PV/grupo e log privado pro dono.
# ---------------------------------------------------------------------------
import time as _time

_BAN_PENDING: dict[str, dict] = {}
_BAN_TTL = 120


def _ban_label(user) -> str:
    nome = html.escape(getattr(user, "full_name", "") or "usuário")
    username = getattr(user, "username", None)
    return f"{nome} (@{html.escape(username)})" if username else nome


async def _mod_authorized(message: Message, bot: Bot, config: Config) -> int | None:
    """ID de quem pode moderar: dono configurado ou admin do grupo."""
    owner_id = await resolve_owner_id(message, bot, config)
    if owner_id:
        return owner_id
    if not message.from_user:
        return None
    try:
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    except Exception:  # noqa: BLE001
        return None
    if getattr(member, "status", "") in {"creator", "administrator"}:
        return int(message.from_user.id)
    return None


async def _bot_can_restrict(bot: Bot, chat_id: int) -> bool:
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
    except Exception:  # noqa: BLE001
        return False
    if getattr(member, "status", "") == "creator":
        return True
    return bool(
        getattr(member, "status", "") == "administrator"
        and getattr(member, "can_restrict_members", False)
    )


async def _resolve_target_token(token: str, bot: Bot):
    """(user_id, label) de um token ID numérico ou @username."""
    token = (token or "").strip()
    if token.isdigit():
        return int(token), f"ID {token}"
    if token.startswith("@") and len(token) > 1:
        try:
            chat = await bot.get_chat(token)
        except Exception:  # noqa: BLE001
            return None, ""
        if getattr(chat, "type", "") != "private":
            return None, ""
        return int(chat.id), _ban_label(chat)
    return None, ""


async def _resolve_ban_target(message: Message, bot: Bot):
    """(user_id, label, motivo) por resposta, ID, @username ou menção."""
    text = (message.text or "").strip()
    parts = text.split(maxsplit=1)
    args = parts[1].strip() if len(parts) > 1 else ""

    reply = message.reply_to_message
    if reply is not None and reply.from_user is not None:
        return int(reply.from_user.id), _ban_label(reply.from_user), args

    for entity in message.entities or []:
        if entity.type == "text_mention" and entity.user is not None:
            resto = text[entity.offset + entity.length:].strip()
            return int(entity.user.id), _ban_label(entity.user), resto

    if not args:
        return None, "", ""
    token, _, resto = args.partition(" ")
    target_id, label = await _resolve_target_token(token, bot)
    return target_id, label, resto.strip()


async def _ban_prepare(
    message: Message,
    bot: Bot,
    config: Config,
    acao: str,
    requester_id: int,
    chats: list[tuple[int, str]],
    target_id: int,
    label: str,
    motivo: str,
    todos: bool = False,
) -> None:
    """Valida proteções e pede confirmação (nada executa sem confirmar)."""
    me = await bot.get_me()
    if target_id == me.id:
        await message.answer("Não dá pra me banir pelo meu próprio comando.")
        return
    if acao == "ban":
        if target_id in {int(x) for x in config.admin_ids} or target_id in OWNER_IDS:
            await message.answer("Dono do bot não pode ser banido.")
            return
        if target_id == requester_id:
            await message.answer("Você não pode se banir.")
            return
        if not todos and len(chats) == 1:
            try:
                member = await bot.get_chat_member(chats[0][0], target_id)
            except Exception:  # noqa: BLE001
                member = None
            if member is not None and getattr(member, "status", "") in {
                "creator",
                "administrator",
            }:
                await message.answer(
                    "Administrador do grupo não pode ser banido por aqui."
                )
                return
            if member is not None and getattr(member, "status", "") == "kicked":
                await message.answer(f"{label} já está banido deste grupo.")
                return

    agora = _time.time()
    for tok in [t for t, p in _BAN_PENDING.items() if p["expira"] < agora]:
        _BAN_PENDING.pop(tok, None)
    token = secrets.token_urlsafe(9)
    _BAN_PENDING[token] = {
        "acao": acao,
        "chats": chats,
        "todos": todos,
        "target_id": int(target_id),
        "label": label,
        "motivo": motivo,
        "requester_id": int(requester_id),
        "expira": agora + _BAN_TTL,
    }
    if todos:
        titulo = (
            "Remover de TODOS os grupos?"
            if acao == "ban"
            else "Desbanir de TODOS os grupos?"
        )
        nomes = "\n".join(
            f"• {html.escape(title)} (<code>{chat_id}</code>)"
            for chat_id, title in chats[:20]
        )
        if len(chats) > 20:
            nomes += f"\n• … e mais {len(chats) - 20} grupo(s)"
        texto = (
            f"<b>{titulo}</b>\n\nUsuário: {label}\nID: <code>{target_id}</code>\n"
            f"Grupos onde sou admin: <b>{len(chats)}</b>\n{nomes}\n"
            "Sem aviso em nenhum grupo."
        )
    else:
        titulo = "Banir do grupo?" if acao == "ban" else "Desbanir do grupo?"
        texto = (
            f"<b>{titulo}</b>\n\nUsuário: {label}\nID: <code>{target_id}</code>\n"
            f"Grupo: {html.escape(chats[0][1])} (<code>{chats[0][0]}</code>)"
        )
    if motivo:
        texto += f"\nMotivo: {html.escape(motivo)}"
    texto += "\n\nConfirme em até 2 minutos."
    await message.answer(
        texto,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Confirmar", callback_data=f"banmod:ok:{token}"
                    ),
                    InlineKeyboardButton(
                        text="❌ Cancelar", callback_data=f"banmod:no:{token}"
                    ),
                ]
            ]
        ),
    )


async def _cmd_moderacao_pv(
    message: Message, bot: Bot, config: Config, acao: str, db
) -> None:
    """PV do dono: sem grupo = todos os grupos; com ID do grupo = só ele."""
    verbo = "banir" if acao == "ban" else "desbanir"
    owner_id = await resolve_owner_id(message, bot, config)
    if not owner_id:
        await message.answer("Só o dono pode usar isso no privado.")
        return
    text = (message.text or "").strip()
    parts = text.split(maxsplit=1)
    args = parts[1].strip() if len(parts) > 1 else ""
    tokens = args.split()
    if not tokens:
        await message.answer(
            f"Uso no privado:\n"
            f"<code>/{verbo} &lt;ID ou @username&gt; [motivo]</code> — "
            f"{'remove' if acao == 'ban' else 'desbane'} de <b>todos</b> os "
            f"grupos onde sou admin, sem avisar nos grupos.\n"
            f"<code>/{verbo} &lt;ID_GRUPO&gt; &lt;ID ou @username&gt; [motivo]</code>"
            f" — só naquele grupo."
        )
        return

    # Forma 1 grupo: /banir -100123456 444 motivo
    if re.fullmatch(r"-\d+", tokens[0]) and len(tokens) >= 2:
        chat_id = int(tokens[0])
        target_id, label = await _resolve_target_token(tokens[1], bot)
        if not target_id:
            await message.answer("Usuário inválido. Use ID numérico ou @username.")
            return
        motivo = " ".join(tokens[2:])
        if not await _bot_can_restrict(bot, chat_id):
            await message.answer(
                "Não sou administrador desse grupo com permissão de banir "
                "(ou o ID do grupo está errado)."
            )
            return
        try:
            chat = await bot.get_chat(chat_id)
            title = getattr(chat, "title", None) or str(chat_id)
        except Exception:  # noqa: BLE001
            title = str(chat_id)
        await _ban_prepare(
            message, bot, config, acao, int(owner_id),
            [(chat_id, title)], target_id, label, motivo,
        )
        return

    # Forma todos: /banir 444 motivo
    target_id, label = await _resolve_target_token(tokens[0], bot)
    if not target_id:
        await message.answer(
            f"Uso: <code>/{verbo} &lt;ID ou @username&gt; [motivo]</code>"
        )
        return
    motivo = " ".join(tokens[1:])
    if db is None:
        await message.answer("Banco indisponível pra listar os grupos agora.")
        return
    try:
        grupos = await db.list_bot_groups(active_only=True)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao listar grupos pra moderação no PV")
        await message.answer("Não consegui listar os grupos agora.")
        return
    chats: list[tuple[int, str]] = []
    for grupo in grupos:
        chat_id = int(grupo["chat_id"])
        if await _bot_can_restrict(bot, chat_id):
            chats.append((chat_id, grupo.get("title") or str(chat_id)))
    if not chats:
        await message.answer(
            "Não sou administrador com permissão de banir em nenhum grupo "
            "registrado. Me promova a admin do grupo primeiro."
        )
        return
    await _ban_prepare(
        message, bot, config, acao, int(owner_id),
        chats, target_id, label, motivo, todos=True,
    )


async def _cmd_moderacao(
    message: Message, bot: Bot, config: Config, acao: str, db=None
) -> None:
    verbo = "banir" if acao == "ban" else "desbanir"
    if message.chat.type == "private":
        await _cmd_moderacao_pv(message, bot, config, acao, db)
        return
    if message.chat.type not in {"group", "supergroup"}:
        await message.answer("Esse comando só funciona no grupo ou no meu privado.")
        return
    requester_id = await _mod_authorized(message, bot, config)
    if not requester_id:
        await message.answer("Só o dono ou administrador do grupo pode usar isso.")
        return
    if not await _bot_can_restrict(bot, message.chat.id):
        await message.answer(
            "Preciso ser administrador do grupo com permissão de banir usuários."
        )
        return
    target_id, label, motivo = await _resolve_ban_target(message, bot)
    if not target_id:
        await message.answer(
            f"Uso: responda a mensagem da pessoa com /{verbo}, "
            f"ou /{verbo} <ID ou @username> [motivo]."
        )
        return
    await _ban_prepare(
        message, bot, config, acao, int(requester_id),
        [(int(message.chat.id), message.chat.title or str(message.chat.id))],
        target_id, label, motivo,
    )


@router.message(Command("banir", "ban"))
async def cmd_banir(message: Message, bot: Bot, config: Config, db: Database = None) -> None:
    await _cmd_moderacao(message, bot, config, "ban", db)


@router.message(Command("desbanir", "unban"))
async def cmd_desbanir(message: Message, bot: Bot, config: Config, db: Database = None) -> None:
    await _cmd_moderacao(message, bot, config, "unban", db)


@router.callback_query(F.data.startswith("banmod:"))
async def cb_moderacao(query: CallbackQuery, bot: Bot, config: Config) -> None:
    _, decisao, token = (query.data or "").split(":", 2)
    pendente = _BAN_PENDING.pop(token, None)
    if pendente is None or pendente["expira"] < _time.time():
        await query.answer("Confirmação expirada. Use o comando de novo.", show_alert=True)
        return
    if query.from_user.id not in {
        pendente["requester_id"],
        *[int(x) for x in config.admin_ids],
    }:
        _BAN_PENDING[token] = pendente
        await query.answer("Só quem pediu pode confirmar.", show_alert=True)
        return
    if decisao == "no":
        await query.message.edit_text("Cancelado. Ninguém foi banido/desbanido.")
        await query.answer()
        return
    acao = pendente["acao"]
    ok_chats: list[tuple[int, str]] = []
    falhas: list[tuple[int, str, str]] = []
    protegidos: list[tuple[int, str]] = []
    for chat_id, title in pendente["chats"]:
        if acao == "ban" and pendente["todos"]:
            # Admin/criador daquele grupo não sai por aqui; pula só ele.
            try:
                member = await bot.get_chat_member(chat_id, pendente["target_id"])
            except Exception:  # noqa: BLE001
                member = None
            if member is not None and getattr(member, "status", "") in {
                "creator",
                "administrator",
            }:
                protegidos.append((chat_id, title))
                continue
        try:
            if acao == "ban":
                await bot.ban_chat_member(chat_id, pendente["target_id"])
            else:
                await bot.unban_chat_member(
                    chat_id, pendente["target_id"], only_if_banned=True
                )
            ok_chats.append((chat_id, title))
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Falha ao %s user=%s chat=%s", acao, pendente["target_id"], chat_id
            )
            falhas.append((chat_id, title, str(exc)))
    feito = "banido" if acao == "ban" else "desbanido"
    if pendente["todos"]:
        texto = (
            f"✅ {pendente['label']} (ID <code>{pendente['target_id']}</code>) "
            f"foi {feito} de <b>{len(ok_chats)}/{len(pendente['chats'])}</b> "
            f"grupo(s), sem aviso nos grupos."
        )
        if protegidos:
            texto += (
                f"\nPulados (admin do grupo): "
                + ", ".join(html.escape(t) for _, t in protegidos)
            )
        if falhas:
            texto += "\nFalhas: " + ", ".join(
                f"{html.escape(t)} ({html.escape(e)})" for _, t, e in falhas
            )
        await query.message.edit_text(texto)
    elif falhas:
        await query.message.edit_text(
            f"Não consegui {'banir' if acao == 'ban' else 'desbanir'}: "
            f"{html.escape(falhas[0][2])}"
        )
    else:
        await query.message.edit_text(
            f"✅ {pendente['label']} (ID <code>{pendente['target_id']}</code>) "
            f"foi {feito} do grupo."
        )
    await query.answer()
    if not ok_chats:
        return
    logger.info(
        "MODERACAO %s | chats=%s target=%s por=%s motivo=%s",
        acao, [c for c, _ in ok_chats], pendente["target_id"],
        pendente["requester_id"], pendente["motivo"] or "-",
    )
    grupos_log = "\n".join(
        f"• {html.escape(title)} (<code>{chat_id}</code>)" for chat_id, title in ok_chats
    )
    log = (
        f"🛡️ <b>Moderação Bottg</b>\n"
        f"Ação: {'banimento' if acao == 'ban' else 'desbanimento'}"
        f"{' (todos os grupos, via PV)' if pendente['todos'] else ''}\n"
        f"Grupo(s):\n{grupos_log}\n"
        f"Usuário: {pendente['label']} (ID <code>{pendente['target_id']}</code>)\n"
        f"Por: ID <code>{pendente['requester_id']}</code>"
    )
    if pendente["motivo"]:
        log += f"\nMotivo: {html.escape(pendente['motivo'])}"
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(int(admin_id), log)
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao enviar log de moderação ao dono %s", admin_id)
