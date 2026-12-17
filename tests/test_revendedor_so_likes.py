"""Revendedor: desconto SÓ nos likes 220/500/720/2220 (Yosh 2026-12-17).

Mock total: sem rede, sem compra/Pix/envio real.
"""
from __future__ import annotations

import asyncio
import os
from decimal import Decimal

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")
os.environ.setdefault("LIKES_API_KEY", "teste-mock")

import pytest

from app.catalog import (
    LIKES_COM_DESCONTO_REVENDEDOR,
    gift_price_for_user,
    price_for_user,
    produto_tem_desconto_revendedor,
    resolve_products,
)
from app.config import load_config
from app.database import Database
from app.produtos_loja import price_cents_for
from app.services.kasane_products import KasaneProduct

REVENDEDOR = 111
NORMAL = 222

# Preços live conferidos no banco do Bottg (dono pode trocar no painel).
PRECOS_LIVE = {
    "autolike220": "0.30",
    "autolike500": "3.00",
    "autolike720": "3.00",
    "autolike2220": "10.00",
}
NAO_LIKES = (
    "passe", "vip_access", "bot_rental", "reseller_access",
    "balance_topup", "gift", "snickers", "dima_200",
    "like2_single", "like2_7d", "likes2k",
)


@pytest.fixture()
def cenario(tmp_path):
    async def montar():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        await db.activate_reseller(REVENDEDOR)
        await db.set_owner_setting("RESELLER_DISCOUNT_PERCENT", "20")
        for code, preco in PRECOS_LIVE.items():
            await db.set_price(code, preco)
        produtos = await resolve_products(load_config(), db)
        return db, produtos

    return asyncio.run(montar())


def test_constante_central_so_os_quatro_likes():
    assert LIKES_COM_DESCONTO_REVENDEDOR == {
        "autolike220", "autolike500", "autolike720", "autolike2220",
    }
    for code in NAO_LIKES:
        assert not produto_tem_desconto_revendedor(code), code


@pytest.mark.parametrize(
    "code,esperado",
    [
        ("autolike220", "0.24"),
        ("autolike500", "2.40"),
        ("autolike720", "2.40"),
        ("autolike2220", "8.00"),
    ],
)
def test_revendedor_desconto_exato_nos_likes(cenario, code, esperado):
    db, produtos = cenario
    preco, eh_rev, desconto = asyncio.run(
        price_for_user(db, produtos[code], REVENDEDOR)
    )
    assert eh_rev and desconto == Decimal("20")
    assert preco == Decimal(esperado)


@pytest.mark.parametrize("code", NAO_LIKES)
def test_revendedor_sem_desconto_fora_dos_likes(cenario, code):
    db, produtos = cenario
    rp = produtos.get(code)
    if rp is None:
        pytest.skip(f"{code} fora do catálogo")
    preco, eh_rev, desconto = asyncio.run(price_for_user(db, rp, REVENDEDOR))
    assert eh_rev and desconto == Decimal("0")
    assert preco == rp.price


@pytest.mark.parametrize("code", list(PRECOS_LIVE) + list(NAO_LIKES))
def test_normal_sem_desconto_em_nada(cenario, code):
    db, produtos = cenario
    rp = produtos.get(code)
    if rp is None:
        pytest.skip(f"{code} fora do catálogo")
    preco, eh_rev, desconto = asyncio.run(price_for_user(db, rp, NORMAL))
    assert not eh_rev and desconto == Decimal("0")
    assert preco == rp.price


def test_presente_revendedor_preco_normal(cenario):
    db, _ = cenario
    preco_rev, eh_rev, desconto = asyncio.run(
        gift_price_for_user(db, "gift-x", Decimal("10.00"), REVENDEDOR)
    )
    preco_normal, _, _ = asyncio.run(
        gift_price_for_user(db, "gift-x", Decimal("10.00"), NORMAL)
    )
    assert eh_rev and desconto == Decimal("0")
    assert preco_rev == preco_normal == Decimal("13.00")  # custo + 30%


@pytest.mark.parametrize("tipo", ["passe", "dima", "item", "pacote", "ninja"])
def test_loja_kasane_revendedor_preco_normal(cenario, tipo):
    db, _ = cenario
    produto = KasaneProduct(
        chave=f"{tipo}-x", tipo=tipo, nome="X",
        quantidade=100 if tipo == "dima" else None,
        categoria="", subcategoria="", custo_centavos=1000,
        divergente=False,
    )
    cents_rev = asyncio.run(price_cents_for(db, produto, REVENDEDOR))
    cents_normal = asyncio.run(price_cents_for(db, produto, NORMAL))
    assert cents_rev == cents_normal and cents_rev > 0


def test_percentual_do_dono_preservado_e_editavel(cenario):
    db, produtos = cenario
    asyncio.run(db.set_owner_setting("RESELLER_DISCOUNT_PERCENT", "10"))
    preco, _, desconto = asyncio.run(
        price_for_user(db, produtos["autolike2220"], REVENDEDOR)
    )
    assert desconto == Decimal("10") and preco == Decimal("9.00")
    # E continua sem desconto fora dos likes com qualquer percentual.
    preco_passe, _, desconto_passe = asyncio.run(
        price_for_user(db, produtos["passe"], REVENDEDOR)
    )
    assert desconto_passe == Decimal("0")
    assert preco_passe == produtos["passe"].price
