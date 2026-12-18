"""Auditoria de envios Bottg (Modelo 3): tudo mock, nenhum envio real.

Cobre: watcher 720/2220 reconcilia ja_existia+dia_descontado sem loop,
/like2 timeout/incerto não devolve crédito/slot + chave determinística,
avulso 500 claim/chave/delta0/parcial proporcional, ativação claim
atômico + bloqueio mesmo ID+plano de outro usuário, fallback TypeError
não re-dispara (inspect), 2220 passa region, Scarpe não repete POST de
envio com sessão vencida + contador não dobra, exceção por assinatura
não aborta lote 220/500, delta0 não desconta dia.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest

import bot as bot_module
from app.database.db import BRAZIL_TZ
from app.handlers import likes as likes_handler
from app.handlers import paid_autolike as paid
from app.services.autolike2220 import (
    TZ_BRT,
    Orquestrador2220,
    ensure_schema as ensure_2220,
)
from app.services.kasane_etapas import EtapaResult, InfoResult
from app.services.likesystem import LikeSystemScarpe


def run(coro):
    return asyncio.run(coro)


class Msg:
    def __init__(self, text="", user_id=111):
        self.text = text
        self.from_user = SimpleNamespace(id=user_id)
        self.chat = SimpleNamespace(type="private", id=user_id)
        self.bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="bot"))
        )
        self.replies = []
        self.edits = []

    async def reply(self, text, reply_markup=None):
        self.replies.append(text)
        return self

    async def answer(self, text, reply_markup=None):
        self.replies.append(text)
        return self

    async def edit_text(self, text, reply_markup=None):
        self.edits.append(text)
        return self

    async def delete(self):
        return True


# ── watcher 720/2220: ja_existia + dia_descontado reconcilia ──────────

def _resultado_ja_existia():
    hoje = datetime.now(BRAZIL_TZ).date().isoformat()
    return SimpleNamespace(
        dia_descontado=True, ja_existia=True, data_brt=hoje,
        nick=None, antes=1000, depois=1720, total=720,
        to_dict=lambda: {"ja_existia": True},
    )


class WatcherDB:
    def __init__(self, last_sent_at):
        self.sub = {
            "id": 5, "user_id": 111, "game_id": "123456789",
            "order_id": 9, "status": "active",
            "next_send_at": int(time.time()) - 60,
            "last_sent_at": last_sent_at,
        }
        self.finishes = []
        self._due = True

    async def due_autolike2220(self, limit=50):
        return []

    async def due_autolike720(self, limit=50):
        if self._due:
            self._due = False
            return [dict(self.sub)]
        return []

    async def is_autolike_active(self, sub_id):
        return True

    async def get_autolike_subscription(self, sub_id):
        return dict(self.sub)

    async def finish_autolike720_day(self, sub_id, *, dia_descontado, **kw):
        self.finishes.append(dia_descontado)
        self.sub["next_send_at"] = int(time.time()) + 86400
        return dict(self.sub)

    async def finish_autolike2220_day(self, sub_id, *, dia_descontado, **kw):
        return await self.finish_autolike720_day(
            sub_id, dia_descontado=dia_descontado, **kw
        )

    async def update_order_status(self, *a):
        return True


def _roda_watcher(db):
    orq = SimpleNamespace(
        executar_rodada=AsyncMock(return_value=[_resultado_ja_existia()])
    )

    async def cenario():
        task = asyncio.create_task(
            bot_module.watch_autolike1301(None, db, orq, orq)
        )
        await asyncio.sleep(0.2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    run(cenario())
    return orq


def test_watcher_reconcilia_dia_nao_aplicado_uma_vez():
    # aplicar_dia falhou: last_sent é de ontem, next continua devido.
    db = WatcherDB(last_sent_at=int(time.time()) - 86400)
    _roda_watcher(db)
    assert db.finishes == [True]  # aplica o dia que faltou, uma vez só


def test_watcher_ja_aplicado_so_avanca_janela_sem_dobrar_dia():
    db = WatcherDB(last_sent_at=int(time.time()))
    _roda_watcher(db)
    assert db.finishes == [False]  # não soma dia de novo


# ── exceção por assinatura não aborta lote 220/500; TypeError 1x ──────

class LoteDB:
    def __init__(self):
        self.reservas = []
        self.retries = []

    async def due_ffhub_autolikes(self, limit=50):
        return [
            {"id": 1, "game_id": "111111111", "user_id": 1},
            {"id": 2, "game_id": "222222222", "user_id": 2},
        ]

    due_autosystem_autolikes = due_ffhub_autolikes

    async def is_autolike_active(self, sub_id):
        return True

    async def reserve_ffhub_autolike_attempt(self, sub_id):
        self.reservas.append(sub_id)

    async def retry_ffhub_autolike_later(self, sub_id, **kw):
        self.retries.append(sub_id)


def _roda_lote(coro):
    async def cenario():
        task = asyncio.create_task(coro)
        await asyncio.sleep(0.3)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    run(cenario())


def test_lote500_typeerror_interno_nao_redispara_e_lote_segue():
    chamadas = []

    class Api500:
        configured = True

        async def send_paid_likes(self, game_id, chave_idempotencia=None):
            chamadas.append(game_id)
            if game_id == "111111111":
                raise TypeError("erro de dentro, já despachado")
            return SimpleNamespace(
                ok=False, status=400, data={}, error="recusado"
            )

    db = LoteDB()
    bot_fake = SimpleNamespace(send_message=AsyncMock())
    _roda_lote(bot_module.watch_ffhub_autolikes(bot_fake, db, Api500()))
    # 1 chamada por assinatura (sem fallback re-disparando) e a segunda
    # assinatura foi processada apesar da exceção da primeira.
    assert chamadas == ["111111111", "222222222"]
    assert db.retries == [2]


def test_lote220_excecao_nao_aborta_e_sem_kwarg_nao_redispara():
    chamadas = []

    class Api220:
        enabled = True

        async def send_like(self, game_id, quantity=220, region="BR"):
            # Sem chave_idempotencia na assinatura: inspect decide antes.
            chamadas.append(game_id)
            if game_id == "111111111":
                raise RuntimeError("boom")
            return SimpleNamespace(
                ok=False, status=400, data={}, error="recusado"
            )

    db = LoteDB()
    bot_fake = SimpleNamespace(send_message=AsyncMock())
    _roda_lote(
        bot_module.watch_autosystem_autolikes(bot_fake, db, Api220())
    )
    assert chamadas == ["111111111", "222222222"]
    assert db.retries == [2]


# ── /like2: timeout/incerto não devolve crédito/slot ──────────────────

def _like2(monkeypatch, resultado_ou_excecao):
    monkeypatch.setattr(
        likes_handler, "resolve_owner_id", AsyncMock(return_value=None)
    )
    db = SimpleNamespace(
        is_vip2=AsyncMock(return_value=False),
        get_like2_credits=AsyncMock(return_value=3),
        consume_like2_credit=AsyncMock(return_value=True),
        refund_like2_credit=AsyncMock(),
        acquire_vip2_slot=AsyncMock(return_value=(True, 0)),
        release_vip2_slot=AsyncMock(),
        complete_vip2_slot=AsyncMock(),
    )
    chamadas = []

    class Api:
        configured = True

        async def send_paid_likes(self, game_id, chave_idempotencia=None):
            chamadas.append((game_id, chave_idempotencia))
            if isinstance(resultado_ou_excecao, Exception):
                raise resultado_ou_excecao
            return resultado_ou_excecao

    msg = Msg(user_id=777)
    run(likes_handler.cmd_like2(
        msg,
        SimpleNamespace(args="123456789"),
        db,
        SimpleNamespace(admin_ids=[]),
        Api(),
        SimpleNamespace(),
    ))
    return db, chamadas


def test_like2_timeout_nao_devolve_credito_e_chave_deterministica(monkeypatch):
    db, chamadas = _like2(monkeypatch, asyncio.TimeoutError())
    db.refund_like2_credit.assert_not_awaited()
    hoje = datetime.now(BRAZIL_TZ).date().isoformat()
    assert chamadas == [
        ("123456789", f"bottg-like2:777:123456789:{hoje}:credito")
    ]


def test_like2_incerto_nao_devolve_credito(monkeypatch):
    resultado = SimpleNamespace(
        ok=False, status=0, data={"delivery_unknown": True}, error="x"
    )
    db, _ = _like2(monkeypatch, resultado)
    db.refund_like2_credit.assert_not_awaited()


def test_like2_falha_provada_devolve_credito(monkeypatch):
    resultado = SimpleNamespace(
        ok=False, status=400, data={}, error="recusado"
    )
    db, _ = _like2(monkeypatch, resultado)
    db.refund_like2_credit.assert_awaited_once()


# ── avulso 500: claim, chave, delta0, parcial proporcional ───────────

def _avulso(delta_antes, delta_depois, *, claim=True, amount="10.00"):
    order = {
        "id": 42, "user_id": 111, "product_code": "like500",
        "status": "awaiting_id", "amount": amount, "game_id": None,
    }
    db = SimpleNamespace(
        get_awaiting_id_order=AsyncMock(return_value=dict(order)),
        set_order_game_id=AsyncMock(),
        transition_order_status=AsyncMock(return_value=claim),
        get_order=AsyncMock(return_value=dict(order, status="sending")),
        update_order_status=AsyncMock(),
        decrement_stock=AsyncMock(),
        credit_wallet=AsyncMock(return_value=0),
        get_user_language=AsyncMock(return_value="pt"),
    )
    chamadas = []

    class Api:
        async def send_paid_likes(
            self, uid, region=None, chave_idempotencia=None
        ):
            chamadas.append((uid, chave_idempotencia))
            return SimpleNamespace(
                ok=True, status=200, error="",
                data={
                    "nickname": "X", "likes_before": delta_antes,
                    "likes_after": delta_depois,
                },
            )

    api_orders = SimpleNamespace(
        handle_failure=AsyncMock(), refund_to_wallet=AsyncMock()
    )
    config = SimpleNamespace(products={
        "like500": SimpleNamespace(delivery="ffhub_like_once", days=0)
    })
    kasane = SimpleNamespace(
        info=AsyncMock(return_value=InfoResult(indisponivel=True))
    )
    msg = Msg(text="123456789")
    run(paid.receive_paid_autolike_uid(
        msg, db, config, Api(), SimpleNamespace(), api_orders,
        kasane_etapas=kasane,
    ))
    return db, api_orders, chamadas, msg


def test_avulso500_claim_falho_nao_envia():
    _db, _orders, chamadas, _msg = _avulso(1000, 1500, claim=False)
    assert chamadas == []


def test_avulso500_delta0_estorna_integral_com_chave_do_pedido():
    _db, orders, chamadas, _msg = _avulso(1000, 1000)
    assert chamadas == [("123456789", "bottg500-avulso:42")]
    orders.refund_to_wallet.assert_awaited_once()


def test_avulso500_parcial_estorna_proporcional():
    db, orders, _chamadas, msg = _avulso(1000, 1250)  # +250 de 500
    orders.refund_to_wallet.assert_not_awaited()
    # R$10,00 pagos, metade faltou -> 500 centavos de volta.
    db.credit_wallet.assert_awaited_once()
    args, kwargs = db.credit_wallet.await_args
    assert args == (111, 500)
    assert kwargs["order_id"] == 42
    assert "Jogador" not in msg.edits[-1]  # sem nick pro cliente


def test_avulso500_completo_sem_estorno():
    db, orders, _chamadas, _msg = _avulso(1000, 1600)
    orders.refund_to_wallet.assert_not_awaited()
    db.credit_wallet.assert_not_awaited()


# ── ativação: claim atômico + outro usuário mesmo ID+plano ────────────

def _ativacao(monkeypatch, *, transitions, rows_game):
    monkeypatch.setattr(paid, "send_fancy", AsyncMock())
    db = SimpleNamespace(
        transition_order_status=AsyncMock(side_effect=transitions),
        autolike_subscriptions_for=AsyncMock(
            side_effect=lambda **kw: rows_game if "game_id" in kw else []
        ),
        create_autolike720_subscription=AsyncMock(return_value=(5, False)),
        set_autolike_region=AsyncMock(),
        update_order_status=AsyncMock(),
        decrement_stock=AsyncMock(),
        get_autolike_subscription=AsyncMock(
            return_value={"next_send_at": int(time.time()) + 3600}
        ),
    )
    config = SimpleNamespace(
        products={
            "auto720": SimpleNamespace(delivery="autolike720", days=7)
        },
        admin_ids=[],
    )
    order = {
        "id": 42, "user_id": 111, "product_code": "auto720",
        "plan_days": 7, "status": "awaiting_id",
    }
    msg = Msg()
    run(paid._activate_autolike(
        msg, db, config, SimpleNamespace(), order, "123456789", "BR"
    ))
    return db, msg


def test_ativacao_toque_duplo_claim_barra_segundo(monkeypatch):
    db, _msg = _ativacao(monkeypatch, transitions=[False], rows_game=[])
    db.create_autolike720_subscription.assert_not_awaited()


def test_ativacao_bloqueia_mesmo_id_plano_outro_usuario(monkeypatch):
    rows = [{
        "game_id": "123456789", "provider": "kasane720",
        "status": "active", "user_id": 999,
        "sends_done": 1, "days_total": 7,
    }]
    db, msg = _ativacao(
        monkeypatch, transitions=[True, True], rows_game=rows
    )
    db.create_autolike720_subscription.assert_not_awaited()
    # Pedido volta pra awaiting_id (cliente pode mandar outro ID).
    assert db.transition_order_status.await_args_list[-1].args == (
        42, "paid", "awaiting_id",
    )
    assert "já tem esse plano ativo" in msg.replies[-1]


def test_ativacao_ok_claim_e_cria(monkeypatch):
    db, _msg = _ativacao(monkeypatch, transitions=[True], rows_game=[])
    db.create_autolike720_subscription.assert_awaited_once()
    assert db.transition_order_status.await_args.args == (
        42, "awaiting_id", "paid",
    )


# ── 2220 passa region nas duas etapas; delta0 não desconta ───────────

def test_2220_passa_region_e_delta0_nao_desconta():
    regioes = []

    async def reserva(game_id, chave, region=None):
        regioes.append(("reserva", region))
        return EtapaResult(
            ok=True, antes=1000, depois=1220, entrou=220
        )

    async def userbot(game_id, chave, region=None):
        regioes.append(("userbot", region))
        return EtapaResult(ok=True, antes=1220, depois=1220, entrou=0)

    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_2220(conn)
        orq = Orquestrador2220(
            conn, reserva_fn=reserva, userbot_fn=userbot,
            clock=lambda: datetime(2026, 12, 18, 13, 1, tzinfo=TZ_BRT),
        )
        resultado = await orq.executar_dia({
            "id": 7, "user_id": 111, "game_id": "123456789",
            "days_total": 7, "sends_done": 0, "region": "SAC",
        })
        await conn.close()
        return resultado

    resultado = run(cenario())
    assert regioes == [("reserva", "SAC"), ("userbot", "SAC")]
    assert resultado.dia_descontado is False


# ── Scarpe: sessão vencida não repete POST; contador não dobra ───────

def test_scarpe_sessao_vencida_nao_repete_post_envio():
    posts_envio = []
    logins = []

    async def transport(metodo, caminho, form, ajax, cookies):
        if caminho == "/login" and metodo == "POST":
            logins.append(1)
            return 302, "", "/user", ["session=abc"]
        if caminho == "/login":
            return 200, "<html>login</html>", None, ["session=ini"]
        if caminho == "/user/check_player":
            return 200, json.dumps(
                {"basicInfo": {"liked": 1000, "nickname": "X"}}
            ), None, []
        if caminho == "/user/send_likes":
            posts_envio.append(form)
            return 200, '<input name="password">', None, []
        return 404, "", None, []

    api = LikeSystemScarpe(
        "https://likesystem.squareweb.app", "dono", "segredo",
        transport=transport,
    )
    r = run(api.send_likes("123456789", amount=500))
    assert len(posts_envio) == 1  # nunca re-dispara o POST de envio
    assert r.ok is False and r.incerto is True
    assert len(logins) == 2  # reentrou pra próxima chamada


def test_scarpe_contador_via_delta_nao_dobra():
    # Painel não confirma número; delta do perfil mede 500 por envio.
    # Se o contador dobrasse, o segundo delta viria 0 e pararia em 500.
    perfil = {"liked": 1000}

    async def transport(metodo, caminho, form, ajax, cookies):
        if caminho == "/login" and metodo == "POST":
            return 302, "", "/user", ["session=abc"]
        if caminho == "/login":
            return 200, "<html>login</html>", None, ["session=ini"]
        if caminho == "/user/check_player":
            return 200, json.dumps(
                {"basicInfo": {"liked": perfil["liked"], "nickname": "X"}}
            ), None, []
        if caminho == "/user/send_likes":
            perfil["liked"] += 500
            return 200, json.dumps({"success": True}), None, []
        return 404, "", None, []

    api = LikeSystemScarpe(
        "https://likesystem.squareweb.app", "dono", "segredo",
        transport=transport,
    )
    r = run(api.send_likes("123456789", amount=1000))
    assert r.ok is True
    assert r.data["likes_sent"] == 1000
