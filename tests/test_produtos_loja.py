"""Testes mock da loja de produtos (kasane) — sem rede real, sem compra real."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from app.database import Database
from app.produtos_loja import (
    PRODUCT_CODE,
    default_price_cents,
    executar_compra,
    mask_destino,
    price_cents_for,
    refund_order,
    round_up_90,
)
from app.services.kasane_products import KasaneProduct, KasaneProductsApi

USER = 4242
OWNER = 999
TOKEN = "TOKEN-SECRETO-1234567890"


def product(tipo="item", custo=1000, chave="item-x", nome="Item X"):
    return KasaneProduct(
        chave=chave,
        tipo=tipo,
        nome=nome,
        quantidade=620 if tipo == "dima" else None,
        categoria="Skins",
        subcategoria="",
        custo_centavos=custo,
        divergente=False,
    )


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.messages.append((int(chat_id), text))
        return SimpleNamespace(message_id=1)


class FakeApi:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def executar(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


def make_db(tmp_path):
    db = Database(str(tmp_path / "bot.db"))
    asyncio.run(db.connect())
    return db


async def make_order(db, *, amount="14.90", balance_cents=10000):
    await db.credit_wallet(USER, balance_cents, description="seed")
    order_id = await db.create_order(
        user_id=USER,
        product_code=PRODUCT_CODE,
        game_id=mask_destino(TOKEN, "token"),
        amount=amount,
        metadata=json.dumps(
            {
                "chave": "item-x",
                "tipo": "item",
                "nome": "Item X",
                "tipo_destino": "token",
                "destino_mascarado": mask_destino(TOKEN, "token"),
                "custo_centavos": 1000,
            }
        ),
        paid_with="balance",
    )
    await db.transition_order_status(order_id, "pending", "sending")
    cents = int(float(amount) * 100)
    ok, remaining, already = await db.spend_wallet_once(
        USER, cents, order_id=order_id, description="Produto • Item X"
    )
    assert ok and not already
    return await db.get_order(order_id), remaining


def run_compra(db, api, bot, order):
    return asyncio.run(
        executar_compra(
            db=db,
            api=api,
            bot=bot,
            config=SimpleNamespace(admin_ids=[OWNER]),
            order=order,
            destino=TOKEN,
            tipo_destino="token",
            max_attempts=5,
            poll_delay=0,
            sleep=lambda _: asyncio.sleep(0),
        )
    )


# ---------- preços padrão ----------
def test_precos_padrao():
    assert default_price_cents(product("passe", custo=300)) == 500
    assert default_price_cents(product("ninja", custo=900)) == 2500
    # diamantes: custo+40% arredondado ,90
    assert default_price_cents(product("dima", custo=1000)) == 1490
    assert default_price_cents(product("dima", custo=500)) == 790
    # itens/pacotes: custo+40% mínimo +R$2, ,90
    assert default_price_cents(product("item", custo=1000)) == 1490
    assert default_price_cents(product("item", custo=100)) == 390  # 100+200=300 -> 390
    assert default_price_cents(product("pacote", custo=2000)) == 2890
    assert round_up_90(1490) == 1490
    assert round_up_90(1491) == 1590


def test_preco_ajuste_dono_e_desativar(tmp_path):
    db = make_db(tmp_path)
    p = product()
    assert asyncio.run(price_cents_for(db, p, USER)) == 1490
    asyncio.run(db.set_owner_setting("KASANE_PROD_PRICE_item-x", "9.90"))
    assert asyncio.run(price_cents_for(db, p, USER)) == 990
    asyncio.run(db.set_owner_setting("KASANE_PROD_OFF_item-x", "1"))
    assert asyncio.run(price_cents_for(db, p, USER)) is None
    asyncio.run(db.set_owner_setting("KASANE_PROD_OFF_item-x", ""))
    asyncio.run(db.set_owner_setting("KASANE_CAT_OFF_item", "1"))
    assert asyncio.run(price_cents_for(db, p, USER)) is None
    divergente = KasaneProduct(**{**p.__dict__, "divergente": True})
    asyncio.run(db.set_owner_setting("KASANE_CAT_OFF_item", ""))
    assert asyncio.run(price_cents_for(db, divergente, USER)) is None


# ---------- compra: sucesso cobra 1x ----------
def test_sucesso_cobra_uma_vez(tmp_path):
    db = make_db(tmp_path)
    order, remaining = asyncio.run(make_order(db))
    assert remaining == 10000 - 1490
    # débito repetido do mesmo pedido não cobra de novo
    ok, balance, already = asyncio.run(
        db.spend_wallet_once(USER, 1490, order_id=order["id"])
    )
    assert ok and already and balance == remaining

    api = FakeApi([(200, {"status": "concluido", "pedido_id": "k1",
                           "produto_nome": "Item X", "codigo_entrega": "ABC-123"})])
    bot = FakeBot()
    assert run_compra(db, api, bot, order) == "delivered"
    assert asyncio.run(db.get_balance_cents(USER)) == remaining
    assert asyncio.run(db.get_order(order["id"]))["status"] == "delivered"
    assert any("ABC-123" in text for _, text in bot.messages)
    assert api.calls[0]["chave_idempotencia"] == f"bottg-{order['id']}"


def test_falha_devolve_uma_vez(tmp_path):
    db = make_db(tmp_path)
    order, remaining = asyncio.run(make_order(db))
    api = FakeApi([(200, {"status": "destino_invalido"})])
    bot = FakeBot()
    assert run_compra(db, api, bot, order) == "refunded"
    assert asyncio.run(db.get_balance_cents(USER)) == 10000
    # devolução repetida não credita de novo
    asyncio.run(refund_order(db, order, "de novo"))
    assert asyncio.run(db.get_balance_cents(USER)) == 10000


def test_202_polling_mesma_chave_ate_terminal(tmp_path):
    db = make_db(tmp_path)
    order, _ = asyncio.run(make_order(db))
    api = FakeApi([
        (202, {"status": "processando"}),
        (429, {"status": "fila_cheia"}),
        (200, {"status": "concluido", "produto_nome": "Item X"}),
    ])
    assert run_compra(db, api, FakeBot(), order) == "delivered"
    chaves = {c["chave_idempotencia"] for c in api.calls}
    assert chaves == {f"bottg-{order['id']}"}
    assert len(api.calls) == 3


def test_incerto_sem_devolucao_e_avisa_dono(tmp_path):
    db = make_db(tmp_path)
    order, remaining = asyncio.run(make_order(db))
    api = FakeApi([(200, {"status": "incerto"})])
    bot = FakeBot()
    assert run_compra(db, api, bot, order) == "review"
    assert asyncio.run(db.get_balance_cents(USER)) == remaining  # não devolveu
    assert asyncio.run(db.get_order(order["id"]))["status"] == "review"
    assert any(chat == OWNER for chat, _ in bot.messages)
    assert any(chat == USER and "análise" in text for chat, text in bot.messages)


def test_token_ausente_de_log_e_pedido(tmp_path, caplog):
    db = make_db(tmp_path)
    order, _ = asyncio.run(make_order(db))
    api = FakeApi([(200, {"status": "concluido", "produto_nome": "Item X"})])
    with caplog.at_level(logging.DEBUG):
        assert run_compra(db, api, FakeBot(), order) == "delivered"
    assert TOKEN not in caplog.text
    saved = asyncio.run(db.get_order(order["id"]))
    assert TOKEN not in json.dumps(saved)
    assert saved["game_id"] == mask_destino(TOKEN, "token")


# ---------- handler de confirmação: toque duplo e saldo insuficiente ----------
class FakeState:
    def __init__(self, data):
        self.data = dict(data)

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def set_state(self, state):
        self.state = state

    async def clear(self):
        self.data = {}


class FakeMessage:
    animation = photo = document = video = None

    def __init__(self):
        self.edits = []

    async def edit_text(self, text, reply_markup=None):
        self.edits.append(text)
        return self

    async def answer(self, text, reply_markup=None):
        self.edits.append(text)
        return self


class FakeQuery:
    def __init__(self):
        self.from_user = SimpleNamespace(id=USER)
        self.message = FakeMessage()
        self.data = "kp:confirm"
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


class FakeCatalogApi(FakeApi):
    def __init__(self, results):
        super().__init__(results)
        self.p = product()

    async def catalog(self, cliente_ref, force=False):
        return [self.p]


def confirm_setup(tmp_path, balance_cents):
    from app.handlers.produtos import cb_confirm

    db = make_db(tmp_path)
    if balance_cents:
        asyncio.run(db.credit_wallet(USER, balance_cents, description="seed"))
    api = FakeCatalogApi([(200, {"status": "concluido", "produto_nome": "Item X"})])
    state = FakeState(
        {
            "produto_ref": api.p.ref,
            "destino": TOKEN,
            "tipo_destino": "token",
            "preco_centavos": 1490,
            "order_id": None,
        }
    )
    kwargs = dict(
        state=state,
        db=db,
        config=SimpleNamespace(admin_ids=[OWNER]),
        bot=FakeBot(),
        kasane_produtos=api,
    )
    return cb_confirm, db, api, state, kwargs


def test_saldo_insuficiente_nao_chama_kasane(tmp_path):
    cb_confirm, db, api, state, kwargs = confirm_setup(tmp_path, 100)
    asyncio.run(cb_confirm(FakeQuery(), **kwargs))
    assert api.calls == []
    assert asyncio.run(db.count_orders()) == 0
    assert asyncio.run(db.get_balance_cents(USER)) == 100


def test_toque_duplo_um_pedido_um_debito(tmp_path):
    cb_confirm, db, api, state, kwargs = confirm_setup(tmp_path, 10000)

    async def double_tap():
        await asyncio.gather(
            cb_confirm(FakeQuery(), **kwargs),
            cb_confirm(FakeQuery(), **kwargs),
        )
        await asyncio.sleep(0.2)  # deixa a task de execução terminar

    asyncio.run(double_tap())
    assert asyncio.run(db.count_orders()) == 1
    assert asyncio.run(db.get_balance_cents(USER)) == 10000 - 1490
    assert len(api.calls) == 1
    order = asyncio.run(db.recent_orders(limit=1))[0]
    assert TOKEN not in json.dumps(order)
    assert order["status"] == "delivered"


# ---------- catálogo: cache TTL ----------
def test_catalogo_cache_ttl():
    api = KasaneProductsApi("https://exemplo.invalid", "chave")
    fetches = []

    async def fake_fetch(cliente_ref):
        fetches.append(cliente_ref)
        return [product()]

    api._fetch_catalog = fake_fetch
    asyncio.run(api.catalog("tg-1"))
    asyncio.run(api.catalog("tg-2"))
    asyncio.run(api.catalog("tg-1", force=True))  # dentro do intervalo mínimo
    assert len(fetches) == 1


# ---------- port /liberar registrado + bug store.py ----------
def test_liberar_portado_registrado():
    from aiogram import Dispatcher

    from app.handlers import register_handlers

    dp = Dispatcher()
    register_handlers(dp)
    names = {router.name for router in dp.sub_routers}
    assert "hublike" in names
    assert "produtos" in names


def test_store_checkout_likes2k_cinco_valores(monkeypatch):
    from decimal import Decimal

    from app.handlers import store

    rp = SimpleNamespace(
        code="likes2k",
        title="2000 Likes",
        price=Decimal("5.00"),
        stock=-1,
        service_ready=True,
        available=True,
        product=SimpleNamespace(days=0, delivery="likesystem_2k"),
    )

    async def fake_resolve(config, db, code):
        return rp

    class FakeDb:
        async def is_reseller(self, user_id):
            return False

    monkeypatch.setattr(store, "resolve_product", fake_resolve)
    details = asyncio.run(
        store._checkout_details(FakeDb(), SimpleNamespace(), USER, "likes2k", "")
    )
    amount, description, game_id, days, metadata = details  # era o ValueError
    assert amount == Decimal("5.00") and metadata == "{}"


def test_menu_produtos_tem_loja():
    from app.keyboards.inline import products_menu

    callbacks = {
        button.callback_data
        for row in products_menu().inline_keyboard
        for button in row
    }
    assert "kp:menu" in callbacks
    # nada do que já existia foi removido
    assert {"shop:auto220", "shop:likes2k", "shop:more"} <= callbacks


# ---------- preço de diamantes: /preco antigo vale na loja ----------
def test_preco_dima_antigo_vale_na_loja(tmp_path):
    from app.produtos_loja import set_dima_price

    db = make_db(tmp_path)
    p = KasaneProduct(
        chave="dima:200", tipo="dima", nome="200 diamantes", quantidade=200,
        categoria="", subcategoria="", custo_centavos=700, divergente=False,
    )
    # sem ajuste: fórmula custo+40% ,90
    assert asyncio.run(price_cents_for(db, p, USER)) == 990
    # preço já salvo pelo /preco dima200 antigo (product_settings dima_200)
    asyncio.run(db.set_price("dima_200", "8.50"))
    assert asyncio.run(price_cents_for(db, p, USER)) == 850
    # /preco novo grava nos dois lugares e a loja mostra na hora
    asyncio.run(set_dima_price(db, 200, "9.00"))
    assert asyncio.run(price_cents_for(db, p, USER)) == 900
    legacy = asyncio.run(db.get_product_setting("dima_200"))
    assert legacy["price"] == "9.00"
    assert asyncio.run(db.get_owner_setting("KASANE_PROD_PRICE_dima:200")) == "9.00"
    # persiste após restart (reabre o mesmo banco)
    db2 = Database(str(tmp_path / "bot.db"))
    asyncio.run(db2.connect())
    assert asyncio.run(price_cents_for(db2, p, USER)) == 900
    # reset volta à fórmula nos dois lugares
    asyncio.run(set_dima_price(db, 200, None))
    assert asyncio.run(price_cents_for(db, p, USER)) == 990
