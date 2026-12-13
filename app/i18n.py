"""Idiomas do menu principal (português, espanhol e inglês)."""
from __future__ import annotations

from app import texts
from app.utils import format_price

DEFAULT_LANG = "pt"

# Ordem de exibição no seletor de idioma.
LANGUAGES: dict[str, str] = {
    "pt": "Português",
    "es": "Español",
    "en": "English",
}

WELCOME: dict[str, str] = {
    "pt": texts.WELCOME,
    "es": texts.WELCOME_ES,
    "en": texts.WELCOME_EN,
}

# Pergunta mostrada no primeiro /start, antes de o usuário escolher.
LANGUAGE_FIRST = (
    "<b>Escolha seu idioma</b>\n"
    "<b>Elige tu idioma</b>\n"
    "<b>Choose your language</b>"
)

STRINGS: dict[str, dict[str, str]] = {
    "pt": {
        "balance": "Saldo: <b>R$ {balance}</b>",
        "reseller": "Revenda: <b>{status}</b>",
        "reseller_on": "ativa",
        "reseller_off": "não ativa",
        "btn_products": "Comprar",
        "products_title": ("<b>COMPRAR</b>\n━━━━━━━━━━━━━━━━━━━━\nEscolha o que você quer. O preço aparece no botão e você confirma antes de pagar:"),
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
        "btn_likes2k": "2000 Likes",
        "btn_passe": "Passe de Elite",
        "btn_reseller": "Revenda",
        "btn_balance": "Meu saldo",
        "btn_rent": "Alugar bot",
        "btn_vip": "Adquirir VIP",
        "btn_giftcard": "Resgatar Gift Card",
        "btn_more": "Presentes e Snickers",
        "btn_orders": "Meus pedidos",
        "btn_support": "Ajuda e suporte",
        "btn_language": "Idioma",
        "btn_back": "‹ Menu",
        "language_title": (
            "<b>IDIOMA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Escolha o idioma do menu:"
        ),
        "language_saved": "Idioma alterado para Português.",
        "menu_private_only": "O menu de compras funciona no privado do bot.",
        "cancelled": "Cancelado",
    },
    "es": {
        "balance": "Saldo: <b>R$ {balance}</b>",
        "reseller": "Reventa: <b>{status}</b>",
        "reseller_on": "activa",
        "reseller_off": "no activa",
        "btn_products": "Comprar",
        "products_title": "<b>PRODUCTOS</b>\n━━━━━━━━━━━━━━━━━━━━\nElige el servicio que deseas comprar:",
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
        "btn_likes2k": "2000 Likes",
        "btn_passe": "Pase Élite",
        "btn_reseller": "Reventa",
        "btn_balance": "Mi saldo",
        "btn_rent": "Alquilar bot",
        "btn_vip": "Adquirir VIP",
        "btn_giftcard": "Canjear Gift Card",
        "btn_more": "Regalos y Snickers",
        "btn_orders": "Mis pedidos",
        "btn_support": "Ayuda y soporte",
        "btn_language": "Idioma",
        "btn_back": "‹ Menú",
        "language_title": (
            "<b>IDIOMA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Elige el idioma del menú:"
        ),
        "language_saved": "Idioma cambiado a Español.",
        "menu_private_only": "El menú de compras funciona en el chat privado del bot.",
        "cancelled": "Cancelado",
    },
    "en": {
        "balance": "Balance: <b>R$ {balance}</b>",
        "reseller": "Reseller: <b>{status}</b>",
        "reseller_on": "active",
        "reseller_off": "not active",
        "btn_products": "Buy",
        "products_title": "<b>PRODUCTS</b>\n━━━━━━━━━━━━━━━━━━━━\nChoose the service you want to buy:",
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
        "btn_likes2k": "2000 Likes",
        "btn_passe": "Elite Pass",
        "btn_reseller": "Reseller",
        "btn_balance": "My balance",
        "btn_rent": "Rent bot",
        "btn_vip": "Get VIP",
        "btn_giftcard": "Redeem Gift Card",
        "btn_more": "Gifts & Snickers",
        "btn_orders": "My orders",
        "btn_support": "Help & support",
        "btn_language": "Language",
        "btn_back": "‹ Menu",
        "language_title": (
            "<b>LANGUAGE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Choose the menu language:"
        ),
        "language_saved": "Language changed to English.",
        "menu_private_only": "The shopping menu works in the bot's private chat.",
        "cancelled": "Cancelled",
    },
}


def normalize_lang(code: str | None) -> str:
    """Converte 'pt-br', 'es-419', 'en-US' etc. para pt/es/en."""
    base = (code or "").strip().lower().replace("_", "-").split("-", 1)[0]
    return base if base in LANGUAGES else DEFAULT_LANG


def t(lang: str, key: str, **kwargs) -> str:
    value = STRINGS.get(lang, STRINGS[DEFAULT_LANG]).get(key)
    if value is None:
        value = STRINGS[DEFAULT_LANG][key]
    return value.format(**kwargs) if kwargs else value


async def user_lang(db, user) -> str:
    """Idioma escolhido pelo usuário; sem escolha, segue o idioma do Telegram."""
    if user is None:
        return DEFAULT_LANG
    saved = await db.get_user_language(user.id)
    if saved in LANGUAGES:
        return saved
    return normalize_lang(getattr(user, "language_code", None))


async def welcome_text(
    db, shop_name: str, user_id: int, lang: str, name: str = ""
) -> str:
    """Tela inicial do cliente: nome, saldo e revenda, no idioma dele."""
    import html as _html

    balance_cents = await db.get_balance_cents(user_id)
    reseller = await db.is_reseller(user_id)
    status = t(lang, "reseller_on") if reseller else t(lang, "reseller_off")
    safe_name = _html.escape((name or "").strip()) or {
        "pt": "jogador",
        "es": "jugador",
        "en": "player",
    }.get(lang, "jogador")
    return (
        WELCOME.get(lang, WELCOME[DEFAULT_LANG]).format(
            shop_name=shop_name, name=safe_name
        )
        + "\n\n"
        + t(lang, "balance", balance=format_price(balance_cents / 100))
        + " · "
        + t(lang, "reseller", status=status)
    )
