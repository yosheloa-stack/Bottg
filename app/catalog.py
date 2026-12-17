"""Resolução do catálogo efetivo (preço/estoque geridos pelo admin sobre o config).

Zero-configuração (Yosh 2026-12-15 20:28): nenhum produto nasce
indisponível por chave local faltando nem por preço/estoque 0.

- Auto Like 220/500/720/2220 entregam via kasane (freefirelikes220,
  ffhub500, scarpe500+freefirelikes220, reserva220+userbot2000): a
  única credencial no Bottg é BOTTG_SERVICE_KEY. O status da kasane
  (POST /api/bottg/status, só booleanos) diz qual etapa está
  configurada lá; etapa explicitamente não configurada = indisponível
  sem cobrar, com o motivo exato pro dono. Status desconhecido (rede/
  kasane antiga sem o endpoint) não bloqueia: o nao_configurado da
  etapa na hora do envio protege sem cobrar + alerta.
- Passe/Diamantes/Presentes/Snickers vendem pela Loja kasane
  (produtos catalogo/executar). Os produtos legados locais (passe,
  gift, snickers, dima_*, like2_single) saíram da venda: menu aponta
  pra loja kasane, pedidos antigos preservados.
- Preço padrão >0 no config; preço definido no banco (>0) nunca é
  sobrescrito; preço 0 no banco é tratado como não definido e cai no
  padrão. Estoque ausente = ilimitado (-1); estoque 0 definido pelo
  dono continua tirando de venda, com motivo no painel.
- VIP/Alugar/Revenda/saldo não dependem de chave externa.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal, InvalidOperation

from app.config import Config, Product
from app.database import Database
from app.ob56 import eh_entrega_like, likes_desligados


# Entregas legadas fora da venda (venda real é a Loja kasane). Pedidos
# antigos já pagos seguem pelos caminhos de entrega existentes.
LEGACY_OFF_SALE_DELIVERIES = {
    "passe",
    "api_gift",
    "api_diamonds",
    "api_snickers",
    "ffhub_like_once",
}
# Compat: nome antigo usado em testes/legado.
API_PRODUCT_DELIVERIES = LEGACY_OFF_SALE_DELIVERIES

# delivery -> etapas kasane exigidas (chaves do /api/bottg/status).
ETAPAS_KASANE_POR_DELIVERY = {
    "autosystem_autolike": ("freefirelikes",),
    "ffhub_autolike": ("ffhub",),
    "autolike720": ("scarpe", "freefirelikes"),
    "autolike2220": ("reserva", "userbot"),
}
ROTULO_ETAPA = {
    "reserva": "Reserva 220",
    "scarpe": "Scarpe 500",
    "freefirelikes": "FreeFireLikes 220",
    "userbot": "Userbot 2.000",
    "ffhub": "FFHub 500",
    "produtos": "Loja de produtos",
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
        if self.code == "balance_topup":
            # Recarga é valor livre: preço 0 aqui é desenho, não bloqueio.
            return self.stock != 0 and self.service_ready
        return self.stock != 0 and self.price > 0 and self.service_ready

    @property
    def motivo_indisponivel(self) -> str:
        """Motivo exato pro dono (cliente só vê "indisponível")."""
        if self.available:
            return ""
        if not self.service_ready and self.service_issue:
            return self.service_issue
        if self.stock == 0:
            return "estoque 0 (definido no painel; -1 = ilimitado)"
        if self.price <= 0 and self.code != "balance_topup":
            return "preço 0 (defina no painel ou /preco)"
        return self.service_issue or "indisponível"

    @property
    def stock_label(self) -> str:
        if self.stock < 0:
            return "Ilimitado"
        if self.stock == 0:
            return "Esgotado"
        return str(self.stock)


# Cache do status kasane: resolve_products roda em toda tela; 60s basta
# pra disponibilidade e não martela a kasane. Chave do cache é hash da
# service key (o valor nunca vai pra log/cache legível).
_status_cache: dict[str, tuple[float, dict | None]] = {}
STATUS_TTL_S = 60.0


async def _fetch_kasane_status(base_url: str, service_key: str) -> dict | None:
    from app.services.kasane_etapas import KasaneEtapasApi

    return await KasaneEtapasApi(base_url, service_key).status()


async def kasane_status(
    config: Config, db: Database
) -> tuple[bool, dict | None]:
    """(kasane configurada no Bottg, configurado da kasane ou None)."""
    service_key = (
        await db.get_owner_setting("BOTTG_SERVICE_KEY")
    ) or getattr(config, "bottg_service_key", "")
    base_url = (await db.get_owner_setting("KASANE_URL")) or getattr(
        config, "kasane_url", "https://autolikesystem.com.br"
    )
    if not (service_key and base_url):
        return False, None
    cache_key = hashlib.sha256(
        f"{base_url}|{service_key}".encode()
    ).hexdigest()
    agora = time.monotonic()
    cached = _status_cache.get(cache_key)
    if cached and agora - cached[0] < STATUS_TTL_S:
        return True, cached[1]
    status = await _fetch_kasane_status(base_url, service_key)
    _status_cache[cache_key] = (agora, status)
    return True, status


async def resolve_products(config: Config, db: Database) -> dict[str, ResolvedProduct]:
    settings = await db.all_product_settings()
    kasane_configured, status = await kasane_status(config, db)
    resolved: dict[str, ResolvedProduct] = {}
    for code, product in config.products.items():
        s = settings.get(code, {})
        price = product.price
        if s.get("price"):
            try:
                definido = Decimal(str(s["price"]))
            except (InvalidOperation, ValueError):
                definido = Decimal("0")
            # Preço que o dono definiu (>0) nunca é sobrescrito; 0 no
            # banco = não definido, cai no padrão >0 do config.
            if definido > 0:
                price = definido
        stock = int(s.get("stock", -1)) if s.get("stock") is not None else -1
        service_ready = True
        service_issue = ""
        if likes_desligados() and eh_entrega_like(product.delivery):
            # Trava OB56: like fora de venda até API_RELIGADA=1 +
            # restart. Preço/estoque do dono ficam intactos; o botão
            # responde o aviso no middleware (app/ob56.py).
            service_ready = False
            service_issue = "API em atualização para OB56 (likes pausados)"
        elif product.delivery == "likesystem_2k":
            # 2000 Likes avulso removido da venda: nunca vendável de novo.
            # Pedido antigo já pago entrega pelo caminho legado, não por aqui.
            service_ready = False
            service_issue = "Produto removido da venda"
        elif product.delivery in LEGACY_OFF_SALE_DELIVERIES:
            service_ready = False
            service_issue = (
                "Legado fora da venda — venda pela Loja de produtos "
                "(kasane); pedidos antigos preservados"
            )
        elif product.delivery in ETAPAS_KASANE_POR_DELIVERY:
            if not kasane_configured:
                service_ready = False
                service_issue = (
                    "kasane não configurada no Bottg "
                    "(BOTTG_SERVICE_KEY faltando)"
                )
            elif status is not None:
                etapas = ETAPAS_KASANE_POR_DELIVERY[product.delivery]
                if product.delivery == "autolike720":
                    # Scarpe com usuário/senha do Like System no
                    # painel roda local: kasane sem Scarpe não bloqueia.
                    ls_usuario = await db.get_owner_setting("LS_USUARIO")
                    ls_senha = await db.get_owner_setting("LS_SENHA")
                    local = bool(
                        (ls_usuario or "").strip()
                        and (ls_senha or "").strip()
                    ) or (
                        ls_usuario is None and ls_senha is None
                        and bool(getattr(config, "ls_usuario", "").strip())
                        and bool(getattr(config, "ls_senha", "").strip())
                    )
                    if local:
                        etapas = tuple(
                            e for e in etapas if e != "scarpe"
                        )
                faltando = [
                    ROTULO_ETAPA.get(etapa, etapa)
                    for etapa in etapas
                    if status.get(etapa) is False
                ]
                if faltando:
                    service_ready = False
                    service_issue = (
                        "kasane nao_configurado: " + ", ".join(faltando)
                    )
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


# ÚNICA fonte da verdade do desconto de revendedor (Yosh 2026-12-17):
# desconto SÓ nos likes 220/500/720/2220. Passe, diamantes, presentes,
# VIP, alugar bot, acesso revenda, recarga e Loja kasane pagam o preço
# normal. Nenhum outro caminho pode calcular desconto de revendedor.
LIKES_COM_DESCONTO_REVENDEDOR = frozenset(
    {"autolike220", "autolike500", "autolike720", "autolike2220"}
)


def produto_tem_desconto_revendedor(code: str) -> bool:
    return code in LIKES_COM_DESCONTO_REVENDEDOR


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

    Revendedores recebem o desconto SOMENTE nos likes 220/500/720/2220
    (LIKES_COM_DESCONTO_REVENDEDOR). Todo o resto é preço normal.
    """
    is_reseller = await db.is_reseller(int(user_id))
    discount = Decimal("0")
    price = product.price

    if is_reseller and produto_tem_desconto_revendedor(product.code):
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
    # Presente não é likes: revendedor paga o preço normal, sem desconto
    # (regra 2026-12-17). Assinatura mantida pros chamadores.
    price = await gift_base_price(db, gift_id, cost)
    is_reseller = await db.is_reseller(int(user_id))
    return price, is_reseller, Decimal("0")
