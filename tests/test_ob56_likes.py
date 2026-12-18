"""Trava OB56 dos likes (Yosh, 2026-12-16): aviso, sem envio/débito.

Mocks apenas: nenhum envio real, nenhum Pix. A suíte existente roda
religada (conftest API_RELIGADA=1); aqui cada teste desliga a
variável para provar a trava, e um teste prova o religar.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from app import ob56
from app.catalog import resolve_products
from app.config import load_config
from app.database.db import BRAZIL_TZ, Database
from app.delivery import DeliveryService
from app.handlers.paid_autolike import Like2kFailure, deliver_likesystem_2k
from app.handlers.store import _checkout_details
from app.ob56 import (
    AVISO_OB56,
    Ob56LikesMiddleware,
    eh_callback_like,
    eh_comando_like,
    eh_produto_loja_like,
    likes_desligados,
)


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


@pytest.fixture()
def trava(monkeypatch):
    """Trava ativa: sem API_RELIGADA (relógio real já passou da virada)."""
    monkeypatch.delenv("API_RELIGADA", raising=False)
    assert likes_desligados() is True


# ---------------------------------------------------------------------------
# Relógio / religar
# ---------------------------------------------------------------------------
def test_relogio_virada_e_religar():
    antes = datetime(2026, 12, 15, 23, 59, tzinfo=BRAZIL_TZ)
    virada = datetime(2026, 12, 16, 0, 0, tzinfo=BRAZIL_TZ)
    depois = datetime(2026, 12, 20, 13, 1, tzinfo=BRAZIL_TZ)
    assert likes_desligados(antes, env={}) is False
    assert likes_desligados(virada, env={}) is True
    assert likes_desligados(depois, env={}) is True
    # Nunca religa sozinha; só API_RELIGADA=1 (env + restart).
    assert likes_desligados(depois, env={"API_RELIGADA": "0"}) is True
    assert likes_desligados(depois, env={"API_RELIGADA": ""}) is True
    assert likes_desligados(depois, env={"API_RELIGADA": "1"}) is False
    # 03:00 UTC = 00:00 BRT.
    assert likes_desligados(
        datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc), env={}
    ) is True


def test_classificacao_comandos():
    for cmd in (
        "/like 12345678", "/likes 12345678", "/like2 12345678",
        "/like@Aurora_systembot 12345678",
        "/autolike 220 12345678 7", "/autolike 500 12345678 7",
        "/autolike 720 12345678 7", "/autolike 2220 12345678 7",
        "/addvip @cliente 30", "/vip add 123 30", "/vip2 add 123 30",
        "/vip2 123 30", "/liberarlike2 @cliente 5",
    ):
        assert eh_comando_like(cmd), cmd
    # Gestão/consulta e não-like continuam liberados.
    for cmd in (
        "/autolike", "/autolike list", "/autolike status 12345678",
        "/autolike cancel 12345678", "/removerid", "/vip", "/vip2",
        "/vip remove 123", "/vip2 list", "/presentes", "/diamantes",
        "/loja", "/snickers", "/start", "/menu", "12345678",
    ):
        assert not eh_comando_like(cmd), cmd


def test_classificacao_botoes():
    for data in (
        "menu:autolike", "menu:like_info",
        "shop:auto220", "shop:auto500", "shop:auto720", "shop:auto2220",
        "shop:likes2k", "shop:vip", "shop:rent", "xs:likes",
        "days:autolike220:7", "days:autolike500:7",
        "days:autolike720:7", "days:autolike2220:7",
        "dayscustom:autolike220", "dayscustom:autolike2220",
        "alreg:10:BR", "ls2k:now:10", "ls2k:reserve:10",
        "paypix:autolike220:7", "paybal:autolike500:7",
        "paybnc:autolike720:7", "paypix:autolike2220:7",
        "paybal:vip_access", "paypix:bot_rental",
        "own:ask:vip_add", "own:ask:vip2_add", "own:ask:like2",
    ):
        assert eh_callback_like(data), data
    # Não-like: diamantes/passe/presentes/saldo/revenda seguem.
    for data in (
        "kp:menu", "kp:cat:dima", "kp:cat:passe", "kp:confirm",
        "xs:gifts", "xs:dima", "xs:snickers", "shop:balance",
        "shop:reseller", "shop:giftcard", "topup:pix",
        "paypix:balance_topup:1000", "paybal:reseller_access",
        "paypix:passe:12345678", "menu:my_sends", "menu:orders",
        "own:ask:vip_remove", "alrm:list",
    ):
        assert not eh_callback_like(data), data
    # Loja kasane: só trava se aparecer produto de likes nela.
    assert eh_produto_loja_like("item", "likes220", "220 Likes")
    assert not eh_produto_loja_like("dima", "dima:620", "620 Diamantes")
    assert not eh_produto_loja_like("passe", "passe", "Passe Booyah")
    assert not eh_produto_loja_like("item", "gift:1", "Presente")


# ---------------------------------------------------------------------------
# Middleware: aviso antes do handler, handler nunca roda
# ---------------------------------------------------------------------------
def _msg(texto, chat_type="private"):
    return Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=111 if chat_type == "private" else -100, type=chat_type),
        from_user=User(id=111, is_bot=False, first_name="Cliente"),
        text=texto,
    )


def _cb(data):
    return CallbackQuery(
        id="1",
        from_user=User(id=111, is_bot=False, first_name="Cliente"),
        chat_instance="x",
        data=data,
        message=_msg("menu"),
    )


def _captura(monkeypatch):
    enviados = []

    async def fake_reply(self, text, **kwargs):
        enviados.append(text)
        return self

    async def fake_answer_msg(self, text, **kwargs):
        enviados.append(text)
        return self

    async def fake_answer_cb(self, text=None, **kwargs):
        enviados.append(text or "")
        return True

    monkeypatch.setattr(Message, "reply", fake_reply)
    monkeypatch.setattr(Message, "answer", fake_answer_msg)
    monkeypatch.setattr(CallbackQuery, "answer", fake_answer_cb)
    return enviados


def test_middleware_comando_e_botao_like_avisa_sem_handler(trava, monkeypatch):
    enviados = _captura(monkeypatch)
    mw = Ob56LikesMiddleware(db=None, config=None)
    chamou = []

    async def handler(event, data):
        chamou.append(event)
        return "ok"

    for evento in (
        _msg("/like 12345678", chat_type="supergroup"),
        _msg("/like2 12345678"),
        _cb("shop:auto220"), _cb("shop:auto500"),
        _cb("shop:auto720"), _cb("shop:auto2220"),
        _cb("paybal:autolike2220:7"), _cb("paypix:autolike220:7"),
        _cb("alreg:10:BR"), _cb("ls2k:now:10"),
    ):
        assert run(mw(handler, evento, {})) is None
    assert chamou == []  # nenhum handler rodou: sem débito/pedido/envio
    assert any("API em atualização para OB56" in t for t in enviados)
    assert any("nada foi cobrado" in t for t in enviados)


def test_middleware_nao_like_passa(trava, monkeypatch):
    _captura(monkeypatch)
    mw = Ob56LikesMiddleware(db=None, config=None)
    chamou = []

    async def handler(event, data):
        chamou.append(event)
        return "ok"

    for evento in (
        _msg("/diamantes"), _msg("/presentes"), _msg("/start"),
        _cb("kp:cat:dima"), _cb("kp:cat:passe"), _cb("shop:balance"),
        _cb("paypix:balance_topup:1000"),
    ):
        assert run(mw(handler, evento, {})) == "ok"
    assert len(chamou) == 7


def test_middleware_religada_passa_like(monkeypatch):
    monkeypatch.setenv("API_RELIGADA", "1")
    _captura(monkeypatch)
    mw = Ob56LikesMiddleware(db=None, config=None)

    async def handler(event, data):
        return "ok"

    assert run(mw(handler, _msg("/like 12345678"), {})) == "ok"
    assert run(mw(handler, _cb("shop:auto2220"), {})) == "ok"


# ---------------------------------------------------------------------------
# Banco real (tmp): nenhum débito, pedido guardado, catálogo
# ---------------------------------------------------------------------------
async def _db(tmp_path):
    import os

    os.environ.setdefault("BOT_TOKEN", "teste")
    os.environ.setdefault("LIKES_API_KEY", "teste")
    db = Database(str(tmp_path / "bot.db"))
    await db.connect()
    config = load_config()
    await db.init_product_settings(config.products)
    await db.set_owner_setting("BOTTG_SERVICE_KEY", "chave-teste")
    return db, config


def test_id_de_pedido_pago_guardado_sem_debito(trava, monkeypatch, tmp_path):
    enviados = _captura(monkeypatch)

    async def cenario():
        db, config = await _db(tmp_path)
        await db.credit_wallet(111, 5000, description="saldo teste")
        order_id = await db.create_order(
            user_id=111, product_code="autolike2220", game_id="",
            amount="14.00", plan_days=1, paid_with="balance",
        )
        await db.update_order_status(order_id, "awaiting_id")
        mw = Ob56LikesMiddleware(db=db, config=config)
        chamou = []

        async def handler(event, data):
            chamou.append(event)

        # Cliente envia o ID para ativar: aviso, nada acontece.
        await mw(handler, _msg("12345678"), {})
        order = await db.get_order(order_id)
        saldo = await db.get_balance_cents(111)
        subs = await db.autolike_subscriptions_for(user_id=111)
        await db.close()
        return chamou, order, saldo, subs

    chamou, order, saldo, subs = run(cenario())
    assert chamou == []
    assert any("API em atualização para OB56" in t for t in enviados)
    assert order["status"] == "awaiting_id"  # guardado, não ativado
    assert saldo == 5000  # nenhum débito
    assert subs == []  # nenhuma assinatura/dia criado


def test_checkout_like_nao_cria_pedido_e_passe_segue(trava, tmp_path):
    async def cenario():
        db, config = await _db(tmp_path)
        like = await _checkout_details(db, config, 111, "autolike220", "7")
        like2220 = await _checkout_details(db, config, 111, "autolike2220", "7")
        vip = await _checkout_details(db, config, 111, "vip_access", "")
        passe = await _checkout_details(db, config, 111, "passe", "12345678")
        saldo = await _checkout_details(db, config, 111, "balance_topup", "1000")
        await db.close()
        return like, like2220, vip, passe, saldo

    like, like2220, vip, passe, saldo = run(cenario())
    assert like is None and like2220 is None and vip is None
    assert passe is None  # passe legado fora de venda: callback direto não compra
    assert saldo is not None


def test_catalogo_like_indisponivel_preco_preservado(trava, tmp_path):
    async def cenario():
        db, config = await _db(tmp_path)
        await db.set_price("autolike220", "0.99")  # preço do dono
        resolved = await resolve_products(config, db)
        await db.close()
        return resolved

    r = run(cenario())
    for code in ("autolike220", "autolike500", "autolike720",
                 "autolike2220", "vip_access", "bot_rental"):
        assert not r[code].available, code
        assert "OB56" in r[code].motivo_indisponivel, code
    assert str(r["autolike220"].price) == "0.99"  # preço editado intacto
    assert r["balance_topup"].available
    assert r["reseller_access"].available


def test_catalogo_religada_volta(monkeypatch, tmp_path):
    monkeypatch.setenv("API_RELIGADA", "1")

    async def cenario():
        db, config = await _db(tmp_path)
        resolved = await resolve_products(config, db)
        await db.close()
        return resolved

    r = run(cenario())
    assert r["autolike220"].available and r["autolike2220"].available


# ---------------------------------------------------------------------------
# Entrega: VIP não ativa queimando dias; Auto Like pago fica guardado
# ---------------------------------------------------------------------------
class _FakeBot:
    def __init__(self):
        self.mensagens = []

    async def send_message(self, chat_id, text, **kwargs):
        self.mensagens.append((chat_id, text))
        return SimpleNamespace(message_id=1)

    async def delete_message(self, **kwargs):
        return True


def test_entrega_vip_e_autolike_guardados(trava, tmp_path):
    async def cenario():
        db, config = await _db(tmp_path)
        bot = _FakeBot()
        delivery = DeliveryService(
            bot, db, config, autolike=None, passe=None, ffhub_shop=None
        )
        vip_id = await db.create_order(
            user_id=111, product_code="vip_access", game_id="",
            amount="15.00", plan_days=30, paid_with="pix",
        )
        await db.update_order_status(vip_id, "paid")
        ok_vip = await delivery.fulfill_order(vip_id)
        ok_vip2 = await delivery.fulfill_order(vip_id)  # webhook repete

        auto_id = await db.create_order(
            user_id=111, product_code="autolike2220", game_id="",
            amount="14.00", plan_days=1, paid_with="pix",
        )
        await db.update_order_status(auto_id, "paid")
        ok_auto = await delivery.fulfill_order(auto_id)

        vip = await db.get_vip(111)
        vip_order = await db.get_order(vip_id)
        auto_order = await db.get_order(auto_id)
        subs = await db.autolike_subscriptions_for(user_id=111)
        await db.close()
        return ok_vip, ok_vip2, ok_auto, vip, vip_order, auto_order, subs, bot

    ok_vip, ok_vip2, ok_auto, vip, vip_order, auto_order, subs, bot = run(cenario())
    assert ok_vip is False and ok_vip2 is False
    assert vip is None  # VIP não ativou: nenhum dia queimado
    assert vip_order["status"] == "paid"  # guardado para religar
    assert ok_auto is True
    assert auto_order["status"] == "awaiting_id"  # guardado, sem ativar
    assert subs == []
    avisos = [t for _, t in bot.mensagens if "API em atualização para OB56" in t]
    assert len(avisos) == 2  # VIP (1x, sem spam) + Auto Like


def test_2k_legado_nao_envia_nem_mexe_no_pedido(trava, tmp_path):
    chamou = []

    class FakeKasane:
        configured = True

        async def userbot2000(self, uid, chave):
            chamou.append(uid)
            return SimpleNamespace(ok=True, entrou=2000)

    async def cenario():
        db, config = await _db(tmp_path)
        order_id = await db.create_order(
            user_id=111, product_code="likes2k", game_id="12345678",
            amount="30.00", paid_with="pix",
        )
        await db.update_order_status(order_id, "reserved")
        order = await db.get_order(order_id)
        try:
            await deliver_likesystem_2k(_FakeBot(), db, FakeKasane(), order, config)
            erro = None
        except Like2kFailure as exc:
            erro = exc
        depois = await db.get_order(order_id)
        saldo = await db.get_balance_cents(111)
        await db.close()
        return erro, depois, saldo

    erro, depois, saldo = run(cenario())
    assert erro is not None and erro.kind == "ob56"
    assert "API em atualização para OB56" in erro.client_text
    assert chamou == []  # nenhuma chamada de envio
    assert depois["status"] == "reserved"  # guardado, sem devolução/análise
    assert saldo == 0  # nenhum crédito/débito


def test_rodada_interna_nao_roda(trava):
    """Watchers 220/500/720/2220/2K: com a trava, nem consultam a fila."""
    import bot as bot_module

    consultas = []

    class FakeDB:
        async def due_ffhub_autolikes(self, limit=50):
            consultas.append("500")
            return []

        async def due_autosystem_autolikes(self, limit=50):
            consultas.append("220")
            return []

        async def due_autolike2220(self, limit=50):
            consultas.append("2220")
            return []

        async def due_autolike720(self, limit=50):
            consultas.append("720")
            return []

        async def reserved_likesystem_orders(self, limit=50):
            consultas.append("2k")
            return []

    api = SimpleNamespace(configured=True, enabled=True)

    async def cenario():
        tarefas = [
            asyncio.create_task(bot_module.watch_ffhub_autolikes(None, FakeDB(), api)),
            asyncio.create_task(bot_module.watch_autosystem_autolikes(None, FakeDB(), api)),
            asyncio.create_task(bot_module.watch_legado_2000_reserved(None, FakeDB(), api)),
            asyncio.create_task(bot_module.watch_autolike1301(None, FakeDB(), object(), object())),
        ]
        await asyncio.sleep(0.2)
        for t in tarefas:
            t.cancel()
        await asyncio.gather(*tarefas, return_exceptions=True)

    run(cenario())
    assert consultas == []  # nenhuma rodada, nenhum dia descontado
