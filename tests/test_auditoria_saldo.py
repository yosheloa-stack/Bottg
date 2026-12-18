"""Auditoria de saldo: crédito por finalidade, estorno com prova,
delivery legado, sweep de sending, VIP/aluguel atômicos e token MP.

Mocks apenas: nenhum envio real, nenhum Pix, nenhuma compra real.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import sqlite3
from types import SimpleNamespace

import pytest

from app.api_orders import ApiOrders
from app.config import load_config
from app.database import Database
from app.delivery import DeliveryService
from app.handlers import owner_panel
from app.handlers.extra_shop import cmd_refund
from app.produtos_loja import refund_order_detailed, sweep_interrupted_orders
from app.services.autolike import ApiResult

USER = 4242
OWNER = 999


class FakeBot:
    def __init__(self):
        self.messages = []
        self.deleted = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.messages.append((int(chat_id), text))
        return SimpleNamespace(message_id=1)

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    async def get_me(self):
        return SimpleNamespace(username="Aurora_systembot")


def run(coro):
    return asyncio.run(coro)


async def make_db(tmp_path):
    db = Database(str(tmp_path / "bot.db"))
    await db.connect()
    return db


def make_config():
    os.environ.setdefault("BOT_TOKEN", "teste")
    os.environ.setdefault("LIKES_API_KEY", "teste")
    return dataclasses.replace(load_config(), admin_ids=[OWNER])


async def make_order(db, *, code="gift", amount="10.00", status="review",
                     paid_with="balance", payment_id=None, debit=False):
    order_id = await db.create_order(
        user_id=USER, product_code=code, game_id="12345678",
        amount=amount, paid_with=paid_with,
    )
    if payment_id:
        await db.set_order_payment(order_id, payment_id)
    if debit:
        await db.credit_wallet(USER, 10000, description="seed")
        cents = int(float(amount) * 100)
        ok, _bal, _already = await db.spend_wallet_once(
            USER, cents, order_id=order_id, description="compra teste"
        )
        assert ok
    await db.update_order_status(order_id, status)
    return await db.get_order(order_id)


# ---------------------------------------------------------------------------
# Crédito idempotente por finalidade
# ---------------------------------------------------------------------------
def test_credito_por_finalidade_recarga_nao_bloqueia_estorno(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        order = await make_order(db, code="balance_topup", status="paid")
        oid = order["id"]
        bal, credited = await db.credit_wallet_once(
            USER, 1000, order_id=oid, description="Recarga via PIX",
            purpose="topup",
        )
        assert (bal, credited) == (1000, True)
        # Retry da recarga: não duplica.
        bal, credited = await db.credit_wallet_once(
            USER, 1000, order_id=oid, description="Recarga via PIX",
            purpose="topup",
        )
        assert (bal, credited) == (1000, False)
        # Estorno do mesmo pedido: finalidade diferente, credita.
        bal, credited = await db.credit_wallet_once(
            USER, 1000, order_id=oid, description=f"Estorno do pedido #{oid}",
            purpose="refund",
        )
        assert (bal, credited) == (2000, True)
        # Retry do estorno: não duplica.
        bal, credited = await db.credit_wallet_once(
            USER, 1000, order_id=oid, description=f"Estorno do pedido #{oid}",
            purpose="refund",
        )
        assert (bal, credited) == (2000, False)
        await db.close()

    run(cenario())


def test_estorno_parcial_depois_restante_sem_duplicar(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        order = await make_order(db, amount="10.00", debit=True)
        # Saldo: 10000 seed - 1000 débito = 9000.
        # Parcial legado (sem purpose explícito): inferido da descrição.
        bal = await db.credit_wallet(
            USER, 400, order_id=order["id"],
            description=f"Estorno parcial do pedido #{order['id']} (parcial)",
        )
        assert bal == 9400
        # Retry do parcial não duplica.
        bal = await db.credit_wallet(
            USER, 400, order_id=order["id"],
            description=f"Estorno parcial do pedido #{order['id']} (parcial)",
        )
        assert bal == 9400
        # Restante via refund da loja: só os 600 que faltam.
        balance, credited_cents, credited = await refund_order_detailed(
            db, order, "restante"
        )
        assert (balance, credited_cents, credited) == (10000, 600, True)
        # Retry do restante: nada de novo.
        fresh = await db.get_order(order["id"])
        balance, credited_cents, credited = await refund_order_detailed(
            db, fresh, "restante de novo"
        )
        assert (balance, credited_cents, credited) == (10000, 0, False)
        assert await db.order_refunded_cents(order["id"]) == 1000
        await db.close()

    run(cenario())


def test_credito_zero_nao_bloqueia_e_concorrencia_uma_vez(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        order = await make_order(db, status="paid")
        oid = order["id"]
        bal, credited = await db.credit_wallet_once(
            USER, 0, order_id=oid, purpose="refund",
            description="Estorno zero",
        )
        assert (bal, credited) == (0, False)
        results = await asyncio.gather(*[
            db.credit_wallet_once(
                USER, 500, order_id=oid, purpose="refund",
                description="Estorno",
            )
            for _ in range(5)
        ])
        assert sum(1 for _bal, c in results if c) == 1
        assert await db.get_balance_cents(USER) == 500
        await db.close()

    run(cenario())


def test_migracao_banco_antigo_purpose_e_indice(tmp_path):
    path = tmp_path / "bot.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE wallets (
            user_id INTEGER PRIMARY KEY,
            balance_cents INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE wallet_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount_cents INTEGER NOT NULL,
            kind TEXT NOT NULL,
            order_id INTEGER,
            description TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE UNIQUE INDEX idx_wallet_credit_order
        ON wallet_transactions(order_id)
        WHERE order_id IS NOT NULL AND kind = 'credit';
        INSERT INTO wallets VALUES (4242, 1000, 1);
        INSERT INTO wallet_transactions
            (user_id, amount_cents, kind, order_id, description, created_at)
        VALUES (4242, 1000, 'credit', 77, 'Recarga via PIX', 1);
        """
    )
    conn.commit()
    conn.close()

    async def cenario():
        db = Database(str(path))
        await db.connect()
        async with db.db.execute(
            "SELECT purpose FROM wallet_transactions WHERE order_id = 77"
        ) as cur:
            row = await cur.fetchone()
        assert row["purpose"] == "topup"
        # Índice antigo (só pedido) saiu; estorno agora credita.
        bal, credited = await db.credit_wallet_once(
            USER, 1000, order_id=77, purpose="refund",
            description="Estorno do pedido #77",
        )
        assert (bal, credited) == (2000, True)
        await db.close()

    run(cenario())


# ---------------------------------------------------------------------------
# /reembolsar e painel: prova de pagamento/débito + bloqueio active/sending
# ---------------------------------------------------------------------------
def test_reembolso_exige_prova_e_bloqueia_active_sending(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        # Saldo sem débito lançado: status review não prova cobrança.
        sem_debito = await make_order(db, debit=False)
        block = await db.order_refund_block_reason(sem_debito)
        assert block and "sem prova" in block
        # Com débito: pode.
        com_debito = await make_order(db, debit=True)
        assert await db.order_refund_block_reason(com_debito) is None
        # Pix em review sem payment_id: sem prova.
        pix_sem_id = await make_order(
            db, paid_with="pix", status="review", debit=False
        )
        block = await db.order_refund_block_reason(pix_sem_id)
        assert block and "sem prova" in block
        # Pix com payment_id em status pós-pagamento: prova.
        pix_com_id = await make_order(
            db, paid_with="pix", status="review", payment_id="mp-123"
        )
        assert await db.order_refund_block_reason(pix_com_id) is None
        # Active/sending/processing bloqueiam com motivo.
        for status in ("active", "sending", "processing"):
            order = await make_order(
                db, paid_with="pix", status=status, payment_id=f"mp-{status}"
            )
            block = await db.order_refund_block_reason(order)
            assert block, status
        active = await make_order(
            db, paid_with="pix", status="active", payment_id="mp-10"
        )
        assert "assinatura ativa" in (
            await db.order_refund_block_reason(active)
        )
        # Assinatura ativa mesmo com pedido awaiting_id: bloqueia.
        aguardando = await make_order(
            db, code="autolike220", paid_with="pix",
            status="awaiting_id", payment_id="mp-11",
        )
        await db.db.execute(
            "INSERT INTO ffhub_autolike_subscriptions "
            "(order_id, user_id, game_id, days_total, next_send_at, "
            "status, provider, created_at, updated_at) "
            "VALUES (?, ?, '12345678', 7, 0, 'active', 'autosystem', 1, 1)",
            (aguardando["id"], USER),
        )
        await db.db.commit()
        block = await db.order_refund_block_reason(aguardando)
        assert block and "assinatura ativa" in block
        # Recarga já creditada não estorna (creditaria em dobro).
        topup = await make_order(
            db, code="balance_topup", paid_with="pix", status="paid",
            payment_id="mp-topup",
        )
        await db.credit_wallet_once(
            USER, 1000, order_id=topup["id"], purpose="topup",
            description="Recarga via PIX",
        )
        block = await db.order_refund_block_reason(topup)
        assert block and "já creditada" in block
        await db.close()

    run(cenario())


def test_cmd_reembolsar_bloqueado_e_restante(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        config = make_config()
        bot = FakeBot()
        api_orders = ApiOrders(bot, db, config, api=None)

        async def chamar(order_id):
            replies = []

            async def reply(text, **kwargs):
                replies.append(text)

            message = SimpleNamespace(
                from_user=SimpleNamespace(id=OWNER),
                text=f"/reembolsar {order_id}",
                reply=reply,
            )
            await cmd_refund(message, config, db, api_orders, bot)
            return replies

        # Sem prova: nada creditado.
        sem_prova = await make_order(db, debit=False)
        replies = await chamar(sem_prova["id"])
        assert "sem prova" in replies[0]
        assert await db.get_balance_cents(USER) == 0
        assert (await db.get_order(sem_prova["id"]))["status"] == "review"

        # Active: bloqueado com motivo, assinatura não é cancelada.
        active = await make_order(
            db, paid_with="pix", status="active", payment_id="mp-1"
        )
        replies = await chamar(active["id"])
        assert "assinatura ativa" in replies[0]
        assert (await db.get_order(active["id"]))["status"] == "active"

        # Parcial já estornado + /reembolsar = só o restante.
        order = await make_order(db, amount="10.00", debit=True)
        await db.credit_wallet(
            USER, 400, order_id=order["id"],
            description="Estorno parcial do pedido",
        )
        replies = await chamar(order["id"])
        assert "R$ 6,00" in replies[0] or "R$ 6.00" in replies[0]
        assert await db.get_balance_cents(USER) == 10000
        assert (await db.get_order(order["id"]))["status"] == "refunded"
        await db.close()

    run(cenario())


def test_painel_reembolso_bloqueia_e_credita_restante(tmp_path, monkeypatch):
    async def cenario():
        db = await make_db(tmp_path)
        config = make_config()
        bot = FakeBot()
        screens = []

        async def fake_edit_screen(query, text, markup=None):
            screens.append(text)

        monkeypatch.setattr(owner_panel, "edit_screen", fake_edit_screen)

        async def clicar(order_id):
            answers = []

            async def answer(text=None, **kwargs):
                answers.append(text)

            query = SimpleNamespace(
                from_user=SimpleNamespace(id=OWNER),
                data=f"own:refundok:{order_id}",
                answer=answer,
            )
            await owner_panel.cb_refund_ok(query, config, db, bot)
            return answers

        sending = await make_order(
            db, paid_with="pix", status="sending", payment_id="mp-2"
        )
        answers = await clicar(sending["id"])
        assert answers and "envio em andamento" in answers[0]
        assert await db.get_balance_cents(USER) == 0

        order = await make_order(db, amount="10.00", debit=True)
        await db.credit_wallet(
            USER, 250, order_id=order["id"],
            description="Estorno parcial do pedido",
        )
        await clicar(order["id"])
        assert await db.get_balance_cents(USER) == 10000
        assert (await db.get_order(order["id"]))["status"] == "refunded"
        await db.close()

    run(cenario())


# ---------------------------------------------------------------------------
# Delivery legado: definitiva estorna, incerta review
# ---------------------------------------------------------------------------
class FakePasse:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def send_passe(self, game_id):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _delivery_cenario(tmp_path, result):
    async def cenario():
        db = await make_db(tmp_path)
        config = make_config()
        bot = FakeBot()
        passe = FakePasse(result)
        delivery = DeliveryService(
            bot, db, config, autolike=None, passe=passe, ffhub_shop=None
        )
        order = await make_order(
            db, code="passe", amount="5.00", status="paid",
            paid_with="pix", payment_id="mp-passe",
        )
        ok = await delivery.fulfill_order(order["id"])
        fresh = await db.get_order(order["id"])
        balance = await db.get_balance_cents(USER)
        # Retry não reenvia nem duplica (refunded/review travam).
        ok2 = await delivery.fulfill_order(order["id"])
        balance2 = await db.get_balance_cents(USER)
        await db.close()
        return ok, ok2, fresh["status"], balance, balance2, passe.calls, bot

    return run(cenario())


def test_delivery_legado_falha_definitiva_estorna(tmp_path):
    ok, ok2, status, balance, balance2, calls, bot = _delivery_cenario(
        tmp_path,
        ApiResult(ok=False, status=404, data={"erro": "id nao achado"}),
    )
    assert ok is False and ok2 is False
    assert status == "refunded"
    assert balance == balance2 == 500
    assert calls == 1
    assert any("devolvido ao seu saldo" in t for _c, t in bot.messages)


def test_delivery_legado_sucesso_false_estorna(tmp_path):
    ok, _ok2, status, balance, _b2, _calls, _bot = _delivery_cenario(
        tmp_path,
        ApiResult(ok=False, status=200, data={"sucesso": False}),
    )
    assert ok is False
    assert status == "refunded"
    assert balance == 500


def test_delivery_legado_incerto_vai_para_review(tmp_path):
    for result in (
        ApiResult(ok=False, status=502, data={}, error="bad gateway"),
        ApiResult(ok=False, status=0, data={}, error="erro_rede"),
        RuntimeError("timeout no meio"),
    ):
        sub = tmp_path / str(abs(hash(str(result))) % 100000)
        sub.mkdir()
        ok, ok2, status, balance, balance2, calls, bot = _delivery_cenario(
            sub, result
        )
        assert ok is False and ok2 is False
        assert status == "review"
        assert balance == balance2 == 0
        assert calls == 1
        assert any("Pedido em análise" in t for _c, t in bot.messages)


# ---------------------------------------------------------------------------
# Sweep de sending
# ---------------------------------------------------------------------------
def test_sweep_sending_gift_dima_snickers_autolike_legado(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        config = make_config()
        bot = FakeBot()
        codes = [
            "kasane_produto", "gift", "dima_620", "snickers",
            "autolike", "passe", "likes2k", "like2_single",
        ]
        ids = {}
        for code in codes:
            order = await make_order(db, code=code, status="sending")
            ids[code] = order["id"]
        intocado = await make_order(
            db, code="balance_topup", status="sending"
        )
        count = await sweep_interrupted_orders(db, bot, config)
        assert count == len(codes)
        for code, oid in ids.items():
            assert (await db.get_order(oid))["status"] == "review", code
        assert (await db.get_order(intocado["id"]))["status"] == "sending"
        # Donos avisados com resolver; cliente avisado.
        assert any("/reembolsar" in t for c, t in bot.messages if c == OWNER)
        assert any("em análise" in t for c, t in bot.messages if c == USER)
        # Segunda passada: nada de novo.
        assert await sweep_interrupted_orders(db, bot, config) == 0
        await db.close()

    run(cenario())


# ---------------------------------------------------------------------------
# VIP / aluguel atômicos
# ---------------------------------------------------------------------------
def test_extend_vip_zero_permanente_definicao_unica(tmp_path):
    import inspect

    from app.database import db as db_module

    source = inspect.getsource(db_module.Database)
    assert source.count("async def extend_vip(") == 1

    async def cenario():
        db = await make_db(tmp_path)
        vip = await db.extend_vip(USER, 0, OWNER)
        assert vip["expires_at"] == 0
        vip = await db.extend_vip(USER, 30, OWNER)
        assert vip["expires_at"] == 0  # permanente continua
        outro = USER + 1
        vip = await db.extend_vip(outro, 30, OWNER)
        assert vip["expires_at"] > 0
        vip = await db.extend_vip(outro, 0, OWNER)
        assert vip["expires_at"] == 0
        await db.close()

    run(cenario())


def test_vip_e_aluguel_de_pedido_atomicos_sem_dobrar(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        vip_order = await make_order(
            db, code="vip_access", amount="15.00", status="paid",
            paid_with="pix", payment_id="mp-vip",
        )
        first = await db.activate_vip_for_order(
            vip_order["id"], USER, 30, 1500, method="pix"
        )
        second = await db.activate_vip_for_order(
            vip_order["id"], USER, 30, 1500, method="pix"
        )
        assert first["already"] is False
        assert second == {"expires_at": first["expires_at"], "already": True}
        assert (await db.get_vip(USER))["expires_at"] == first["expires_at"]
        assert (await db.get_order(vip_order["id"]))["status"] == "delivered"
        payments = await db.list_payments(kind="vip", user_id=USER)
        assert len(payments) == 1
        assert payments[0]["amount_cents"] == 1500
        assert payments[0]["method"] == "pix"

        rental_order = await make_order(
            db, code="bot_rental", amount="20.00", status="paid",
            paid_with="pix", payment_id="mp-rental",
        )
        r1 = await db.activate_rental_for_order(
            rental_order["id"], USER, 30, 2000, method="pix"
        )
        r2 = await db.activate_rental_for_order(
            rental_order["id"], USER, 30, 2000, method="pix"
        )
        assert r1["rental_id"] == r2["rental_id"]
        assert r1["expires_at"] == r2["expires_at"]
        assert r2["already"] is True
        payments = await db.list_payments(kind="rental", user_id=USER)
        assert len(payments) == 1
        assert payments[0]["ref_id"] == r1["rental_id"]
        await db.close()

    run(cenario())


def test_extensao_manual_crash_entre_estender_e_registrar(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        # Estende (marcador pendente nasce junto) e "cai" antes de
        # registrar: retry da mesma extensão não soma de novo.
        expires = await db.extend_vip_access("vip", USER, 30, OWNER)
        retry = await db.extend_vip_access("vip", USER, 30, OWNER)
        assert retry == expires
        pay_id = await db.record_payment(
            "vip", USER, 1500, days=30, expires_at=expires,
            method="manual", note="pix manual", created_by=OWNER,
        )
        assert pay_id > 0
        payments = await db.list_payments(kind="vip", user_id=USER)
        assert len(payments) == 1
        assert payments[0]["amount_cents"] == 1500
        assert payments[0]["method"] == "manual"
        totals = await db.payment_totals(0)
        assert totals["vip"] == {"count": 1, "cents": 1500}
        # Depois de registrado, nova compra soma normalmente.
        expires2 = await db.extend_vip_access("vip", USER, 30, OWNER)
        assert expires2 == expires + 30 * 86400

        # Renovação de aluguel idem.
        rental_order = await make_order(
            db, code="bot_rental", amount="20.00", status="paid",
            paid_with="manual",
        )
        rental_id = await db.create_bot_rental(
            rental_order["id"], USER, days=30
        )
        # Mesmo pedido de novo: mesma licença.
        assert await db.create_bot_rental(
            rental_order["id"], USER, days=30
        ) == rental_id
        pay_id = await db.record_payment(
            "rental", USER, 2000, days=30,
            expires_at=(await db.get_bot_rental(rental_id))["expires_at"],
            method="manual", order_id=rental_order["id"],
            ref_id=rental_id, created_by=OWNER,
        )
        assert pay_id > 0
        base = (await db.get_bot_rental(rental_id))["expires_at"]
        renewed = await db.extend_bot_rental(rental_id, 30)
        assert renewed == base + 30 * 86400
        assert await db.extend_bot_rental(rental_id, 30) == renewed
        await db.record_payment(
            "rental", USER, 2000, days=30, expires_at=renewed,
            method="manual", ref_id=rental_id, note="renovação",
            created_by=OWNER,
        )
        payments = await db.list_payments(kind="rental", user_id=USER)
        assert len(payments) == 2
        assert all(p["method"] == "manual" for p in payments)
        await db.close()

    run(cenario())


def test_acquire_vip2_slot_serializado(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        results = await asyncio.gather(*[
            db.acquire_vip2_slot(USER) for _ in range(5)
        ])
        assert sum(1 for allowed, _wait in results if allowed) == 1
        await db.release_vip2_slot(USER)
        allowed, _wait = await db.acquire_vip2_slot(USER)
        assert allowed is True
        await db.complete_vip2_slot(USER)
        allowed, wait = await db.acquire_vip2_slot(USER)
        assert allowed is False and wait > 0
        await db.close()

    run(cenario())


# ---------------------------------------------------------------------------
# Token MP: painel não salva, env vence banco
# ---------------------------------------------------------------------------
def test_token_mp_nao_salva_no_banco_e_env_vence(tmp_path, monkeypatch):
    async def cenario():
        db = await make_db(tmp_path)
        with pytest.raises(ValueError):
            await db.set_owner_setting(
                "MERCADOPAGO_ACCESS_TOKEN", "token-novo"
            )
        assert await db.get_owner_setting("MERCADOPAGO_ACCESS_TOKEN") is None
        # Valor legado já no banco + env definida: env vence na leitura
        # (get e all_owner_settings, que alimenta o private_setting).
        await db.db.execute(
            "INSERT INTO owner_settings (key, value, updated_at) "
            "VALUES ('MERCADOPAGO_ACCESS_TOKEN', 'token-legado', 1)"
        )
        await db.db.commit()
        monkeypatch.setenv("MERCADOPAGO_ACCESS_TOKEN", "token-da-env")
        assert (
            await db.get_owner_setting("MERCADOPAGO_ACCESS_TOKEN")
            == "token-da-env"
        )
        settings = await db.all_owner_settings()
        assert settings["MERCADOPAGO_ACCESS_TOKEN"] == "token-da-env"
        # Limpar o legado continua permitido.
        await db.set_owner_setting("MERCADOPAGO_ACCESS_TOKEN", "")
        async with db.db.execute(
            "SELECT value FROM owner_settings "
            "WHERE key = 'MERCADOPAGO_ACCESS_TOKEN'"
        ) as cur:
            assert (await cur.fetchone())["value"] == ""
        # Origem no painel: servidor vence.
        config = dataclasses.replace(
            make_config(), mp_access_token="token-da-env"
        )
        assert owner_panel._origem_chave(
            config,
            {"MERCADOPAGO_ACCESS_TOKEN": "token-legado"},
            "MERCADOPAGO_ACCESS_TOKEN",
        ) == "definida (servidor)"
        await db.close()

    run(cenario())


def test_painel_recusa_salvar_token_mp(tmp_path):
    async def cenario():
        db = await make_db(tmp_path)
        config = make_config()
        bot = FakeBot()
        answers = []
        deleted = []

        async def answer(text, **kwargs):
            answers.append(text)
            return SimpleNamespace(message_id=1)

        async def delete():
            deleted.append(True)

        async def reply(text, **kwargs):
            answers.append(text)

        message = SimpleNamespace(
            from_user=SimpleNamespace(id=OWNER),
            chat=SimpleNamespace(type="private"),
            text="token-que-nao-pode-salvar",
            answer=answer,
            reply=reply,
            delete=delete,
        )

        class FakeState:
            async def get_data(self):
                return {"own_action": "key:mp"}

            async def clear(self):
                pass

            async def set_state(self, state):
                pass

            async def update_data(self, **kwargs):
                pass

        await owner_panel.receive_value(
            message, FakeState(), config, db, bot,
            kasane_produtos=None, gateway=SimpleNamespace(_token="antigo"),
        )
        assert deleted == [True]
        assert any("não é salvo no banco" in t for t in answers)
        assert await db.get_owner_setting("MERCADOPAGO_ACCESS_TOKEN") is None
        await db.close()

    run(cenario())
