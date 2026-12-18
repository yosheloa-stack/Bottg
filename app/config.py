"""Carregamento e validação da configuração a partir de variáveis de ambiente."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


def _get(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.getenv(name, default)
    if required and not value:
        raise RuntimeError(f"Variável de ambiente obrigatória ausente: {name}")
    return value or ""


def _get_int_list(name: str) -> list[int]:
    raw = os.getenv(name, "")
    return [int(x) for x in raw.replace(" ", "").split(",") if x]


@dataclass(frozen=True)
class Product:
    """Um produto vendável na loja."""

    code: str
    title: str
    description: str
    price: Decimal
    # Ação de entrega: 'passe' ou 'autolike'
    delivery: str
    # Dias (usado por assinaturas auto-like)
    days: int = 0


# Pacotes de diamantes aceitos pela API de produtos.
DIAMOND_PACKS: tuple[int, ...] = (
    200, 620, 930, 1040, 2120, 2290, 4360, 5300, 9800, 11200, 22400,
)


def diamond_code(quantity: int) -> str:
    return f"dima_{int(quantity)}"


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: list[int]

    api_base_url: str
    autolike_api_key: str
    likes_api_base_url: str
    likes_api_key: str
    likes_quantity: int
    autosystem_base_url: str
    autosystem_api_key: str
    passe_api_key: str
    ffhub_base_url: str
    ffhub_api_key: str
    kasane_url: str
    bottg_service_key: str
    # Scarpe/Like System (Auto Like 720): opcionais. Preenchidos (env ou
    # Painel do dono > Chaves e URLs), a etapa Scarpe 500 roda direto no
    # painel; vazios, cai pra kasane (zero-config).
    ls_base_url: str
    ls_usuario: str
    ls_senha: str
    default_region: str

    mp_access_token: str
    mp_webhook_secret: str

    efi_client_id: str
    efi_client_secret: str
    efi_pix_key: str
    efi_cert_path: str
    efi_cert_pem_base64: str
    efi_sandbox: bool
    efi_webhook_token: str

    webhook_public_url: str
    webhook_host: str
    webhook_port: int

    db_path: str

    shop_name: str
    support_username: str
    menu_banner: str  # caminho do GIF/imagem do menu

    products: dict[str, Product] = field(default_factory=dict)

    @property
    def payment_webhook_path(self) -> str:
        return "/webhook/mercadopago"

    @property
    def payment_notification_url(self) -> str:
        base = self.webhook_public_url.rstrip("/")
        return f"{base}{self.payment_webhook_path}"


def load_config() -> Config:
    price_passe = Decimal(_get("PRICE_PASSE", "4.00"))
    price_autolike220_day = Decimal(_get("PRICE_AUTOLIKE220_DAY", "0.60"))
    # Zero-configuração (Yosh 2026-12-15 20:28): produto não nasce
    # indisponível por preço 0. Padrões editáveis no painel; preço já
    # definido no banco (>0) nunca é sobrescrito (ver catalog.py).
    price_autolike500_day = Decimal(_get("PRICE_AUTOLIKE500_DAY", "2.00"))
    price_autolike2220_day = Decimal(_get("PRICE_AUTOLIKE2220_DAY", "14.00"))
    price_autolike720_day = Decimal(_get("PRICE_AUTOLIKE720_DAY", "14.00"))
    price_reseller_access = Decimal(_get("PRICE_RESELLER_ACCESS", "50.00"))
    price_bot_rental = Decimal(_get("PRICE_BOT_RENTAL_30D", "20.00"))
    price_vip = Decimal(_get("PRICE_VIP_30D", "15.00"))
    price_likes2k = Decimal(_get("PRICE_LIKES2K", "0.00"))
    price_like2_single = Decimal(_get("PRICE_LIKE2_SINGLE", "2.00"))
    price_like2_7d = Decimal(_get("PRICE_LIKE2_7D", "12.00"))
    price_like2_15d = Decimal(_get("PRICE_LIKE2_15D", "25.00"))
    price_like2_30d = Decimal(_get("PRICE_LIKE2_30D", "45.00"))

    # /like promete e envia 220. Não lê LIKES_QUANTITY do ambiente para evitar
    # uma variável antiga da Square (ex.: 100/200) sobrescrever o envio atual.
    likes_quantity = 220

    products = {
        "passe": Product(
            code="passe",
            title="Passe de Elite",
            description=(
                "Entrega automática do <b>Passe de Elite</b> na sua conta "
                "de Free Fire. Basta informar seu ID."
            ),
            price=price_passe,
            delivery="passe",
        ),
        "autolike220": Product(
            code="autolike220",
            title="Auto Like 220",
            description=(
                "Receba <b>220 likes por dia</b>. Você escolhe de 1 a 90 dias "
                "e o valor é calculado automaticamente."
            ),
            price=price_autolike220_day,
            delivery="autosystem_autolike",
        ),
        "autolike500": Product(
            code="autolike500",
            title="Auto Like 500",
            description=(
                "Receba aproximadamente <b>500 a 1.000 likes por dia</b>. "
                "Você escolhe de 1 a 90 dias e o valor é calculado automaticamente."
            ),
            price=price_autolike500_day,
            delivery="ffhub_autolike",
        ),
        "autolike2220": Product(
            code="autolike2220",
            title="Auto Like 2220",
            description=(
                "Receba <b>2.220 likes por dia</b>, com envio diário às "
                "<b>13:01</b> (horário de Brasília). Você escolhe de 1 a 90 dias "
                "e acompanha cada envio em Meus envios."
            ),
            price=price_autolike2220_day,
            delivery="autolike2220",
        ),
        "autolike720": Product(
            code="autolike720",
            title="Auto Like 720",
            description=(
                "Receba <b>720 likes por dia</b>, com envio diário às "
                "<b>13:01</b> (horário de Brasília). Você escolhe de 1 a 90 dias "
                "e acompanha cada envio em Meus envios."
            ),
            price=price_autolike720_day,
            delivery="autolike720",
        ),
        # REMOVIDO da venda (2026-12-15): fora do menu/catálogo/checkout.
        # A definição fica só para pedidos antigos já pagos não sumirem:
        # awaiting_id/paid/reserved continuam entregando (via kasane
        # userbot2000) e o histórico segue legível.
        "likes2k": Product(
            code="likes2k",
            title="2000 Likes",
            description=(
                "Envio instantâneo de <b>2.000 likes</b> na sua conta "
                "de Free Fire."
            ),
            price=price_likes2k,
            delivery="likesystem_2k",
        ),
        "reseller_access": Product(
            code="reseller_access",
            title="Revenda",
            description=(
                "Libera a <b>área de revendedor</b> com preços reduzidos "
                "automaticamente nos produtos elegíveis."
            ),
            price=price_reseller_access,
            delivery="reseller_access",
        ),
        "balance_topup": Product(
            code="balance_topup",
            title="Adicionar saldo",
            description="Adicione saldo à sua carteira do bot via PIX.",
            price=Decimal("0.00"),
            delivery="balance_topup",
        ),
        "bot_rental": Product(
            code="bot_rental",
            title="Alugar bot",
            description=(
                "Aluguel do Aurora System por <b>30 dias</b> para o seu grupo."
            ),
            price=price_bot_rental,
            delivery="bot_rental",
            days=30,
        ),
        "vip_access": Product(
            code="vip_access",
            title="VIP",
            description=(
                "VIP por <b>30 dias</b>: use o <code>/like</code> sem o limite "
                "semanal."
            ),
            price=price_vip,
            delivery="vip_access",
            days=30,
        ),
        # Produtos antigos mantidos para pedidos já existentes.
        "like2_single": Product(
            code="like2_single",
            title="Like2 • Envio único",
            description=(
                "Um envio pago de likes pela FFHub. "
                "Após o PIX ser aprovado, o bot solicita seu ID e envia automaticamente."
            ),
            price=price_like2_single,
            delivery="ffhub_like_once",
        ),
        "like2_7d": Product(
            code="like2_7d",
            title="Auto Like 500/1000 • 7 dias",
            description=(
                "Receba aproximadamente <b>500 a 1.000 likes por dia</b> "
                "durante <b>7 dias</b>. Após o PIX ser aprovado, o bot solicita "
                "seu ID e inicia os envios automáticos."
            ),
            price=price_like2_7d,
            delivery="ffhub_autolike",
            days=7,
        ),
        "like2_15d": Product(
            code="like2_15d",
            title="Auto Like 500/1000 • 15 dias",
            description=(
                "Receba aproximadamente <b>500 a 1.000 likes por dia</b> "
                "durante <b>15 dias</b>. Após o PIX ser aprovado, o bot solicita "
                "seu ID e inicia os envios automáticos."
            ),
            price=price_like2_15d,
            delivery="ffhub_autolike",
            days=15,
        ),
        "like2_30d": Product(
            code="like2_30d",
            title="Auto Like 500/1000 • 30 dias",
            description=(
                "Receba aproximadamente <b>500 a 1.000 likes por dia</b> "
                "durante <b>30 dias</b>. Após o PIX ser aprovado, o bot solicita "
                "seu ID e inicia os envios automáticos."
            ),
            price=price_like2_30d,
            delivery="ffhub_autolike",
            days=30,
        ),
        # ---- Produtos da API de produtos (presentes, diamantes, Snickers) ----
        "gift": Product(
            code="gift",
            title="Presente Free Fire",
            description=(
                "Envio de presentes do catálogo direto para a conta "
                "informada pelo ID."
            ),
            # Preço dinâmico: custo do catálogo + margem (/margem).
            price=Decimal("0.00"),
            delivery="api_gift",
        ),
        "snickers": Product(
            code="snickers",
            title="Código Snickers",
            description=(
                "Resgate do código Snickers na sua conta usando o "
                "<b>token Rewards</b>."
            ),
            price=Decimal(_get("PRICE_SNICKERS", "5.00")),
            delivery="api_snickers",
        ),
    }
    # Preços unificados de diamantes já usados nos sistemas do Yosh;
    # 2290 sem referência conhecida: proporcional entre 2120 e 4360.
    _preco_dima_padrao = {
        200: "8.50", 620: "20.00", 930: "33.00", 1040: "36.00",
        2120: "68.00", 2290: "72.00", 4360: "135.00", 5300: "169.00",
        9800: "290.00", 11200: "295.00", 22400: "595.00",
    }
    for qty in DIAMOND_PACKS:
        code = diamond_code(qty)
        products[code] = Product(
            code=code,
            title=f"{qty:,} Diamantes".replace(",", "."),
            description=(
                f"Recarga de <b>{qty:,} diamantes</b> usando o "
                "<b>token Rewards</b> da sua conta."
            ).replace(",", "."),
            price=Decimal(_get(f"PRICE_DIAMONDS_{qty}", _preco_dima_padrao.get(qty, "10.00"))),
            delivery="api_diamonds",
            days=0,
        )

    return Config(
        bot_token=_get("BOT_TOKEN", required=True),
        admin_ids=_get_int_list("ADMIN_IDS") or [8204579375, 8669377135],
        api_base_url=_get("API_BASE_URL", "https://fluxggx.squareweb.app"),
        autolike_api_key=_get("AUTOLIKE_API_KEY", ""),
        likes_api_base_url=_get(
            "LIKES_API_BASE_URL", "https://likespainel.squareweb.app"
        ),
        likes_api_key=_get("LIKES_API_KEY", required=True),
        likes_quantity=likes_quantity,
        autosystem_base_url=_get(
            "AUTOSYSTEM_BASE_URL", "https://autolikesystem.com.br"
        ),
        autosystem_api_key=_get("AUTOSYSTEM_API_KEY", ""),
        passe_api_key=_get("PASSE_API_KEY", ""),
        ffhub_base_url=_get("FFHUB_BASE_URL", "https://ffhub-shop.shardweb.app"),
        ffhub_api_key=_get("FFHUB_API_KEY", ""),
        kasane_url=_get("KASANE_URL", "https://autolikesystem.com.br"),
        bottg_service_key=_get("BOTTG_SERVICE_KEY", ""),
        ls_base_url=_get(
            "LS_BASE_URL", "https://likesystem.squareweb.app"
        ),
        ls_usuario=_get("LS_USUARIO", ""),
        ls_senha=_get("LS_SENHA", ""),
        default_region=_get("DEFAULT_REGION", "BR"),
        mp_access_token=_get("MERCADOPAGO_ACCESS_TOKEN", ""),
        mp_webhook_secret=_get("MERCADOPAGO_WEBHOOK_SECRET", ""),
        efi_client_id=_get("EFI_CLIENT_ID", ""),
        efi_client_secret=_get("EFI_CLIENT_SECRET", ""),
        efi_pix_key=_get("EFI_PIX_KEY", ""),
        efi_cert_path=_get("EFI_CERT_PATH", ""),
        efi_cert_pem_base64=_get("EFI_CERT_PEM_BASE64", ""),
        efi_sandbox=_get("EFI_SANDBOX", "false").lower() in {"1", "true", "yes", "on"},
        efi_webhook_token=_get("EFI_WEBHOOK_TOKEN", ""),
        # Sem default: anunciar uma URL de webhook errada ao Mercado Pago é
        # pior que não anunciar. Sem a env, o bot avisa no boot e o Pix
        # continua pelo polling/"Já paguei".
        webhook_public_url=_get("WEBHOOK_PUBLIC_URL", ""),
        webhook_host=_get("WEBHOOK_HOST", "0.0.0.0"),
        # Square Cloud injeta a porta via PORT em deploys de site; usamos como fallback
        webhook_port=int(_get("WEBHOOK_PORT", _get("PORT", "8080"))),
        db_path=_get("DB_PATH", str(BASE_DIR / "data" / "bot.db")),
        shop_name=_get("SHOP_NAME", "Aurora System"),
        support_username=_get("SUPPORT_USERNAME", "@seu_suporte"),
        menu_banner=_get("MENU_BANNER", str(BASE_DIR / "assets" / "menu.gif")),
        products=products,
    )
