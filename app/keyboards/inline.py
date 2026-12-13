"""Teclados inline (botões) do bot — limpos, sem emoji, preço no botão."""
from __future__ import annotations

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.i18n import DEFAULT_LANG, LANGUAGES, t


def _price(value) -> str:
    return f"{value:.2f}".replace(".", ",")


def _with_price(label: str, prices: dict | None, code: str, suffix: str = "") -> str:
    """Acrescenta '— R$ X' ao botão quando o preço é conhecido e maior que zero."""
    if not prices:
        return label
    value = prices.get(code)
    try:
        if value is None or float(value) <= 0:
            return label
    except (TypeError, ValueError):
        return label
    return f"{label} — R$ {_price(float(value))}{suffix}"


def main_menu(is_admin: bool = False, lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    """Menu inicial do cliente, por intenção, no idioma do usuário.

    is_admin é mantido por compatibilidade, mas não exibe controles de dono.
    """
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=t(lang, "btn_products"), callback_data="menu:products"))
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_balance"), callback_data="shop:balance"),
        InlineKeyboardButton(text=t(lang, "btn_giftcard"), callback_data="shop:giftcard"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_orders"), callback_data="menu:orders"),
        InlineKeyboardButton(text=t(lang, "btn_support"), callback_data="menu:support"),
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_language"), callback_data="menu:lang"))
    return kb.as_markup()


def products_menu(
    lang: str = DEFAULT_LANG, prices: dict | None = None
) -> InlineKeyboardMarkup:
    """Tela Comprar: categorias claras, preço no botão quando houver.

    Diamantes têm uma entrada única: a Loja de produtos.
    """
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto220"), prices, "autolike220", "/dia"),
            callback_data="shop:auto220",
        ),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto500"), prices, "autolike500", "/dia"),
            callback_data="shop:auto500",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_likes2k"), prices, "likes2k"),
            callback_data="shop:likes2k",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_passe"), prices, "passe"),
            callback_data="nav:v2:passe",
        ),
        InlineKeyboardButton(text="Diamantes e itens", callback_data="kp:menu"),
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_more"), callback_data="shop:more"))
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_vip"), callback_data="shop:vip"),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_rent"), prices, "bot_rental"),
            callback_data="shop:rent",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_reseller"), prices, "reseller_access"),
            callback_data="shop:reseller",
        )
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="nav:v2:home"))
    return kb.as_markup()


def language_menu(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        text = f"» {label} «" if code == lang else label
        kb.row(InlineKeyboardButton(text=text, callback_data=f"lang:{code}"))
    kb.row(InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="nav:v2:home"))
    return kb.as_markup()


def autolike_days_menu(product_code: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for a, b in ((7, 15), (30, 60)):
        kb.row(
            InlineKeyboardButton(text=f"{a} dias", callback_data=f"days:{product_code}:{a}"),
            InlineKeyboardButton(text=f"{b} dias", callback_data=f"days:{product_code}:{b}"),
        )
    kb.row(InlineKeyboardButton(text="90 dias", callback_data=f"days:{product_code}:90"))
    kb.row(
        InlineKeyboardButton(
            text="Escolher outro período",
            callback_data=f"dayscustom:{product_code}",
        )
    )
    kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data="menu:products"))
    return kb.as_markup()


def checkout_menu(
    product_code: str,
    *,
    ref_value: str = "",
    allow_balance: bool = True,
    back_callback: str = "menu:products",
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    suffix = f":{ref_value}" if ref_value else ""
    kb.row(
        InlineKeyboardButton(
            text="Pagar com Pix",
            callback_data=f"paypix:{product_code}{suffix}",
        )
    )
    from app.binance_pay import cached_available

    if cached_available():
        kb.row(
            InlineKeyboardButton(
                text="Pagar com Binance (USDT)",
                callback_data=f"paybnc:{product_code}{suffix}",
            )
        )
    if allow_balance:
        kb.row(
            InlineKeyboardButton(
                text="Pagar com saldo",
                callback_data=f"paybal:{product_code}{suffix}",
            )
        )
    kb.row(
        InlineKeyboardButton(text="‹ Voltar", callback_data=back_callback),
        InlineKeyboardButton(text="Cancelar", callback_data="cancel"),
    )
    return kb.as_markup()


def reseller_area_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="Auto Like 220", callback_data="shop:auto220"),
        InlineKeyboardButton(text="Auto Like 500", callback_data="shop:auto500"),
    )
    kb.row(
        InlineKeyboardButton(text="Passe de Elite", callback_data="nav:v2:passe"),
        InlineKeyboardButton(text="Alugar bot", callback_data="shop:rent"),
    )
    kb.row(InlineKeyboardButton(text="‹ Voltar", callback_data="menu:products"))
    return kb.as_markup()


def add_group_button(url: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="Adicionar bot ao grupo", url=url))
    kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
    return kb.as_markup()


def payment_pending(payment_id: str, pix_code: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="Copiar código Pix",
            copy_text=CopyTextButton(text=pix_code),
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="Já paguei / verificar",
            callback_data=f"check:{payment_id}",
        )
    )
    kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
    return kb.as_markup()


def back_home() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
    return kb.as_markup()


def back_to(callback_data: str, label: str = "‹ Voltar") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=label, callback_data=callback_data))
    return kb.as_markup()


def cancel_only() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="‹ Voltar", callback_data="menu:products"),
        InlineKeyboardButton(text="Cancelar", callback_data="cancel"),
    )
    return kb.as_markup()
