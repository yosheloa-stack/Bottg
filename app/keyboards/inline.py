"""Teclados inline (botões) do bot — limpos, sem emoji, preço no botão."""
from __future__ import annotations

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.i18n import DEFAULT_LANG, LANGUAGES, t


def _price(value) -> str:
    return f"{value:.2f}".replace(".", ",")


def _with_price(label: str, prices: dict | None, code: str, suffix: str = "") -> str:
    """Acrescenta '— R$ X' ao botão quando o preço é conhecido e maior que zero.

    Preço ausente ou inválido de um item nunca apaga o preço dos outros:
    cada botão resolve o seu, com fallback para o rótulo puro.
    """
    if not prices:
        return label
    try:
        value = prices.get(code)
    except AttributeError:
        return label
    try:
        if value is None or float(value) <= 0:
            return label
    except (TypeError, ValueError):
        return label
    return f"{label} — R$ {_price(float(value))}{suffix}"


def main_menu(is_admin: bool = False, lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    """Menu inicial do cliente, por intenção, no idioma do usuário.

    [Comprar]
    [Auto Like] [Meus envios]
    [Adicionar saldo] [Minha conta]
    [Meus pedidos] [Suporte]
    [Idioma]

    is_admin é mantido por compatibilidade, mas não exibe controles de dono.
    """
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=t(lang, "btn_products"), callback_data="menu:products"))
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_autolike"), callback_data="menu:autolike"),
        InlineKeyboardButton(text=t(lang, "btn_my_sends"), callback_data="menu:my_sends"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_add_balance"), callback_data="shop:balance"),
        InlineKeyboardButton(text=t(lang, "btn_account"), callback_data="menu:account"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_orders"), callback_data="menu:orders"),
        InlineKeyboardButton(text=t(lang, "btn_support_short"), callback_data="menu:support"),
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_language"), callback_data="menu:lang"))
    return kb.as_markup()


def products_menu(
    lang: str = DEFAULT_LANG, prices: dict | None = None
) -> InlineKeyboardMarkup:
    """Tela Comprar: categorias claras, preço no botão quando houver.

    [Auto Like 220] [Auto Like 500]
    [Auto Like 720] [Auto Like 2220]   (destaque)
    [Passe de Elite] [Diamantes e itens]
    [Presentes e Snickers]
    [VIP] [Alugar bot]
    [Revenda]
    [‹ Menu]
    """
    per_day = t(lang, "per_day")
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto220"), prices, "autolike220", per_day),
            callback_data="shop:auto220",
        ),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto500"), prices, "autolike500", per_day),
            callback_data="shop:auto500",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto720"), prices, "autolike720", per_day),
            callback_data="shop:auto720",
        ),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto2220"), prices, "autolike2220", per_day),
            callback_data="shop:auto2220",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_passe"), prices, "passe"),
            callback_data="kp:cat:passe",
        ),
        InlineKeyboardButton(text=t(lang, "btn_diamonds"), callback_data="kp:menu"),
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_more"), callback_data="kp:presentes"))
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_vip_short"), callback_data="shop:vip"),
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


def autolike_menu(
    lang: str = DEFAULT_LANG, prices: dict | None = None
) -> InlineKeyboardMarkup:
    """Tela Auto Like (entrada da home): 220/500/720/2220 + Meus envios."""
    per_day = t(lang, "per_day")
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto220"), prices, "autolike220", per_day),
            callback_data="shop:auto220",
        ),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto500"), prices, "autolike500", per_day),
            callback_data="shop:auto500",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto720"), prices, "autolike720", per_day),
            callback_data="shop:auto720",
        ),
        InlineKeyboardButton(
            text=_with_price(t(lang, "btn_auto2220"), prices, "autolike2220", per_day),
            callback_data="shop:auto2220",
        ),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_my_sends"), callback_data="menu:my_sends")
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="nav:v2:home"))
    return kb.as_markup()


def account_menu(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    """Minha conta: saldo, gift card, pedidos, envios e idioma."""
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_add_balance"), callback_data="shop:balance"),
        InlineKeyboardButton(text=t(lang, "btn_giftcard"), callback_data="shop:giftcard"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_orders"), callback_data="menu:orders"),
        InlineKeyboardButton(text=t(lang, "btn_my_sends"), callback_data="menu:my_sends"),
    )
    kb.row(InlineKeyboardButton(text=t(lang, "btn_language"), callback_data="menu:lang"))
    kb.row(InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="nav:v2:home"))
    return kb.as_markup()


def language_menu(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        text = f"» {label} «" if code == lang else label
        kb.row(InlineKeyboardButton(text=text, callback_data=f"lang:{code}"))
    kb.row(InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="nav:v2:home"))
    return kb.as_markup()


# A tela do produto já é a escolha de dias; voltar vai para o hub Auto Like.
_AUTOLIKE_BACK = {
    "autolike220": "menu:autolike",
    "autolike500": "menu:autolike",
    "autolike2220": "menu:autolike",
    "autolike720": "menu:autolike",
}


def autolike_days_menu(
    product_code: str, lang: str = DEFAULT_LANG
) -> InlineKeyboardMarkup:
    """Escolha de dias 1–90 (atalhos + período livre), com voltar e menu."""
    days_word = t(lang, "days_word")
    kb = InlineKeyboardBuilder()
    for a, b in ((7, 15), (30, 60)):
        kb.row(
            InlineKeyboardButton(
                text=f"{a} {days_word}",
                callback_data=f"days:{product_code}:{a}",
            ),
            InlineKeyboardButton(
                text=f"{b} {days_word}",
                callback_data=f"days:{product_code}:{b}",
            ),
        )
    kb.row(
        InlineKeyboardButton(
            text=f"90 {days_word}",
            callback_data=f"days:{product_code}:90",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text=t(lang, "btn_choose_days_custom"),
            callback_data=f"dayscustom:{product_code}",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text=t(lang, "btn_back_plain"),
            callback_data=_AUTOLIKE_BACK.get(product_code, "menu:autolike"),
        ),
        InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"),
    )
    return kb.as_markup()


def checkout_menu(
    product_code: str,
    *,
    ref_value: str = "",
    allow_balance: bool = True,
    back_callback: str = "menu:products",
    lang: str = DEFAULT_LANG,
    add_balance: bool = False,
) -> InlineKeyboardMarkup:
    """Confirmação de pagamento: Pix, saldo (se houver), voltar e cancelar.

    add_balance=True acrescenta o botão de adicionar saldo (saldo
    insuficiente para pagar com saldo; o Pix continua disponível).
    """
    kb = InlineKeyboardBuilder()
    suffix = f":{ref_value}" if ref_value else ""
    kb.row(
        InlineKeyboardButton(
            text=t(lang, "btn_pay_pix"),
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
                text=t(lang, "btn_pay_balance"),
                callback_data=f"paybal:{product_code}{suffix}",
            )
        )
    if add_balance:
        kb.row(
            InlineKeyboardButton(
                text=t(lang, "btn_add_balance"),
                callback_data="shop:balance",
            )
        )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_back_plain"), callback_data=back_callback),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="cancel"),
    )
    return kb.as_markup()


def reseller_area_menu(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_auto220"), callback_data="shop:auto220"),
        InlineKeyboardButton(text=t(lang, "btn_auto500"), callback_data="shop:auto500"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_auto720"), callback_data="shop:auto720"),
        InlineKeyboardButton(text=t(lang, "btn_auto2220"), callback_data="shop:auto2220"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_passe"), callback_data="kp:cat:passe"),
        InlineKeyboardButton(text=t(lang, "btn_rent"), callback_data="shop:rent"),
    )
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_back_plain"), callback_data="menu:products"),
        InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"),
    )
    return kb.as_markup()


def add_group_button(url: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="Adicionar bot ao grupo", url=url))
    kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
    return kb.as_markup()


def payment_pending(
    payment_id: str, pix_code: str, lang: str = DEFAULT_LANG
) -> InlineKeyboardMarkup:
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
    kb.row(InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"))
    return kb.as_markup()


def back_home(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home"))
    return kb.as_markup()


def back_to(
    callback_data: str,
    label: str | None = None,
    lang: str = DEFAULT_LANG,
    *,
    with_home: bool = False,
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    row = [
        InlineKeyboardButton(
            text=label or t(lang, "btn_back_plain"), callback_data=callback_data
        )
    ]
    if with_home:
        row.append(
            InlineKeyboardButton(text=t(lang, "btn_home"), callback_data="nav:v2:home")
        )
    kb.row(*row)
    return kb.as_markup()


def cancel_only(
    lang: str = DEFAULT_LANG, back_callback: str = "menu:products"
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text=t(lang, "btn_back_plain"), callback_data=back_callback),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="cancel"),
    )
    return kb.as_markup()
