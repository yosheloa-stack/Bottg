"""Resolução do catálogo efetivo (preço/estoque geridos pelo admin sobre o config)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_UP, Decimal, InvalidOperation

from app.config import Config, Product
from app.database import Database


# Entregas que dependem da chave FFHUB_API_KEY.
API_PRODUCT_DELIVERIES = {
    "ffhub_autolike",
    "ffhub_like_once",
    "api_gift",
    "api_diamonds",
    "api_snickers",
}


@dataclass
class ResolvedProduct:
    product: Product
    price: Decimal
    stock: int  # -1 = ilimitado
    service_ready: bool = True
    service_issue: str = ""

    @property
    def code(self) -> str:
        return self.product.code

    @property
    def title(self) -> str:
        return self.product.title

    @property
    def description(self) -> str:
        return self.product.description

    @property
    def available(self) -> bool:
        return self.stock != 0 and self.price > 0 and self.service_ready

    @property
    def stock_label(self) -> str:
        if self.stock < 0:
            return "Ilimitado"
        if self.stock == 0:
            return "Esgotado"
        return str(self.stock)


async def resolve_products(config: Config, db: Database) -> dict[str, ResolvedProduct]:
    settings = await db.all_product_settings()
    ffhub_private_key = await db.get_owner_setting("FFHUB_API_KEY")
    autosystem_private_key = await db.get_owner_setting("AUTOSYSTEM_API_KEY")
    passe_private_key = await db.get_owner_setting("PASSE_API_KEY")
    ls_usuario = await db.get_owner_setting("LS_USUARIO")
    ls_senha = await db.get_owner_setting("LS_SENHA")
    ffhub_configured = bool(ffhub_private_key or config.ffhub_api_key)
    autosystem_configured = bool(
        autosystem_private_key or config.autosystem_api_key
    )
    passe_configured = bool(passe_private_key or config.passe_api_key)
    likesystem_configured = bool(
        (ls_usuario or config.ls_usuario) and (ls_senha or config.ls_senha)
    )
    # 2220: primeira etapa pela kasane (chave de serviço que o Bottg já tem)
    # e segunda etapa pelo Like System. Sem qualquer uma, não vende.
    kasane_service_key = await db.get_owner_setting("BOTTG_SERVICE_KEY")
    reserva_configured = bool(kasane_service_key or config.bottg_service_key)
    resolved: dict[str, ResolvedProduct] = {}
    for code, product in config.products.items():
        s = settings.get(code, {})
        price = product.price
        if s.get("price"):
            try:
                price = Decimal(str(s["price"]))
            except (InvalidOperation, ValueError):
                price = product.price
        stock = int(s.get("stock", -1)) if s.get("stock") is not None else -1
        service_ready = True
        service_issue = ""
        if product.delivery in API_PRODUCT_DELIVERIES and not ffhub_configured:
            service_ready = False
            service_issue = "API de produtos não configurada (/setkey ffhub)"
        elif product.delivery == "autosystem_autolike" and not autosystem_configured:
            service_ready = False
            service_issue = "AutoSystem API não configurada"
        elif product.delivery == "likesystem_2k" and not likesystem_configured:
            service_ready = False
            service_issue = "Like System não configurado (usuário/senha)"
        elif product.delivery == "autolike2220" and not likesystem_configured:
            service_ready = False
            service_issue = "Like System não configurado (usuário/senha)"
        elif product.delivery == "autolike2220" and not reserva_configured:
            service_ready = False
            service_issue = "Primeira etapa do 2220 não configurada"
        elif product.delivery == "passe" and not passe_configured:
            service_ready = False
            service_issue = "API do Passe não configurada"
        resolved[code] = ResolvedProduct(
            product=product,
            price=price,
            stock=stock,
            service_ready=service_ready,
            service_issue=service_issue,
        )
    return resolved


async def resolve_product(
    config: Config, db: Database, code: str
) -> ResolvedProduct | None:
    products = await resolve_products(config, db)
    return products.get(code)


async def reseller_discount_percent(db: Database) -> Decimal:
    raw = await db.get_owner_setting("RESELLER_DISCOUNT_PERCENT")
    try:
        value = Decimal(str(raw or "20"))
    except (InvalidOperation, ValueError):
        value = Decimal("20")
    return max(Decimal("0"), min(value, Decimal("80")))


async def price_for_user(
    db: Database,
    product: ResolvedProduct,
    user_id: int,
) -> tuple[Decimal, bool, Decimal]:
    """Preço unitário/fixo efetivo para o usuário.

    Revendedores recebem o desconto global nos produtos vendáveis, exceto
    recarga de saldo e a própria compra de acesso à revenda.
    """
    is_reseller = await db.is_reseller(int(user_id))
    discount = Decimal("0")
    price = product.price

    if is_reseller and product.code not in {"balance_topup", "reseller_access"}:
        discount = await reseller_discount_percent(db)
        multiplier = (Decimal("100") - discount) / Decimal("100")
        price = (price * multiplier).quantize(Decimal("0.01"))

    return price, is_reseller, discount


# ---------------------------------------------------------------------------
# Presentes: preço dinâmico a partir do catálogo da API de produtos.
# ---------------------------------------------------------------------------
DEFAULT_GIFT_MARKUP = Decimal("30")


async def gift_markup_percent(db: Database) -> Decimal:
    raw = await db.get_owner_setting("GIFT_MARKUP_PERCENT")
    try:
        value = Decimal(str(raw)) if raw not in (None, "") else DEFAULT_GIFT_MARKUP
    except (InvalidOperation, ValueError):
        value = DEFAULT_GIFT_MARKUP
    return max(Decimal("0"), min(value, Decimal("500")))


async def gift_base_price(db: Database, gift_id: str, cost: Decimal) -> Decimal:
    """Preço de venda: preço fixo do dono (/precopresente) ou custo + margem."""
    override = await db.get_owner_setting(f"GIFT_PRICE_{gift_id}")
    if override:
        try:
            value = Decimal(str(override)).quantize(Decimal("0.01"))
            if value > 0:
                return value
        except (InvalidOperation, ValueError):
            pass
    if cost <= 0:
        return Decimal("0")
    markup = await gift_markup_percent(db)
    price = cost * (Decimal("100") + markup) / Decimal("100")
    return price.quantize(Decimal("0.01"), rounding=ROUND_UP)


async def gift_price_for_user(
    db: Database,
    gift_id: str,
    cost: Decimal,
    user_id: int,
) -> tuple[Decimal, bool, Decimal]:
    price = await gift_base_price(db, gift_id, cost)
    is_reseller = await db.is_reseller(int(user_id))
    discount = Decimal("0")
    if is_reseller and price > 0:
        discount = await reseller_discount_percent(db)
        multiplier = (Decimal("100") - discount) / Decimal("100")
        discounted = (price * multiplier).quantize(Decimal("0.01"))
        # Nunca vende abaixo do custo.
        price = max(discounted, cost.quantize(Decimal("0.01"), rounding=ROUND_UP))
    return price, is_reseller, discount
