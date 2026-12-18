"""Painel do dono guiado por botões, por etapas, sem emoji.

Caminho principal: /admin -> categorias -> item -> explicação curta ->
"envie o novo valor" -> confirmação com antigo e novo. Os comandos antigos
(/preco, /setkey, /estoque etc.) continuam funcionando por baixo.
Só IDs em ADMIN_IDS acessam. Segredo nunca é ecoado inteiro: a confirmação
mostra só a máscara.
"""
from __future__ import annotations

import asyncio
import html
import logging
import secrets
import string
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.catalog import resolve_product, resolve_products
from app.config import DIAMOND_PACKS, Config
from app.database import Database
from app.owner_auth import resolve_owner_id
from app.produtos_loja import (
    CAT_OFF_PREFIX,
    OFF_PREFIX,
    PRICE_PREFIX,
    price_cents_for,
    set_dima_price,
)
from app.services.kasane_products import TIPOS, KasaneProductsApi, KasaneUnavailable
from app.ui import edit_screen
from app.utils import format_price

logger = logging.getLogger(__name__)
router = Router(name="owner_panel")

PAGE_SIZE = 8

# Produtos principais com preço editável pelo painel (código, rótulo, explicação).
MAIN_PRODUCTS: list[tuple[str, str, str]] = [
    ("autolike220", "Auto Like 220 (por dia)", "Preço de 1 dia do Auto Like 220. Fonte: FreeFireLikes via kasane. O total do plano é este valor vezes os dias."),
    ("autolike500", "Auto Like 500 (por dia)", "Preço de 1 dia do Auto Like 500/1000. Fonte: FFHub via kasane. O total do plano é este valor vezes os dias."),
    ("autolike720", "Auto Like 720 (por dia)", "Preço de 1 dia do Auto Like 720 (envio às 13:01). Fonte: Scarpe 500 + FreeFireLikes 220. O Scarpe usa o usuário/senha do Like System de Chaves e URLs quando preenchidos; vazios, entrega via kasane. O total do plano é este valor vezes os dias."),
    ("autolike2220", "Auto Like 2220 (por dia)", "Preço de 1 dia do Auto Like 2220 (envio às 13:01). Fonte: Reserva 220 (gate medido) + userbot FFD 2.000, via kasane. O total do plano é este valor vezes os dias."),
    ("passe", "Passe de Elite (legado)", "Fora da venda local: Passe vende pela Loja de produtos kasane. Preço só de pedidos antigos."),
    ("vip_access", "VIP (30 dias)", "Preço do VIP que libera o /like sem limite semanal."),
    ("reseller_access", "Acesso Revenda", "Preço único para ativar a tabela de revendedor."),
    ("bot_rental", "Aluguel do bot (30 dias)", "Preço do aluguel do bot para 1 grupo por 30 dias."),
    ("like2_single", "Likes envio único (legado)", "Fora da venda; pedidos antigos entregam via kasane ffhub500."),
    ("snickers", "Snickers (legado)", "Fora da venda local: Snickers vende pela Loja de produtos kasane."),
]
MAIN_LABELS = {code: label for code, label, _ in MAIN_PRODUCTS}
MAIN_HELP = {code: help_text for code, _, help_text in MAIN_PRODUCTS}

# Chaves/URLs editáveis: alias -> (setting, rótulo, explicação, é_url)
KEYS: dict[str, tuple[str, str, str, bool]] = {
    "ffhub": ("FFHUB_API_KEY", "Chave FFHub (legado)", "Não é mais exigida: Auto Like 500 entrega via kasane ffhub500, com a chave lá. Só diagnóstico de pedidos antigos.", False),
    "autosystem": ("AUTOSYSTEM_API_KEY", "Chave Auto Like System (legado)", "Não é mais exigida: Auto Like 220 e /like entregam via kasane freefirelikes220, com a chave lá.", False),
    "passe": ("PASSE_API_KEY", "Chave Passe (legado)", "Não é mais exigida: Passe vende pela Loja de produtos kasane. Só pedidos antigos.", False),
    "mp": ("MERCADOPAGO_ACCESS_TOKEN", "Token Pix (Mercado Pago)", "Access Token que gera os Pix e confirma pagamentos. Por segurança ele NÃO é salvo no banco/painel: defina MERCADOPAGO_ACCESS_TOKEN nas variáveis de ambiente do servidor e reinicie. Se existir valor antigo no banco, a variável do servidor vence.", False),
    "bottg": ("BOTTG_SERVICE_KEY", "Chave Loja de produtos", "Chave de serviço da kasane: Loja de produtos e Auto Like 220/500/720/2220. Sem ela, esses produtos ficam indisponíveis.", False),
    "ls_usuario": ("LS_USUARIO", "Usuário Like System (Scarpe)", "Usuário do painel Like System, da etapa Scarpe 500 do Auto Like 720. Preenchido junto com a senha, o Scarpe roda direto com essa conta; vazio, entrega via kasane. Envie - para limpar e voltar pra kasane.", False),
    "ls_senha": ("LS_SENHA", "Senha Like System (Scarpe)", "Senha do painel Like System, da etapa Scarpe 500 do Auto Like 720. Nunca aparece na tela nem no log, e sua mensagem é apagada. Envie - para limpar e voltar pra kasane.", False),
    "kasane_url": ("KASANE_URL", "URL Loja de produtos", "Endereço da Loja de produtos. Normalmente não precisa mexer.", True),
    "hublike_url": ("HUBLIKE_URL", "URL Hublike", "Endereço da Hublike API usada pelo /like quando liberada.", True),
    "hublike_key": ("HUBLIKE_KEY", "Chave Hublike", "Chave da Hublike API.", False),
    "ia": ("SQUARECLOUD_AI_KEY", "Chave IA do suporte", "Chave da atendente virtual do suporte.", False),
    "likes": ("LIKES_API_KEY", "Chave Likes (legado)", "Chave antiga de likes. Só mexa se souber o motivo.", False),
}

TIPO_LABELS = {
    "dima": "Diamantes",
    "passe": "Passe de Elite",
    "ninja": "Pacote Ninja",
    "item": "Itens da loja",
    "pacote": "Pacotes aleatórios",
}


class OwnerPanel(StatesGroup):
    waiting_value = State()


def _is_owner(user_id: int, config: Config) -> bool:
    return int(user_id) in {int(x) for x in config.admin_ids}


async def _deny(query: CallbackQuery) -> None:
    await query.answer("Painel só do dono.", show_alert=True)


def _mask(value: str) -> str:
    # Nunca mostra pedaço do segredo: só se está definida.
    return "definida" if (value or "").strip() else "não definida"


# setting -> atributo do Config vindo do ambiente do servidor. Chave que só
# existe na env aparecia como "não definida" no painel (mentira): agora o
# painel mostra definida + origem, sem mostrar valor nenhum.
_ENV_ORIGEM = {
    "FFHUB_API_KEY": "ffhub_api_key",
    "AUTOSYSTEM_API_KEY": "autosystem_api_key",
    "PASSE_API_KEY": "passe_api_key",
    "MERCADOPAGO_ACCESS_TOKEN": "mp_access_token",
    "BOTTG_SERVICE_KEY": "bottg_service_key",
    "LS_USUARIO": "ls_usuario",
    "LS_SENHA": "ls_senha",
    "KASANE_URL": "kasane_url",
    "LIKES_API_KEY": "likes_api_key",
}


def _origem_chave(config: Config, saved: dict, setting: str) -> str:
    if setting == "MERCADOPAGO_ACCESS_TOKEN":
        # Env vence o banco; valor só no banco é legado pra migrar.
        if str(getattr(config, "mp_access_token", "") or "").strip():
            return "definida (servidor)"
        if (saved.get(setting) or "").strip():
            return "definida (banco — migrar p/ servidor)"
        return "não definida"
    if (saved.get(setting) or "").strip():
        return "definida (painel)"
    if setting in {"LS_USUARIO", "LS_SENHA"} and setting in saved:
        # Dono limpou no painel: vale o vazio (volta pra kasane),
        # mesmo se existir valor antigo no servidor.
        return "não definida"
    attr = _ENV_ORIGEM.get(setting)
    if attr and str(getattr(config, attr, "") or "").strip():
        return "definida (servidor)"
    return "não definida"


def _parse_price(raw: str) -> Decimal | None:
    try:
        value = Decimal(
            (raw or "").strip().upper().replace("R$", "").replace(" ", "").replace(",", ".")
        )
    except (InvalidOperation, ValueError):
        return None
    if value <= 0:
        return None
    return value.quantize(Decimal("0.01"))


def _kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _back(data: str = "own:home", label: str = "‹ Voltar") -> list[InlineKeyboardButton]:
    return [_btn(label, data)]


def home_markup() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(_btn("Preços", "own:precos"), _btn("Chaves e URLs", "own:chaves"))
    kb.row(_btn("Estoque", "own:estoque"), _btn("Pedidos e vendas", "own:pedidos"))
    kb.row(_btn("VIP, acessos e avisos", "own:priv"))
    kb.row(_btn("Comandos antigos", "own:cmds"))
    kb.row(_btn("‹ Menu do cliente", "nav:v2:home"))
    return kb.as_markup()


HOME_TEXT = (
    "<b>PAINEL DO DONO</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Tudo por botões, em etapas. Escolha uma categoria:\n\n"
    "<b>Preços</b> — todos os produtos e a Loja de produtos\n"
    "<b>Chaves e URLs</b> — integrações, com confirmação mascarada\n"
    "<b>Estoque</b> — quantidades e ligar/desligar categorias\n"
    "<b>Pedidos e vendas</b> — números, recentes e pedidos em análise\n"
    "<b>VIP, acessos e avisos</b> — VIP, VIP2, gift card, broadcast"
)


async def open_panel(message: Message) -> None:
    await message.answer(HOME_TEXT, reply_markup=home_markup())


@router.message(Command("painel", "dono"))
async def cmd_panel(message: Message, config: Config, bot: Bot) -> None:
    if await resolve_owner_id(message, bot, config) is None:
        return
    if message.chat.type != "private":
        await message.reply("Abra o painel no privado do bot, por segurança.")
        return
    await open_panel(message)


@router.callback_query(F.data == "own:home")
async def cb_home(query: CallbackQuery, state: FSMContext, config: Config) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    await state.clear()
    await edit_screen(query, HOME_TEXT, home_markup())


# ---------------------------------------------------------------------------
# Preços
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "own:precos")
async def cb_precos(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    resolved = await resolve_products(config, db)
    rows: list[list[InlineKeyboardButton]] = []
    for code, label, _ in MAIN_PRODUCTS:
        rp = resolved.get(code)
        price = f" — R$ {format_price(rp.price)}" if rp else ""
        rows.append([_btn(f"{label}{price}"[:60], f"own:p:{code}")])
    rows.append([_btn("Diamantes (pacotes)", "own:precos:dima")])
    rows.append([_btn("Loja de produtos (itens)", "own:precos:loja")])
    discount = await db.get_owner_setting("RESELLER_DISCOUNT_PERCENT") or "20"
    rows.append([_btn(f"Desconto revenda (só likes) — {discount}%", "own:ask:desconto")])
    markup = await db.get_owner_setting("GIFT_MARKUP_PERCENT") or "30"
    rows.append([_btn(f"Margem presentes — {markup}%", "own:ask:margem")])
    rows.append(_back())
    await edit_screen(
        query,
        "<b>PREÇOS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Toque no produto para ver o preço atual e trocar. "
        "Você confirma o valor novo antes de salvar.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:p:"))
async def cb_product_price(
    query: CallbackQuery, config: Config, db: Database
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    code = query.data.split(":", 2)[2]
    if code not in MAIN_LABELS:
        return
    rp = await resolve_product(config, db, code)
    current = f"R$ {format_price(rp.price)}" if rp else "não definido"
    service = ""
    if rp and not rp.available:
        service = f"\nIndisponível — motivo: {html.escape(rp.motivo_indisponivel)}."
    await edit_screen(
        query,
        f"<b>{MAIN_LABELS[code]}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{MAIN_HELP[code]}\n\n"
        f"Preço atual: <b>{current}</b>{service}",
        _kb([
            [_btn("Enviar novo preço", f"own:ask:price:{code}")],
            _back("own:precos"),
        ]),
    )


@router.callback_query(F.data == "own:precos:dima")
async def cb_precos_dima(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    resolved = await resolve_products(config, db)
    rows = []
    for qty in DIAMOND_PACKS:
        rp = resolved.get(f"dima_{qty}")
        price = f" — R$ {format_price(rp.price)}" if rp and rp.price > 0 else ""
        rows.append([_btn(f"{qty:,} diamantes{price}".replace(",", "."), f"own:dima:{qty}")])
    rows.append(_back("own:precos"))
    await edit_screen(
        query,
        "<b>DIAMANTES</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Um preço só por pacote: vale na Loja de produtos e em qualquer "
        "outra tela. Toque no pacote para trocar.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:dima:"))
async def cb_dima_price(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    qty = int(query.data.split(":")[-1])
    rp = await resolve_product(config, db, f"dima_{qty}")
    current = f"R$ {format_price(rp.price)}" if rp and rp.price > 0 else "padrão da loja"
    await edit_screen(
        query,
        f"<b>{qty:,} diamantes</b>\n".replace(",", ".")
        + "━━━━━━━━━━━━━━━━━━━━\n"
        f"Preço atual: <b>{current}</b>",
        _kb([
            [_btn("Enviar novo preço", f"own:ask:dima:{qty}")],
            _back("own:precos:dima"),
        ]),
    )


@router.callback_query(F.data == "own:precos:loja")
async def cb_precos_loja(query: CallbackQuery, config: Config) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    rows = [[_btn(TIPO_LABELS[tipo], f"own:loja:{tipo}:0")] for tipo in TIPOS]
    rows.append(_back("own:precos"))
    await edit_screen(
        query,
        "<b>LOJA DE PRODUTOS — PREÇOS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Escolha a categoria. Dentro dela, cada produto mostra o preço "
        "de venda atual; toque para trocar, voltar ao padrão ou desativar.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:loja:"))
async def cb_loja_list(
    query: CallbackQuery,
    config: Config,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    parts = query.data.split(":")
    tipo = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    if tipo not in TIPOS:
        return
    try:
        products = await kasane_produtos.catalog(f"tg-{query.from_user.id}")
    except KasaneUnavailable:
        await edit_screen(
            query,
            "<b>Loja de produtos indisponível agora.</b>\n\n"
            "Confira a chave em <b>Chaves e URLs</b> e tente de novo.",
            _kb([_back("own:precos:loja")]),
        )
        return
    items = [p for p in products if p.tipo == tipo]
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = []
    for product in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        cents = await price_cents_for(db, product, 0)
        price = f"R$ {format_price(cents / 100)}" if cents else "fora de venda"
        rows.append([_btn(f"{product.nome} — {price}"[:60], f"own:lp:{product.ref}")])
    nav = []
    if page > 0:
        nav.append(_btn("‹ Anterior", f"own:loja:{tipo}:{page - 1}"))
    if page < pages - 1:
        nav.append(_btn("Próxima ›", f"own:loja:{tipo}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(_back("own:precos:loja"))
    await edit_screen(
        query,
        f"<b>{TIPO_LABELS[tipo].upper()}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Página {page + 1}/{pages}. Toque no produto:",
        _kb(rows),
    )


async def _loja_product(kasane_produtos: KasaneProductsApi, user_id: int, ref: str):
    try:
        products = await kasane_produtos.catalog(f"tg-{user_id}")
    except KasaneUnavailable:
        return None
    return next((p for p in products if p.ref == ref), None)


@router.callback_query(F.data.startswith("own:lp:"))
async def cb_loja_product(
    query: CallbackQuery,
    config: Config,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    ref = query.data.split(":", 2)[2]
    product = await _loja_product(kasane_produtos, query.from_user.id, ref)
    if not product:
        await edit_screen(query, "Produto não encontrado no catálogo atual.", _kb([_back("own:precos:loja")]))
        return
    cents = await price_cents_for(db, product, 0)
    custo = (
        f"R$ {format_price(product.custo_centavos / 100)}"
        if product.custo_centavos
        else "sem custo informado"
    )
    venda = f"R$ {format_price(cents / 100)}" if cents else "fora de venda"
    off = bool(await db.get_owner_setting(f"{OFF_PREFIX}{product.chave}"))
    await edit_screen(
        query,
        f"<b>{html.escape(product.nome)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Categoria: <b>{TIPO_LABELS.get(product.tipo, product.tipo)}</b>\n"
        f"Custo: <b>{custo}</b> (só você vê)\n"
        f"Preço de venda: <b>{venda}</b>\n"
        f"Status: <b>{'desativado' if off else 'à venda'}</b>",
        _kb([
            [_btn("Enviar novo preço", f"own:ask:loja:{ref}")],
            [_btn("Voltar ao preço padrão", f"own:lpreset:{ref}")],
            [_btn("Reativar produto" if off else "Desativar produto", f"own:lpoff:{ref}")],
            _back(f"own:loja:{product.tipo}:0"),
        ]),
    )


@router.callback_query(F.data.startswith("own:lpreset:"))
async def cb_loja_reset(
    query: CallbackQuery, config: Config, db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    ref = query.data.split(":", 2)[2]
    product = await _loja_product(kasane_produtos, query.from_user.id, ref)
    if product:
        if product.tipo == "dima" and product.quantidade:
            await set_dima_price(db, int(product.quantidade), None)
        else:
            await db.set_owner_setting(f"{PRICE_PREFIX}{product.chave}", "")
    await query.answer("Preço padrão restaurado.")
    await cb_loja_product(query, config, db, kasane_produtos)


@router.callback_query(F.data.startswith("own:lpoff:"))
async def cb_loja_off(
    query: CallbackQuery, config: Config, db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    ref = query.data.split(":", 2)[2]
    product = await _loja_product(kasane_produtos, query.from_user.id, ref)
    if product:
        off = bool(await db.get_owner_setting(f"{OFF_PREFIX}{product.chave}"))
        await db.set_owner_setting(f"{OFF_PREFIX}{product.chave}", "" if off else "1")
        await query.answer("Produto reativado." if off else "Produto desativado.")
    await cb_loja_product(query, config, db, kasane_produtos)


# ---------------------------------------------------------------------------
# Chaves e URLs
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "own:chaves")
async def cb_chaves(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    saved = await db.all_owner_settings()
    rows = []
    for alias, (setting, label, _help, _is_url) in KEYS.items():
        rows.append([_btn(f"{label} — {_origem_chave(config, saved, setting)}"[:60], f"own:key:{alias}")])
    rows.append(_back())
    await edit_screen(
        query,
        "<b>CHAVES E URLs</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Toque na integração para ver para que serve e trocar o valor. "
        "A confirmação mostra só o começo e o fim — nunca o segredo inteiro. "
        "Envie valores só aqui no privado.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:key:"))
async def cb_key(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    alias = query.data.split(":", 2)[2]
    if alias not in KEYS:
        return
    setting, label, help_text, _is_url = KEYS[alias]
    saved = await db.all_owner_settings()
    rows = []
    if alias != "mp":
        rows.append([_btn("Enviar novo valor", f"own:ask:key:{alias}")])
    rows.append(_back("own:chaves"))
    await edit_screen(
        query,
        f"<b>{label}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{help_text}\n\n"
        f"Estado: <b>{_origem_chave(config, saved, setting)}</b>",
        _kb(rows),
    )


# ---------------------------------------------------------------------------
# Estoque
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "own:estoque")
async def cb_estoque(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    resolved = await resolve_products(config, db)
    rows = []
    for code, label, _ in MAIN_PRODUCTS:
        rp = resolved.get(code)
        stock = rp.stock_label if rp else "?"
        rows.append([_btn(f"{label} — estoque {stock}"[:60], f"own:stock:{code}")])
    rows.append([_btn("Categorias da Loja de produtos", "own:estoque:loja")])
    rows.append([_btn("Consultar estoque do Passe", "admin:estoque")])
    rows.append(_back())
    await edit_screen(
        query,
        "<b>ESTOQUE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Toque no produto para trocar a quantidade. "
        "<b>-1</b> significa ilimitado e <b>0</b> tira de venda.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:stock:"))
async def cb_stock_item(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    code = query.data.split(":", 2)[2]
    if code not in MAIN_LABELS:
        return
    rp = await resolve_product(config, db, code)
    await edit_screen(
        query,
        f"<b>{MAIN_LABELS[code]}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Estoque atual: <b>{rp.stock_label if rp else '?'}</b>\n\n"
        "Use <b>-1</b> para ilimitado ou <b>0</b> para tirar de venda.",
        _kb([
            [_btn("Enviar novo estoque", f"own:ask:stock:{code}")],
            _back("own:estoque"),
        ]),
    )


@router.callback_query(F.data == "own:estoque:loja")
async def cb_estoque_loja(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    rows = []
    for tipo in TIPOS:
        off = bool(await db.get_owner_setting(f"{CAT_OFF_PREFIX}{tipo}"))
        rows.append([
            _btn(
                f"{TIPO_LABELS[tipo]} — {'desativada' if off else 'à venda'}",
                f"own:catoff:{tipo}",
            )
        ])
    rows.append(_back("own:estoque"))
    await edit_screen(
        query,
        "<b>CATEGORIAS DA LOJA</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Toque para desativar ou reativar a categoria inteira na "
        "Loja de produtos.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:catoff:"))
async def cb_cat_off(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    tipo = query.data.split(":")[-1]
    if tipo not in TIPOS:
        return
    off = bool(await db.get_owner_setting(f"{CAT_OFF_PREFIX}{tipo}"))
    await db.set_owner_setting(f"{CAT_OFF_PREFIX}{tipo}", "" if off else "1")
    await query.answer("Categoria reativada." if off else "Categoria desativada.")
    await cb_estoque_loja(query, config, db)


# ---------------------------------------------------------------------------
# Pedidos e vendas
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "own:pedidos")
async def cb_pedidos(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    total = await db.count_orders()
    delivered = await db.count_orders("delivered")
    review = await db.count_orders("review")
    refunded = await db.count_orders("refunded")
    users = await db.count_users()
    await edit_screen(
        query,
        "<b>PEDIDOS E VENDAS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Usuários: <b>{users}</b>\n"
        f"Pedidos: <b>{total}</b> · Entregues: <b>{delivered}</b>\n"
        f"Em análise: <b>{review}</b> · Devolvidos: <b>{refunded}</b>\n\n"
        "Escolha o que quer ver:",
        _kb([
            [_btn("Pedidos recentes", "own:pedidos:recentes")],
            [_btn(f"Pedidos em análise ({review})", "own:pedidos:analise")],
            [_btn("Estatísticas completas", "admin:stats")],
            [_btn("Diagnóstico dos produtos", "own:diag")],
            _back(),
        ]),
    )


@router.callback_query(F.data == "own:pedidos:recentes")
async def cb_pedidos_recentes(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    orders = await db.recent_orders(limit=10)
    lines = ["<b>PEDIDOS RECENTES</b>", "━━━━━━━━━━━━━━━━━━━━", ""]
    if not orders:
        lines.append("Nenhum pedido ainda.")
    for o in orders:
        lines.append(
            f"<b>#{o['id']}</b> {html.escape(str(o['product_code']))} — "
            f"R$ {format_price(float(o['amount']))} · {o['status']}\n"
            f"Cliente <code>{o['user_id']}</code>"
            + (f" · ID <code>{html.escape(str(o['game_id']))}</code>" if o.get("game_id") else "")
        )
        lines.append("")
    await edit_screen(query, "\n".join(lines).rstrip(), _kb([_back("own:pedidos")]))


@router.callback_query(F.data == "own:pedidos:analise")
async def cb_pedidos_analise(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    orders = await db.orders_with_status("review", limit=10)
    if not orders:
        await edit_screen(
            query,
            "<b>PEDIDOS EM ANÁLISE</b>\n━━━━━━━━━━━━━━━━━━━━\nNenhum pedido em análise. Tudo certo por aqui.",
            _kb([_back("own:pedidos")]),
        )
        return
    rows = [
        [_btn(f"#{o['id']} {o['product_code']} — R$ {format_price(float(o['amount']))}"[:60], f"own:ord:{o['id']}")]
        for o in orders
    ]
    rows.append(_back("own:pedidos"))
    await edit_screen(
        query,
        "<b>PEDIDOS EM ANÁLISE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Entrega não confirmada. Toque no pedido para devolver o valor "
        "ao saldo do cliente ou marcar como entregue.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:ord:"))
async def cb_order(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    order_id = int(query.data.split(":")[-1])
    order = await db.get_order(order_id)
    if not order:
        await edit_screen(query, "Pedido não encontrado.", _kb([_back("own:pedidos")]))
        return
    block = await db.order_refund_block_reason(order)
    remaining_cents = await db.order_refund_remaining_cents(order)
    rows = []
    if not block:
        rows.append(
            [_btn("Devolver ao saldo do cliente", f"own:refund:{order_id}")]
        )
    rows.append([_btn("Marcar como entregue", f"own:complete:{order_id}")])
    rows.append(_back("own:pedidos:analise"))
    await edit_screen(
        query,
        f"<b>PEDIDO #{order_id}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{html.escape(str(order['product_code']))}</b>\n"
        f"Valor: <b>R$ {format_price(float(order['amount']))}</b>\n"
        f"Cliente: <code>{order['user_id']}</code>\n"
        f"ID: <code>{html.escape(str(order.get('game_id') or '—'))}</code>\n"
        f"Status: <b>{order['status']}</b>\n\n"
        + (
            f"Estorno bloqueado: {html.escape(block)}.\n\n"
            if block
            else "<b>Devolver ao saldo</b> estorna o restante "
            f"(R$ {format_price(remaining_cents / 100)}) para a carteira "
            "do cliente. "
        )
        + "<b>Marcar entregue</b> fecha o pedido sem estorno.",
        _kb(rows),
    )


@router.callback_query(F.data.startswith("own:refund:"))
async def cb_refund_confirm(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    order_id = int(query.data.split(":")[-1])
    order = await db.get_order(order_id)
    if not order:
        return
    block = await db.order_refund_block_reason(order)
    if block:
        await edit_screen(
            query,
            f"<b>Pedido #{order_id} não pode ser estornado.</b>\n\n"
            f"Motivo: {html.escape(block)}. Nada foi feito.",
            _kb([_back(f"own:ord:{order_id}")]),
        )
        return
    remaining_cents = await db.order_refund_remaining_cents(order)
    await edit_screen(
        query,
        f"<b>Confirmar devolução do pedido #{order_id}?</b>\n\n"
        f"R$ {format_price(remaining_cents / 100)} (restante) voltam "
        f"para o saldo do cliente <code>{order['user_id']}</code> "
        "e ele é avisado.",
        _kb([
            [_btn("Sim, devolver", f"own:refundok:{order_id}")],
            _back(f"own:ord:{order_id}", "‹ Voltar sem devolver"),
        ]),
    )


@router.callback_query(F.data.startswith("own:refundok:"))
async def cb_refund_ok(query: CallbackQuery, config: Config, db: Database, bot: Bot) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    order_id = int(query.data.split(":")[-1])
    order = await db.get_order(order_id)
    if not order:
        await query.answer("Pedido não encontrado.", show_alert=True)
        return
    # Prova de pagamento/débito + bloqueio active/sending, conferidos
    # de novo na confirmação (status pode ter mudado na tela aberta).
    block = await db.order_refund_block_reason(order)
    if block:
        await query.answer(f"Não estornado: {block}", show_alert=True)
        return
    remaining_cents = await db.order_refund_remaining_cents(order)
    new_balance, credited = await db.credit_wallet_once(
        int(order["user_id"]), remaining_cents, order_id=order_id,
        description=f"Estorno do pedido #{order_id}",
        purpose="refund",
    )
    credited_cents = remaining_cents if credited else 0
    amount = Decimal(credited_cents) / Decimal(100)
    await db.update_order_status(order_id, "refunded", "estorno pelo painel do dono")
    try:
        await bot.send_message(
            int(order["user_id"]),
            "<b>Pedido estornado</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Pedido: <code>#{order_id}</code>\n"
            f"R$ {format_price(amount)} devolvidos ao seu saldo.\n"
            f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>",
        )
    except Exception:  # noqa: BLE001
        pass
    await query.answer("Valor devolvido.")
    await edit_screen(
        query,
        f"<b>Pedido #{order_id} devolvido.</b>\n\nO cliente foi avisado e o valor já está no saldo dele.",
        _kb([_back("own:pedidos")]),
    )


@router.callback_query(F.data.startswith("own:complete:"))
async def cb_complete(query: CallbackQuery, config: Config, db: Database, bot: Bot) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    order_id = int(query.data.split(":")[-1])
    order = await db.get_order(order_id)
    if not order or order["status"] in {
        "delivered", "refunded", "pending", "expired",
        "active", "sending", "processing", "reserved",
    }:
        await query.answer(
            "Pedido já resolvido ou ainda em andamento.", show_alert=True
        )
        return
    await db.update_order_status(order_id, "delivered", "concluído pelo painel do dono")
    try:
        await bot.send_message(
            int(order["user_id"]),
            f"<b>Pedido concluído</b>\nPedido: <code>#{order_id}</code>\n\nObrigado pela compra!",
        )
    except Exception:  # noqa: BLE001
        pass
    await query.answer("Pedido marcado como entregue.")
    await edit_screen(
        query,
        f"<b>Pedido #{order_id} marcado como entregue.</b>",
        _kb([_back("own:pedidos")]),
    )


@router.callback_query(F.data == "own:diag")
async def cb_diag(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    resolved = await resolve_products(config, db)
    lines = ["<b>DIAGNÓSTICO DOS PRODUTOS</b>", "━━━━━━━━━━━━━━━━━━━━", ""]
    for code, rp in resolved.items():
        label = MAIN_LABELS.get(code, rp.title)
        lines.append(
            f"<b>{label}</b>\n"
            f"R$ {format_price(rp.price)} · estoque {rp.stock_label} · "
            f"{'à venda' if rp.available else 'bloqueado'}"
            + (f" — motivo: {html.escape(rp.motivo_indisponivel)}" if not rp.available else "")
        )
        lines.append("")
    await edit_screen(query, "\n".join(lines).rstrip(), _kb([_back("own:pedidos")]))


# ---------------------------------------------------------------------------
# VIP, acessos e avisos (privacidade / comandos privados)
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "own:priv")
async def cb_priv(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    await edit_screen(
        query,
        "<b>VIP, ACESSOS E AVISOS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Acessos privados e ferramentas do dono, tudo guiado:",
        _kb([
            [_btn("Ativar VIP", "own:ask:vip_add"), _btn("Remover VIP", "own:ask:vip_remove")],
            [_btn("Ativar VIP2", "own:ask:vip2_add"), _btn("Remover VIP2", "own:ask:vip2_remove")],
            [_btn("Liberar envios Like2", "own:ask:like2")],
            [_btn("Gerar Gift Card", "own:ask:giftcard")],
            [_btn("Enviar aviso a todos (broadcast)", "own:ask:broadcast")],
            [_btn("Ligar/desligar Hublike", "own:hublike")],
            [_btn("Grupo de anúncios", "own:anuncios")],
            [_btn("Mídia do menu", "own:setmenu")],
            _back(),
        ]),
    )


@router.callback_query(F.data == "own:hublike")
async def cb_hublike(query: CallbackQuery, config: Config, db: Database, hublike_api) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    if not hublike_api.configured:
        await query.answer()
        await edit_screen(
            query,
            "<b>Hublike não configurada.</b>\n\nDefina a URL em <b>Chaves e URLs</b> primeiro.",
            _kb([_back("own:priv")]),
        )
        return
    hublike_api.enabled = not hublike_api.enabled
    await db.set_owner_setting("HUBLIKE_ENABLED", "1" if hublike_api.enabled else "0")
    await query.answer("Hublike ligada." if hublike_api.enabled else "Hublike desligada.")
    await edit_screen(
        query,
        f"<b>Hublike {'LIGADA' if hublike_api.enabled else 'DESLIGADA'}</b>\n\n"
        + ("O bot pode usar a Hublike API no /like." if hublike_api.enabled else "O bot não usa a Hublike API."),
        _kb([_back("own:priv")]),
    )


@router.callback_query(F.data == "own:anuncios")
async def cb_anuncios(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    chat_id = await db.get_owner_setting("ANNOUNCEMENT_CHAT_ID")
    await edit_screen(
        query,
        "<b>GRUPO DE ANÚNCIOS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Compras confirmadas e envios são publicados no grupo configurado.\n\n"
        f"Grupo atual: <code>{html.escape(chat_id or 'não configurado')}</code>\n\n"
        "Para trocar, envie <code>/anuncios</code> dentro do grupo novo.",
        _kb([
            [_btn("Desativar anúncios", "own:anuncios:off")],
            _back("own:priv"),
        ]),
    )


@router.callback_query(F.data == "own:anuncios:off")
async def cb_anuncios_off(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await db.set_owner_setting("ANNOUNCEMENT_CHAT_ID", "")
    await db.set_owner_setting("ANNOUNCEMENT_THREAD_ID", "")
    await query.answer("Anúncios desativados.")
    await cb_anuncios(query, config, db)


@router.callback_query(F.data == "own:setmenu")
async def cb_setmenu(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    await edit_screen(
        query,
        "<b>MÍDIA DO MENU</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Para trocar a imagem/GIF do menu, responda uma foto, GIF ou vídeo "
        "com <code>/setmenu</code> aqui no privado.",
        _kb([
            [_btn("Voltar ao banner padrão", "own:setmenu:reset")],
            _back("own:priv"),
        ]),
    )


@router.callback_query(F.data == "own:setmenu:reset")
async def cb_setmenu_reset(query: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await db.set_owner_setting("MENU_MEDIA", "")
    await query.answer("Banner padrão restaurado.")
    await cb_setmenu(query, config, db)


@router.callback_query(F.data == "own:cmds")
async def cb_cmds(query: CallbackQuery, config: Config) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    await edit_screen(
        query,
        "<b>COMANDOS ANTIGOS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Continuam funcionando, mas o caminho principal é o painel:\n\n"
        "<code>/preco 720 14,00</code> · <code>/preco 2220 14,00</code> · <code>/estoque 220 -1</code>\n"
        "<code>/setkey bottg CHAVE_SERVICO_KASANE</code>\n"
        "<code>/produtos</code> · <code>/catalogoloja</code>\n"
        "<code>/reembolsar PEDIDO</code> · <code>/concluir PEDIDO</code>\n"
        "<code>/vip</code> · <code>/vip2</code> · <code>/liberarlike2</code>\n"
        "<code>/giftcard 20</code> · <code>/anuncios</code> · <code>/setmenu</code>\n"
        "<code>/pagamentos</code> · <code>/backup</code> · <code>/liberar</code>",
        _kb([_back()]),
    )


# ---------------------------------------------------------------------------
# Etapa "envie o valor" (guiado)
# ---------------------------------------------------------------------------
ASK_TEXTS: dict[str, tuple[str, str]] = {
    "desconto": ("Desconto de revenda — só likes", "Percentual de desconto do revendedor SOMENTE nos likes 220/500/720/2220 (0 a 80). Passe, diamantes, presentes, VIP e aluguel são preço normal.\nEnvie o novo percentual. Exemplo: <code>20</code>"),
    "margem": ("Margem dos presentes", "Margem sobre o custo dos presentes (0 a 500).\nEnvie o novo percentual. Exemplo: <code>30</code>"),
    "vip_add": ("Ativar VIP", "Envie o <b>ID do Telegram</b> e os <b>dias</b>.\nExemplo: <code>123456789 30</code> (0 dias = permanente)"),
    "vip_remove": ("Remover VIP", "Envie o <b>ID do Telegram</b> que perde o VIP."),
    "vip2_add": ("Ativar VIP2", "Envie o <b>ID do Telegram</b> e os <b>dias</b>.\nExemplo: <code>123456789 30</code> (0 dias = permanente)"),
    "vip2_remove": ("Remover VIP2", "Envie o <b>ID do Telegram</b> que perde o VIP2."),
    "like2": ("Liberar envios Like2", "Envie o <b>ID do Telegram</b> e a <b>quantidade</b> de envios.\nExemplo: <code>123456789 5</code>"),
    "giftcard": ("Gerar Gift Card", "Envie o <b>valor</b> do Gift Card. Exemplo: <code>20</code>\nPara vários usos: <code>20 5</code>"),
    "broadcast": ("Aviso a todos", "Envie a mensagem que será disparada para todos os usuários do bot."),
}


@router.callback_query(F.data.startswith("own:ask:"))
async def cb_ask(
    query: CallbackQuery, state: FSMContext, config: Config, db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    if not _is_owner(query.from_user.id, config):
        return await _deny(query)
    await query.answer()
    action = query.data[len("own:ask:"):]
    title = ""
    prompt = ""
    back = "own:home"
    if action.startswith(("price:", "stock:")) and action.split(":", 1)[1] == "likes2k":
        await edit_screen(
            query,
            "<b>2000 Likes avulso foi removido da venda.</b>\n\n"
            "Nada foi alterado. Preços atuais em Auto Like 720/2220.",
            _kb([_back("own:precos")]),
        )
        return
    if action.startswith("price:"):
        code = action.split(":", 1)[1]
        rp = await resolve_product(config, db, code)
        title = MAIN_LABELS.get(code, code)
        prompt = (
            f"Preço atual: <b>R$ {format_price(rp.price) if rp else '—'}</b>\n\n"
            "Envie o novo preço. Exemplo: <code>14,00</code>"
        )
        back = f"own:p:{code}"
    elif action.startswith("dima:"):
        qty = action.split(":", 1)[1]
        rp = await resolve_product(config, db, f"dima_{qty}")
        title = f"{int(qty):,} diamantes".replace(",", ".")
        prompt = (
            f"Preço atual: <b>{'R$ ' + format_price(rp.price) if rp and rp.price > 0 else 'padrão da loja'}</b>\n\n"
            "Envie o novo preço. Exemplo: <code>25,00</code>"
        )
        back = f"own:dima:{qty}"
    elif action.startswith("loja:"):
        ref = action.split(":", 1)[1]
        product = await _loja_product(kasane_produtos, query.from_user.id, ref)
        if not product:
            await edit_screen(query, "Produto não encontrado.", _kb([_back("own:precos:loja")]))
            return
        cents = await price_cents_for(db, product, 0)
        title = product.nome
        prompt = (
            f"Preço de venda atual: <b>{'R$ ' + format_price(cents / 100) if cents else 'fora de venda'}</b>\n\n"
            "Envie o novo preço de venda. Exemplo: <code>9,90</code>"
        )
        back = f"own:lp:{ref}"
    elif action.startswith("key:"):
        alias = action.split(":", 1)[1]
        if alias == "mp":
            await edit_screen(
                query,
                "<b>Token Pix (Mercado Pago)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Por segurança o token <b>não é salvo no banco/painel</b>.\n\n"
                "Defina <code>MERCADOPAGO_ACCESS_TOKEN</code> nas variáveis "
                "de ambiente do servidor e reinicie o bot. Se existir "
                "valor antigo no banco, a variável do servidor vence.",
                _kb([_back("own:key:mp")]),
            )
            return
        setting, label, help_text, _is_url = KEYS[alias]
        current = await db.get_owner_setting(setting) or ""
        title = label
        prompt = (
            f"{help_text}\n\n"
            f"Valor atual: <b>{_mask(current)}</b>\n\n"
            "Envie o novo valor em uma única mensagem. "
            "Sua mensagem é apagada e a confirmação mostra só a máscara."
        )
        back = f"own:key:{alias}"
    elif action.startswith("stock:"):
        code = action.split(":", 1)[1]
        rp = await resolve_product(config, db, code)
        title = MAIN_LABELS.get(code, code)
        prompt = (
            f"Estoque atual: <b>{rp.stock_label if rp else '?'}</b>\n\n"
            "Envie o novo estoque (<code>-1</code> ilimitado, <code>0</code> fora de venda)."
        )
        back = f"own:stock:{code}"
    elif action in ASK_TEXTS:
        title, prompt = ASK_TEXTS[action]
        back = "own:priv" if action not in {"desconto", "margem"} else "own:precos"
    else:
        return
    await state.set_state(OwnerPanel.waiting_value)
    await state.update_data(own_action=action)
    await edit_screen(
        query,
        f"<b>{html.escape(title)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{prompt}",
        _kb([[_btn("Cancelar", "own:home")], _back(back)]),
    )


async def _apply_key_live(alias: str, value: str, services: dict) -> None:
    """Aplica a chave/URL na hora, sem reiniciar o bot."""
    if alias == "ffhub" and services.get("ffhub_shop"):
        services["ffhub_shop"]._key = value
    elif alias == "autosystem" and services.get("autosystem_likes_api"):
        services["autosystem_likes_api"]._key = value
    elif alias == "passe" and services.get("passe"):
        services["passe"]._key = value
    elif alias == "likes" and services.get("likes_api"):
        services["likes_api"]._key = value
    elif alias == "ia" and services.get("support_ai"):
        services["support_ai"]._key = value
    elif alias == "hublike_url" and services.get("hublike_api"):
        services["hublike_api"].base_url = value
    elif alias == "hublike_key" and services.get("hublike_api"):
        services["hublike_api"].api_key = value
    elif alias in {"ls_usuario", "ls_senha"} and services.get("scarpe720"):
        # Scarpe 720 na hora: preenchido usa a conta do dono,
        # limpo volta pra kasane, sem reiniciar.
        if alias == "ls_usuario":
            services["scarpe720"].set_usuario(value)
        else:
            services["scarpe720"].set_senha(value)
    elif alias in {"bottg", "kasane_url"}:
        # Loja + etapas 720/2220: todos os clientes kasane na hora.
        for name in ("kasane_produtos", "reserva_kasane", "kasane_etapas"):
            api = services.get(name)
            if not api:
                continue
            if alias == "bottg":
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


@router.message(OwnerPanel.waiting_value, F.chat.type == "private", F.text.regexp(r"^(?!/).+"))
async def receive_value(
    message: Message,
    state: FSMContext,
    config: Config,
    db: Database,
    bot: Bot,
    kasane_produtos: KasaneProductsApi,
    likes_api=None,
    autosystem_likes_api=None,
    ffhub_shop=None,
    reserva_kasane=None,
    kasane_etapas=None,
    scarpe720=None,
    passe=None,
    gateway=None,
    support_ai=None,
    hublike_api=None,
) -> None:
    if not message.from_user or not _is_owner(message.from_user.id, config):
        return
    data = await state.get_data()
    action = str(data.get("own_action") or "")
    raw = (message.text or "").strip()
    services = {
        "likes_api": likes_api,
        "autosystem_likes_api": autosystem_likes_api,
        "ffhub_shop": ffhub_shop,
        "reserva_kasane": reserva_kasane,
        "kasane_etapas": kasane_etapas,
        "scarpe720": scarpe720,
        "passe": passe,
        "gateway": gateway,
        "support_ai": support_ai,
        "hublike_api": hublike_api,
        "kasane_produtos": kasane_produtos,
    }

    async def done(text: str, back: str = "own:home") -> None:
        await state.clear()
        await message.answer(text, reply_markup=_kb([_back(back, "‹ Voltar ao painel")]))

    async def retry(text: str) -> None:
        await message.reply(text + "\nEnvie de novo ou toque em Cancelar no painel.")

    # ----- preços -----
    if action.startswith(("price:", "stock:")) and action.split(":", 1)[1] == "likes2k":
        return await done(
            "<b>2000 Likes avulso foi removido da venda.</b>\n\n"
            "Nada foi alterado. Preços atuais em Auto Like 720/2220.",
            "own:precos",
        )
    if action.startswith("price:"):
        code = action.split(":", 1)[1]
        value = _parse_price(raw)
        if value is None:
            return await retry("Preço inválido. Exemplo: <code>14,00</code>")
        old_rp = await resolve_product(config, db, code)
        old = old_rp.price if old_rp else Decimal("0")
        await db.set_price(code, f"{value:.2f}")
        logger.info("PAINEL preço | user=%s produto=%s %s->%s", message.from_user.id, code, old, value)
        return await done(
            f"<b>Preço salvo — {MAIN_LABELS.get(code, code)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Antigo: <b>R$ {format_price(old)}</b>\n"
            f"Novo: <b>R$ {format_price(value)}</b>\n\n"
            "Já vale para os clientes.",
            "own:precos",
        )
    if action.startswith("dima:"):
        qty = int(action.split(":", 1)[1])
        value = _parse_price(raw)
        if value is None:
            return await retry("Preço inválido. Exemplo: <code>25,00</code>")
        old_rp = await resolve_product(config, db, f"dima_{qty}")
        old = old_rp.price if old_rp else Decimal("0")
        await set_dima_price(db, qty, value)
        return await done(
            f"<b>Preço salvo — {qty:,} diamantes</b>\n".replace(",", ".")
            + "━━━━━━━━━━━━━━━━━━━━\n"
            f"Antigo: <b>R$ {format_price(old)}</b>\n"
            f"Novo: <b>R$ {format_price(value)}</b>\n\n"
            "Vale na Loja de produtos e em qualquer outra tela.",
            "own:precos:dima",
        )
    if action.startswith("loja:"):
        ref = action.split(":", 1)[1]
        value = _parse_price(raw)
        if value is None:
            return await retry("Preço inválido. Exemplo: <code>9,90</code>")
        product = await _loja_product(kasane_produtos, message.from_user.id, ref)
        if not product:
            await state.clear()
            return await done("Produto não encontrado no catálogo atual.", "own:precos:loja")
        old_cents = await price_cents_for(db, product, 0)
        if product.tipo == "dima" and product.quantidade:
            await set_dima_price(db, int(product.quantidade), value)
        else:
            await db.set_owner_setting(f"{PRICE_PREFIX}{product.chave}", f"{value:.2f}")
        warn = ""
        if product.custo_centavos and int(value * 100) < product.custo_centavos:
            warn = f"\nAtenção: abaixo do custo (R$ {format_price(product.custo_centavos / 100)})."
        return await done(
            f"<b>Preço salvo — {html.escape(product.nome)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Antigo: <b>{'R$ ' + format_price(old_cents / 100) if old_cents else 'fora de venda'}</b>\n"
            f"Novo: <b>R$ {format_price(value)}</b>{warn}",
            f"own:loja:{product.tipo}:0",
        )
    if action in {"desconto", "margem"}:
        try:
            value = Decimal(raw.replace("%", "").replace(",", "."))
        except (InvalidOperation, ValueError):
            return await retry("Percentual inválido. Exemplo: <code>20</code>")
        limit = Decimal("80") if action == "desconto" else Decimal("500")
        if value < 0 or value > limit:
            return await retry(f"Use entre 0 e {limit}%.")
        setting = "RESELLER_DISCOUNT_PERCENT" if action == "desconto" else "GIFT_MARKUP_PERCENT"
        old = await db.get_owner_setting(setting) or ("20" if action == "desconto" else "30")
        await db.set_owner_setting(setting, str(value.quantize(Decimal("0.01"))))
        label = "Desconto de revenda (só likes)" if action == "desconto" else "Margem dos presentes"
        return await done(
            f"<b>{label} salvo</b>\nAntigo: <b>{old}%</b>\nNovo: <b>{value}%</b>",
            "own:precos",
        )

    # ----- chaves e URLs -----
    if action.startswith("key:"):
        alias = action.split(":", 1)[1]
        if alias not in KEYS:
            await state.clear()
            return
        setting, label, _help, is_url = KEYS[alias]
        if alias == "mp":
            try:
                await message.delete()
            except Exception:  # noqa: BLE001
                pass
            return await done(
                "<b>Token do Mercado Pago não é salvo no banco.</b>\n\n"
                "Defina <code>MERCADOPAGO_ACCESS_TOKEN</code> nas variáveis "
                "de ambiente do servidor e reinicie. Sua mensagem com o "
                "valor foi apagada e nada foi salvo nem aplicado.",
                "own:chaves",
            )
        # Senha do Like System pode ter espaço: vale a mensagem inteira.
        # "-" limpa o campo (Scarpe volta pra kasane).
        if alias in {"ls_usuario", "ls_senha"} and raw == "-":
            value = ""
        elif alias == "ls_senha":
            value = raw
        else:
            value = raw.split()[0] if raw else ""
        if alias in {"ls_usuario", "ls_senha"} and raw == "-":
            pass
        elif not value or (is_url and not value.startswith(("http://", "https://"))):
            return await retry("Valor inválido." + (" Envie a URL completa, começando com https://" if is_url else ""))
        old = await db.get_owner_setting(setting) or ""
        await db.set_owner_setting(setting, value)
        await _apply_key_live(alias, value, services)
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass
        logger.info("PAINEL chave | user=%s alias=%s", message.from_user.id, alias)
        return await done(
            f"<b>{label} atualizado</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Antigo: <b>{_mask(old)}</b>\n"
            f"Novo: <b>{_mask(value)}</b>\n\n"
            "Aplicado na hora, sem reiniciar. Sua mensagem com o valor "
            "foi apagada.",
            "own:chaves",
        )

    # ----- estoque -----
    if action.startswith("stock:"):
        code = action.split(":", 1)[1]
        try:
            value = int(raw.replace(" ", ""))
        except ValueError:
            return await retry("Estoque inválido. Use <code>-1</code> (ilimitado) ou um número.")
        if value < -1:
            return await retry("Use -1 para ilimitado ou 0 para fora de venda.")
        old_rp = await resolve_product(config, db, code)
        await db.set_stock(code, value)
        new_rp = await resolve_product(config, db, code)
        return await done(
            f"<b>Estoque salvo — {MAIN_LABELS.get(code, code)}</b>\n"
            f"Antigo: <b>{old_rp.stock_label if old_rp else '?'}</b>\n"
            f"Novo: <b>{new_rp.stock_label if new_rp else value}</b>",
            "own:estoque",
        )

    # ----- VIP / VIP2 / Like2 -----
    if action in {"vip_add", "vip2_add", "like2"}:
        parts = raw.split()
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].lstrip("-").isdigit():
            return await retry("Formato: <code>ID_DO_TELEGRAM NUMERO</code>. Exemplo: <code>123456789 30</code>")
        target, number = int(parts[0]), int(parts[1])
        if action == "like2":
            if number <= 0:
                return await retry("Quantidade precisa ser maior que zero.")
            total = await db.add_like2_credits(target, number, message.from_user.id)
            return await done(
                f"<b>Envios Like2 liberados</b>\nCliente: <code>{target}</code>\n"
                f"Liberados agora: <b>{number}</b> · Total disponível: <b>{total}</b>",
                "own:priv",
            )
        if number < 0 or number > 3650:
            return await retry("Use de 0 a 3650 dias (0 = permanente).")
        if action == "vip_add":
            vip = await db.set_vip(target, number, message.from_user.id)
            label = "VIP"
        else:
            vip = await db.set_vip2(target, number, message.from_user.id)
            label = "VIP2"
        expires = int(vip.get("expires_at") or 0)
        validity = "permanente" if not expires else f"até {expires}"
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            if expires:
                validity = "até " + datetime.fromtimestamp(
                    expires, ZoneInfo("America/Sao_Paulo")
                ).strftime("%d/%m/%Y %H:%M")
            await bot.send_message(
                target,
                f"<b>Seu {label} foi ativado!</b>\nValidade: <b>{validity}</b>",
            )
        except Exception:  # noqa: BLE001
            pass
        return await done(
            f"<b>{label} ativado</b>\nCliente: <code>{target}</code>\nValidade: <b>{validity}</b>",
            "own:priv",
        )
    if action in {"vip_remove", "vip2_remove"}:
        if not raw.isdigit():
            return await retry("Envie só o ID do Telegram (números).")
        target = int(raw)
        removed = (
            await db.remove_vip(target)
            if action == "vip_remove"
            else await db.remove_vip2(target)
        )
        label = "VIP" if action == "vip_remove" else "VIP2"
        return await done(
            f"<b>{label} {'removido' if removed else 'não encontrado'}</b>\nCliente: <code>{target}</code>",
            "own:priv",
        )

    # ----- Gift Card -----
    if action == "giftcard":
        parts = raw.split()
        value = _parse_price(parts[0]) if parts else None
        if value is None:
            return await retry("Valor inválido. Exemplo: <code>20</code> ou <code>20 5</code>")
        max_uses = 1
        if len(parts) >= 2:
            try:
                max_uses = int(parts[1])
            except ValueError:
                return await retry("Usos inválidos. Exemplo: <code>20 5</code>")
            if not 1 <= max_uses <= 1000:
                return await retry("Use entre 1 e 1000 usos.")
        alphabet = string.ascii_uppercase + string.digits
        code = ""
        for _ in range(20):
            code = (
                "AURORA-"
                + "".join(secrets.choice(alphabet) for _ in range(4))
                + "-"
                + "".join(secrets.choice(alphabet) for _ in range(4))
            )
            if not await db.get_gift_card(code):
                break
        await db.create_gift_card(
            code, int((value * 100).to_integral_value()),
            message.from_user.id, max_uses=max_uses,
        )
        return await done(
            "<b>Gift Card gerado</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Código: <code>{code}</code>\n"
            f"Valor: <b>R$ {format_price(value)}</b> · Usos: <b>{max_uses}</b>\n\n"
            f"O cliente resgata com <code>/resgatar {code}</code> "
            "ou pelo botão Resgatar Gift Card.",
            "own:priv",
        )

    # ----- Broadcast -----
    if action == "broadcast":
        await state.clear()
        user_ids = await db.all_user_ids()
        status = await message.answer(f"Enviando para {len(user_ids)} usuários...")
        sent = failed = 0
        for uid in user_ids:
            try:
                await bot.send_message(int(uid), raw)
                sent += 1
            except Exception:  # noqa: BLE001
                failed += 1
            await asyncio.sleep(0.05)
        await status.edit_text(
            f"<b>Aviso enviado</b>\nReceberam: <b>{sent}</b> · Falhas: <b>{failed}</b>",
            reply_markup=_kb([_back("own:priv", "‹ Voltar ao painel")]),
        )
        return

    await state.clear()
