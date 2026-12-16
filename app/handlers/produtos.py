"""Loja de produtos (kasane): diamantes, passe, ninja, itens e pacotes.

Compra só com saldo do bot: confirmação -> débito uma vez -> execução na
kasane com chave de idempotência estável -> comprovante ou devolução.
Custo/fornecedor nunca aparecem para o cliente. Token nunca é guardado:
a mensagem do cliente é apagada e o pedido guarda só o destino mascarado.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import unicodedata
from decimal import Decimal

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

from app.config import Config
from app.database import Database
from app.keyboards.inline import back_home
from app.ob56 import AVISO_OB56, eh_produto_loja_like, likes_desligados
from app.produtos_loja import (
    PRODUCT_CODE,
    executar_compra,
    mask_destino,
    price_cents_for,
    valid_destino_id,
    valid_destino_token,
)
from app.services.kasane_products import (
    KasaneProduct,
    KasaneProductsApi,
    KasaneUnavailable,
)
from app.ui import edit_screen
from app.utils import format_price

logger = logging.getLogger(__name__)
router = Router(name="produtos")

PAGE_SIZE = 8
CATEGORY_LABELS = {
    "dima": "Diamantes",
    "passe": "Passe de Elite",
    "ninja": "Pacote Ninja",
    "item": "Itens da loja",
    "pacote": "Pacotes aleatórios",
}
UNAVAILABLE_TEXT = (
    "<b>Produtos temporariamente indisponíveis.</b>\n\n"
    "Não consegui carregar a loja agora. Tente novamente em alguns minutos."
)
# Trava por usuário na confirmação: toque duplo não cria dois pedidos.
_confirm_locks: dict[int, asyncio.Lock] = {}


class ProdutoFlow(StatesGroup):
    waiting_destino = State()
    waiting_search = State()
    confirming = State()


async def _ack(query: CallbackQuery, text: str | None = None) -> None:
    try:
        await query.answer(text)
    except Exception:  # noqa: BLE001
        pass


def _brl(cents: int) -> str:
    return format_price(Decimal(int(cents)) / Decimal(100))


def _cat_ref(name: str) -> str:
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


def _norm(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


async def _catalog_or_none(
    target: Message | CallbackQuery,
    api: KasaneProductsApi,
    *,
    force: bool = False,
) -> list[KasaneProduct] | None:
    try:
        return await api.catalog(f"tg-{target.from_user.id}", force=force)
    except KasaneUnavailable:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Tentar de novo", callback_data="kp:menu")],
                [InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home")],
            ]
        )
        if isinstance(target, CallbackQuery):
            await edit_screen(target, UNAVAILABLE_TEXT, markup)
        else:
            await target.answer(UNAVAILABLE_TEXT, reply_markup=markup)
        return None


def _menu_markup() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text=CATEGORY_LABELS["dima"], callback_data="kp:cat:dima"),
        InlineKeyboardButton(text=CATEGORY_LABELS["passe"], callback_data="kp:cat:passe"),
    )
    kb.row(
        InlineKeyboardButton(text=CATEGORY_LABELS["ninja"], callback_data="kp:cat:ninja"),
        InlineKeyboardButton(text=CATEGORY_LABELS["item"], callback_data="kp:cat:item"),
    )
    kb.row(
        InlineKeyboardButton(text=CATEGORY_LABELS["pacote"], callback_data="kp:cat:pacote"),
        InlineKeyboardButton(text="Buscar item", callback_data="kp:search"),
    )
    kb.row(InlineKeyboardButton(text="Atualizar", callback_data="kp:refresh"))
    kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data="menu:products"))
    return kb.as_markup()


MENU_TEXT = (
    "<b>DIAMANTES E ITENS</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "<b>Diamantes</b> — recarga pelo token da conta\n"
    "<b>Passe de Elite</b> — por ID ou token\n"
    "<b>Pacote Ninja</b> — por ID ou token\n"
    "<b>Itens da loja</b> — skins e itens por ID ou token\n"
    "<b>Pacotes aleatórios</b> — por ID ou token\n\n"
    "O preço aparece no botão de cada produto. Pagamento com o "
    "<b>saldo do bot</b> — você confirma produto, valor e saldo "
    "antes de qualquer débito.\n\nEscolha uma categoria:"
)


@router.callback_query(F.data.in_({"kp:menu", "kp:refresh"}))
async def cb_menu(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await _ack(query)
    await state.clear()
    products = await _catalog_or_none(
        query, kasane_produtos, force=query.data == "kp:refresh"
    )
    if products is None:
        return
    balance = await db.get_balance_cents(query.from_user.id)
    await edit_screen(
        query,
        MENU_TEXT + f"\n\nSeu saldo: <b>R$ {_brl(balance)}</b>",
        _menu_markup(),
    )


@router.message(Command("loja"), F.chat.type == "private")
async def cmd_loja(
    message: Message,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await state.clear()
    products = await _catalog_or_none(message, kasane_produtos)
    if products is None:
        return
    balance = await db.get_balance_cents(message.from_user.id)
    await message.answer(
        MENU_TEXT + f"\n\nSeu saldo: <b>R$ {_brl(balance)}</b>",
        reply_markup=_menu_markup(),
    )


async def _priced(
    db: Database, products: list[KasaneProduct], user_id: int
) -> list[tuple[KasaneProduct, int]]:
    out = []
    for product in products:
        cents = await price_cents_for(db, product, user_id)
        if cents:
            out.append((product, cents))
    return out


def _product_rows(
    priced: list[tuple[KasaneProduct, int]],
) -> list[list[InlineKeyboardButton]]:
    rows = []
    for product, cents in priced:
        label = product.nome
        if product.tipo == "dima" and product.quantidade:
            label = f"{product.quantidade:,}".replace(",", ".") + " diamantes"
        text = f"{label} • R$ {_brl(cents)}"
        rows.append(
            [InlineKeyboardButton(text=text[:60], callback_data=f"kp:p:{product.ref}")]
        )
    return rows


async def _show_list(
    query: CallbackQuery,
    db: Database,
    *,
    title: str,
    products: list[KasaneProduct],
    page: int,
    page_callback: str,
    back_callback: str,
    empty_text: str,
) -> None:
    priced = await _priced(db, products, query.from_user.id)
    if not priced:
        await edit_screen(
            query,
            f"{title}\n\n{empty_text}",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="‹ Voltar", callback_data=back_callback)]
                ]
            ),
        )
        return
    pages = max(1, (len(priced) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = priced[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    for row in _product_rows(chunk):
        kb.row(*row)
    nav = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(text="‹ Anterior", callback_data=f"{page_callback}:{page - 1}")
        )
    if page < pages - 1:
        nav.append(
            InlineKeyboardButton(text="Próxima ›", callback_data=f"{page_callback}:{page + 1}")
        )
    if nav:
        kb.row(*nav)
    kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data=back_callback))
    await edit_screen(
        query,
        f"{title}\n━━━━━━━━━━━━━━━━━━━━\n"
        f"Página {page + 1}/{pages}. Toque no produto para comprar com saldo:",
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("kp:cat:"))
async def cb_category(
    query: CallbackQuery,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await _ack(query)
    parts = query.data.split(":")
    tipo = parts[2] if len(parts) > 2 else ""
    if tipo not in CATEGORY_LABELS:
        return
    products = await _catalog_or_none(query, kasane_produtos)
    if products is None:
        return
    of_tipo = [p for p in products if p.tipo == tipo]
    if tipo == "item":
        # Itens: primeiro as categorias da loja.
        categories: list[str] = []
        for product in of_tipo:
            name = product.categoria or "Outros"
            if name not in categories:
                categories.append(name)
        priced = await _priced(db, of_tipo, query.from_user.id)
        visible = {p.categoria or "Outros" for p, _ in priced}
        categories = [c for c in categories if c in visible]
        if not categories:
            await edit_screen(
                query,
                f"{CATEGORY_LABELS[tipo]}\n\nNenhum item disponível no momento.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu")]
                    ]
                ),
            )
            return
        kb = InlineKeyboardBuilder()
        for name in categories:
            count = sum(1 for p, _ in priced if (p.categoria or "Outros") == name)
            kb.row(
                InlineKeyboardButton(
                    text=f"{name} ({count})"[:60],
                    callback_data=f"kp:icat:{_cat_ref(name)}:0",
                )
            )
        kb.row(
            InlineKeyboardButton(text="Buscar por nome", callback_data="kp:search")
        )
        kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu"))
        await edit_screen(
            query,
            f"{CATEGORY_LABELS[tipo]}\n━━━━━━━━━━━━━━━━━━━━\nEscolha uma categoria:",
            kb.as_markup(),
        )
        return
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    await _show_list(
        query,
        db,
        title=f"<b>{CATEGORY_LABELS[tipo].upper()}</b>",
        products=of_tipo,
        page=page,
        page_callback=f"kp:cat:{tipo}",
        back_callback="kp:menu",
        empty_text="Nenhum produto disponível no momento. Tente novamente mais tarde.",
    )


@router.callback_query(F.data.startswith("kp:icat:"))
async def cb_item_category(
    query: CallbackQuery,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await _ack(query)
    parts = query.data.split(":")
    if len(parts) != 4:
        return
    ref, page_raw = parts[2], parts[3]
    products = await _catalog_or_none(query, kasane_produtos)
    if products is None:
        return
    items = [p for p in products if p.tipo == "item"]
    category = next(
        (p.categoria or "Outros" for p in items if _cat_ref(p.categoria or "Outros") == ref),
        None,
    )
    if category is None:
        await edit_screen(query, UNAVAILABLE_TEXT, _menu_markup())
        return
    await _show_list(
        query,
        db,
        title=f"<b>{html.escape(category.upper())}</b>",
        products=[p for p in items if (p.categoria or "Outros") == category],
        page=int(page_raw) if page_raw.isdigit() else 0,
        page_callback=f"kp:icat:{ref}",
        back_callback="kp:cat:item",
        empty_text="Nenhum item disponível nesta categoria agora.",
    )


@router.callback_query(F.data == "kp:search")
async def cb_search(query: CallbackQuery, state: FSMContext) -> None:
    await _ack(query)
    await state.set_state(ProdutoFlow.waiting_search)
    await edit_screen(
        query,
        "<b>BUSCAR ITEM</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Digite parte do nome do item que você procura.\n"
        "Exemplo: <code>barbinha</code>",
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Cancelar", callback_data="kp:menu")]
            ]
        ),
    )


@router.message(ProdutoFlow.waiting_search, F.chat.type == "private", F.text.regexp(r"^(?!/).+"))
async def search_receive(
    message: Message,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    term = _norm((message.text or "").strip())
    if len(term) < 2:
        await message.answer("Digite pelo menos 2 letras do nome do item.")
        return
    products = await _catalog_or_none(message, kasane_produtos)
    if products is None:
        await state.clear()
        return
    found = [p for p in products if term in _norm(p.nome)]
    await state.clear()
    await state.update_data(search_term=term)
    priced = await _priced(db, found, message.from_user.id)
    if not priced:
        await message.answer(
            "<b>Nada encontrado.</b>\n\n"
            "Confira o nome ou navegue pelas categorias.",
            reply_markup=_menu_markup(),
        )
        return
    kb = InlineKeyboardBuilder()
    for row in _product_rows(priced[:PAGE_SIZE]):
        kb.row(*row)
    if len(priced) > PAGE_SIZE:
        kb.row(InlineKeyboardButton(text="Próxima ›", callback_data="kp:sr:1"))
    kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu"))
    await message.answer(
        f"<b>RESULTADOS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"{len(priced)} produto(s) encontrado(s). Toque para comprar:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("kp:sr:"))
async def cb_search_page(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await _ack(query)
    data = await state.get_data()
    term = str(data.get("search_term") or "")
    page_raw = query.data.split(":")[-1]
    products = await _catalog_or_none(query, kasane_produtos)
    if products is None:
        return
    found = [p for p in products if term and term in _norm(p.nome)]
    await _show_list(
        query,
        db,
        title="<b>RESULTADOS</b>",
        products=found,
        page=int(page_raw) if page_raw.isdigit() else 0,
        page_callback="kp:sr",
        back_callback="kp:menu",
        empty_text="Nada encontrado.",
    )


@router.callback_query(F.data.startswith("kp:p:"))
async def cb_product(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    await _ack(query)
    ref = query.data.split(":", 2)[2]
    products = await _catalog_or_none(query, kasane_produtos)
    if products is None:
        return
    product = next((p for p in products if p.ref == ref), None)
    cents = await price_cents_for(db, product, query.from_user.id) if product else None
    if not product or not cents:
        await edit_screen(
            query,
            "<b>Produto indisponível.</b>\n\nEle saiu de venda ou mudou de preço. "
            "Volte e escolha outro.",
            _menu_markup(),
        )
        return
    await state.clear()
    await state.update_data(produto_ref=product.ref)
    balance = await db.get_balance_cents(query.from_user.id)
    if product.tipo == "dima":
        destino_text = ("A recarga é feita com o <b>token</b> da sua conta. "
            "Na próxima tela você envia o token; ele é usado só nesta "
            "compra, não fica guardado e a mensagem é apagada.")
        buttons = [
            [InlineKeyboardButton(text="Informar token", callback_data="kp:dest:token")]
        ]
    else:
        destino_text = ("Entrega por <b>ID</b> (só números, mais simples) ou "
            "por <b>token</b> da conta. Você escolhe na próxima tela e "
            "confirma tudo antes do débito.")
        buttons = [
            [
                InlineKeyboardButton(text="Informar ID", callback_data="kp:dest:id"),
                InlineKeyboardButton(text="Informar token", callback_data="kp:dest:token"),
            ]
        ]
    buttons.append([InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu")])
    extra = ""
    if product.categoria:
        extra = f"\nCategoria: <b>{html.escape(product.categoria)}</b>"
    await edit_screen(
        query,
        f"{CATEGORY_LABELS[product.tipo]}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{html.escape(product.nome)}</b>{extra}\n"
        f"Valor: <b>R$ {_brl(cents)}</b>\n"
        f"Seu saldo: <b>R$ {_brl(balance)}</b>\n\n"
        f"{destino_text}",
        InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("kp:dest:"))
async def cb_destino(query: CallbackQuery, state: FSMContext) -> None:
    await _ack(query)
    tipo_destino = query.data.split(":")[-1]
    if tipo_destino not in {"id", "token"}:
        return
    data = await state.get_data()
    if not data.get("produto_ref"):
        await edit_screen(query, UNAVAILABLE_TEXT, _menu_markup())
        return
    await state.set_state(ProdutoFlow.waiting_destino)
    await state.update_data(tipo_destino=tipo_destino)
    if tipo_destino == "id":
        text = (
            "<b>INFORMAR ID</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Envie o <b>ID do Free Fire</b> da conta que vai receber o produto.\n"
            "Somente números, em uma única mensagem."
        )
    else:
        text = (
            "<b>INFORMAR TOKEN</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Envie o <b>token</b> da conta que vai receber o produto, "
            "em uma única mensagem e sem espaços.\n\n"
            "O token é usado só nesta compra, não fica guardado e a sua "
            "mensagem é apagada."
        )
    await edit_screen(
        query,
        text,
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Cancelar", callback_data="kp:menu")]
            ]
        ),
    )


async def _show_confirmation(
    message: Message,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
    destino: str,
) -> None:
    data = await state.get_data()
    tipo_destino = str(data.get("tipo_destino") or "")
    products = await _catalog_or_none(message, kasane_produtos)
    if products is None:
        await state.clear()
        return
    product = next(
        (p for p in products if p.ref == data.get("produto_ref")), None
    )
    cents = (
        await price_cents_for(db, product, message.from_user.id) if product else None
    )
    if not product or not cents:
        await state.clear()
        await message.answer(
            "<b>Produto indisponível.</b>\n\nEle saiu de venda ou mudou. "
            "Escolha outro na loja.",
            reply_markup=_menu_markup(),
        )
        return
    balance = await db.get_balance_cents(message.from_user.id)
    await state.set_state(ProdutoFlow.confirming)
    await state.update_data(
        destino=destino,
        preco_centavos=cents,
        order_id=None,
    )
    destino_label = "ID" if tipo_destino == "id" else "Token"
    destino_txt = html.escape(mask_destino(destino, tipo_destino))
    buttons = [
        [InlineKeyboardButton(text="Confirmar compra", callback_data="kp:confirm")]
    ]
    if balance < cents:
        buttons.append(
            [InlineKeyboardButton(text="Adicionar saldo (PIX)", callback_data="shop:balance")]
        )
    buttons.append([InlineKeyboardButton(text="Cancelar", callback_data="kp:menu")])
    saldo_line = f"Seu saldo: <b>R$ {_brl(balance)}</b>"
    if balance < cents:
        saldo_line += (
            f"\n<b>Saldo insuficiente.</b> Faltam "
            f"<b>R$ {_brl(cents - balance)}</b> — adicione saldo para concluir."
        )
    await message.answer(
        "<b>CONFIRMAR COMPRA</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Produto: <b>{html.escape(product.nome)}</b>\n"
        f"{destino_label}: <code>{destino_txt}</code>\n"
        f"Valor: <b>R$ {_brl(cents)}</b>\n"
        f"{saldo_line}\n\n"
        "Confira o destino: a entrega é feita para a conta informada.\n"
        "Ao confirmar, o valor é debitado do seu saldo.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.message(ProdutoFlow.waiting_destino, F.chat.type == "private", F.text.regexp(r"^(?!/).+"))
async def destino_receive(
    message: Message,
    state: FSMContext,
    db: Database,
    kasane_produtos: KasaneProductsApi,
) -> None:
    data = await state.get_data()
    tipo_destino = str(data.get("tipo_destino") or "")
    destino = (message.text or "").strip()
    if tipo_destino == "token":
        # Apaga já: token não fica na conversa.
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass
        if not valid_destino_token(destino):
            await message.answer(
                "<b>Token inválido.</b>\n"
                "Envie somente o token, sem espaços, em uma única mensagem."
            )
            return
    elif tipo_destino == "id":
        if not valid_destino_id(destino):
            await message.answer(
                "<b>ID inválido.</b>\n"
                "Envie somente os números do ID do Free Fire."
            )
            return
    else:
        await state.clear()
        return
    await _show_confirmation(message, state, db, kasane_produtos, destino)


@router.callback_query(F.data == "kp:confirm")
async def cb_confirm(
    query: CallbackQuery,
    state: FSMContext,
    db: Database,
    config: Config,
    bot: Bot,
    kasane_produtos: KasaneProductsApi,
) -> None:
    user_id = query.from_user.id
    lock = _confirm_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        data = await state.get_data()
        if data.get("order_id"):
            await _ack(query, f"Pedido #{data['order_id']} já está processando.")
            return
        destino = str(data.get("destino") or "")
        tipo_destino = str(data.get("tipo_destino") or "")
        if not destino or tipo_destino not in {"id", "token"}:
            await _ack(query)
            await edit_screen(query, UNAVAILABLE_TEXT, _menu_markup())
            return

        products = await _catalog_or_none(query, kasane_produtos)
        if products is None:
            await _ack(query)
            return
        product = next(
            (p for p in products if p.ref == data.get("produto_ref")), None
        )
        if (
            product
            and likes_desligados()
            and eh_produto_loja_like(product.tipo, product.chave, product.nome)
        ):
            # Trava OB56: só produto de likes da loja trava (hoje não
            # existe). Diamantes/passe/presentes seguem vendendo.
            # Nada debitado, nenhum pedido criado.
            await _ack(query)
            await state.clear()
            await edit_screen(query, AVISO_OB56, _menu_markup())
            return
        cents = await price_cents_for(db, product, user_id) if product else None
        if not product or not cents:
            await _ack(query)
            await state.clear()
            await edit_screen(
                query,
                "<b>Produto indisponível.</b>\n\nNada foi cobrado. "
                "Escolha outro na loja.",
                _menu_markup(),
            )
            return
        if cents != int(data.get("preco_centavos") or 0):
            # Preço mudou entre a tela e o toque: mostra de novo, sem cobrar.
            await _ack(query, "O preço mudou; confira a nova tela.")
            await state.update_data(preco_centavos=cents)
            balance = await db.get_balance_cents(user_id)
            await edit_screen(
                query,
                "<b>CONFIRMAR COMPRA</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Produto: <b>{html.escape(product.nome)}</b>\n"
                f"Novo valor: <b>R$ {_brl(cents)}</b>\n"
                f"Seu saldo: <b>R$ {_brl(balance)}</b>\n\n"
                "O preço foi atualizado. Confirme para debitar do saldo.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Confirmar compra", callback_data="kp:confirm")],
                        [InlineKeyboardButton(text="Cancelar", callback_data="kp:menu")],
                    ]
                ),
            )
            return

        balance = await db.get_balance_cents(user_id)
        if balance < cents:
            await _ack(query, "Saldo insuficiente.")
            await edit_screen(
                query,
                "<b>Saldo insuficiente.</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Produto: <b>{html.escape(product.nome)}</b>\n"
                f"Valor: <b>R$ {_brl(cents)}</b>\n"
                f"Seu saldo: <b>R$ {_brl(balance)}</b>\n\n"
                "Adicione saldo via PIX e tente de novo. Nada foi cobrado.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Adicionar saldo (PIX)", callback_data="shop:balance")],
                        [InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu")],
                    ]
                ),
            )
            return

        meta = {
            "chave": product.chave,
            "tipo": product.tipo,
            "nome": product.nome,
            "quantidade": product.quantidade,
            "categoria": product.categoria,
            "tipo_destino": tipo_destino,
            "destino_mascarado": mask_destino(destino, tipo_destino),
            # Interno (dono): custo esperado p/ a kasane travar divergência.
            "custo_centavos": product.custo_centavos,
        }
        order_id = await db.create_order(
            user_id=user_id,
            product_code=PRODUCT_CODE,
            game_id=mask_destino(destino, tipo_destino),
            amount=str((Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"))),
            metadata=json.dumps(meta, ensure_ascii=False),
            paid_with="balance",
        )
        if not await db.transition_order_status(order_id, "pending", "sending"):
            await _ack(query, "Pedido já processando.")
            return
        ok, remaining, _already = await db.spend_wallet_once(
            user_id,
            cents,
            order_id=order_id,
            description=f"Produto • {product.nome}",
        )
        if not ok:
            await db.update_order_status(order_id, "failed", "saldo insuficiente")
            await _ack(query, "Saldo insuficiente.")
            await edit_screen(
                query,
                "<b>Saldo insuficiente.</b>\n\n"
                f"Você tem <b>R$ {_brl(remaining)}</b>. Nada foi cobrado.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Adicionar saldo (PIX)", callback_data="shop:balance")],
                        [InlineKeyboardButton(text="‹ Voltar", callback_data="kp:menu")],
                    ]
                ),
            )
            return

        await state.update_data(order_id=order_id, destino="")
        order = await db.get_order(order_id)
        await _ack(query, "Processando compra...")
        await edit_screen(
            query,
            "<b>Processando sua compra...</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Produto: <b>{html.escape(product.nome)}</b>\n"
            f"Pedido: <code>#{order_id}</code>\n\n"
            "Você recebe o comprovante aqui assim que a entrega confirmar. "
            "Não compre de novo enquanto processa.",
            back_home(),
        )

    # Execução fora da trava e sem segurar o update: polling pode demorar.
    async def _run() -> None:
        try:
            await executar_compra(
                db=db,
                api=kasane_produtos,
                bot=bot,
                config=config,
                order=order,
                destino=destino,
                tipo_destino=tipo_destino,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Falha inesperada na compra de produto %s", order_id)
            try:
                await db.update_order_status(order_id, "review", "erro interno")
            except Exception:  # noqa: BLE001
                pass

    asyncio.create_task(_run(), name=f"kasane-produto-{order_id}")
