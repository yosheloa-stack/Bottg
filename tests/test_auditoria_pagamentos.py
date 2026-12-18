"""Testes mock da auditoria de pagamentos Bottg (sem rede/pagamento real).

Cobrem: webhook aprovado só entrega pending/expired/paid e propaga o
resultado real; Binance marca e-mail credited só após fulfill OK, com
try por pedido, match de pagador e ambiguidade com encerrado recente
(48h); check confere o dono; passe exige rp.available; checkout de
saldo usa spend_wallet_once; nick escapado; suporte usa
handle_payment_update; FFHub 200 com erro é falha e 503 não é
reembolso seguro.
"""
from __future__ import annotations

import asyncio
import json
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import binance_pay
from app.handlers import store
from app.services import ffhub_shop
from app.services.binance_mail import BinanceMail
from app.services.ffhub_shop import FFHubResult, failure_is_safe_to_refund, failure_kind
from app.services.payments.base import PaymentStatus
from app.services.payments.mercadopago import PaymentDetails
from app.support_agent import SupportAgent
from app.webhook import handle_payment_update


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ webhook

class FakeWebhookDB:
    def __init__(self, order, *, claim=True):
        self.order = dict(order)
        self.claim = claim
        self.events = []

    async def transition_order_status(self, order_id, from_status, to_status, info=None):
        if not self.claim or self.order["status"] != from_status:
            return False
        self.order["status"] = to_status
        return True

    async def get_order(self, order_id):
        return dict(self.order)

    async def record_payment_event(self, order_id, event, detail):
        self.events.append((order_id, event, detail))


class FakeGateway:
    def __init__(self, details):
        self.details = details

    async def get_payment_details(self, payment_id):
        return self.details


class FakeDelivery:
    def __init__(self, result=True, db=None, final_status=None):
        self.result = result
        self.db = db
        self.final_status = final_status
        self.fulfilled = []

    async def fulfill_order(self, order_id):
        self.fulfilled.append(order_id)
        if self.db is not None and self.final_status:
            self.db.order["status"] = self.final_status
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def approved_details(order_id=42, amount="14.00"):
    return PaymentDetails(
        payment_id="pay1",
        status=PaymentStatus.APPROVED,
        raw_status="processed",
        status_detail="accredited",
        amount=Decimal(amount),
        currency="BRL",
        external_reference=str(order_id),
    )


def mp_order(status="pending"):
    return {
        "id": 42, "user_id": 111, "product_code": "vip_access",
        "amount": "14.00", "status": status, "payment_id": "pay1",
        "created_at": int(time.time()),
    }


@pytest.mark.parametrize("status", [
    "delivered", "refunded", "partial", "cancelled", "review", "failed",
    "active", "awaiting_id", "sending", "reserved", "processing",
])
def test_webhook_aprovado_nao_reentrega_status_encerrado(status):
    order = mp_order(status)
    db = FakeWebhookDB(order)
    delivery = FakeDelivery(db=db)
    outcome = run(handle_payment_update(
        db, FakeGateway(approved_details()), delivery, order, "pay1"))
    assert outcome == "already"
    assert delivery.fulfilled == []


@pytest.mark.parametrize("status", ["pending", "expired", "paid"])
def test_webhook_aprovado_entrega_status_entregavel(status):
    order = mp_order(status)
    db = FakeWebhookDB(order)
    delivery = FakeDelivery(result=True, db=db, final_status="delivered")
    outcome = run(handle_payment_update(
        db, FakeGateway(approved_details()), delivery, order, "pay1"))
    assert outcome == "delivered"
    assert delivery.fulfilled == [42]


@pytest.mark.parametrize("final_status", ["failed", "review", "sending"])
def test_webhook_propaga_resultado_real_da_entrega(final_status):
    order = mp_order("pending")
    db = FakeWebhookDB(order)
    delivery = FakeDelivery(result=False, db=db, final_status=final_status)
    outcome = run(handle_payment_update(
        db, FakeGateway(approved_details()), delivery, order, "pay1"))
    assert outcome == final_status  # nunca "delivered" sem entregar
    assert delivery.fulfilled == [42]


def test_webhook_claim_perdido_para_encerrado_nao_entrega():
    order = mp_order("pending")
    db = FakeWebhookDB(order, claim=False)
    db.order["status"] = "refunded"  # outro processo encerrou
    delivery = FakeDelivery(db=db)
    outcome = run(handle_payment_update(
        db, FakeGateway(approved_details()), delivery, order, "pay1"))
    assert outcome == "already"
    assert delivery.fulfilled == []


# ------------------------------------------------------------------ Binance

NOW = int(time.time())


def bnc_order(order_id, *, status="pending", usdt="10.00", user="clienteum",
              created_at=None, user_id=111):
    return {
        "id": order_id, "user_id": user_id, "status": status,
        "product_code": "balance_topup", "amount": "50.00",
        "created_at": NOW - 3600 if created_at is None else created_at,
        "metadata": json.dumps({"usdt": usdt, "binance_user": user}),
    }


def bnc_mail(key="m1", *, amount="10.00", payer="", date_ts=None, text=""):
    return BinanceMail(
        key=key, subject="Received", from_addr="no-reply@binance.com",
        date_ts=NOW - 60 if date_ts is None else date_ts,
        authentic=True, is_receipt=True, amount=Decimal(amount),
        payer=payer, text=text,
    )


class FakeBinanceDB:
    def __init__(self, pending, closed, events):
        self.pending = list(pending)
        self.closed = list(closed)
        self.events = events
        self.marks = []
        self.settings = {
            "BINANCE_EMAIL": "dono@exemplo.com",
            "BINANCE_APP_PASSWORD": "x",
            "BINANCE_PAY_ID": "123",
            "BINANCE_ENABLED": "1",
            "BINANCE_SINCE_TS": "0",
        }

    async def get_owner_setting(self, key):
        return self.settings.get(key)

    async def pending_binance_orders(self):
        return list(self.pending)

    async def recent_binance_orders(self, since_ts):
        return [o for o in self.pending + self.closed
                if int(o["created_at"]) >= since_ts]

    async def update_order_status(self, order_id, status, info=None):
        for o in self.pending:
            if o["id"] == order_id:
                o["status"] = status

    async def binance_email_seen(self, key):
        return any(m[0] == key for m in self.marks)

    async def mark_binance_email(self, key, order_id, result):
        if await self.binance_email_seen(key):
            return False
        self.marks.append((key, order_id, result))
        self.events.append(("mark", key, result))
        return True


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text))


class FakeBinanceDelivery:
    def __init__(self, events, results=None):
        self.events = events
        self.results = results or {}
        self.fulfilled = []

    async def fulfill_order(self, order_id):
        self.fulfilled.append(order_id)
        self.events.append(("fulfill", order_id))
        result = self.results.get(order_id, True)
        if isinstance(result, Exception):
            raise result
        return result


def process(monkeypatch, db, mails, delivery, bot=None):
    async def fake_fetch(email, password):
        return SimpleNamespace(total_messages=len(mails), mails=mails)

    monkeypatch.setattr(binance_pay, "fetch_binance_mails", fake_fetch)
    bot = bot or FakeBot()
    config = SimpleNamespace(admin_ids=[999])
    credited = run(binance_pay.process_inbox(
        bot, db, config, delivery, force=True))
    return credited, bot


def test_binance_credited_so_apos_fulfill_ok(monkeypatch):
    events = []
    db = FakeBinanceDB([bnc_order(1, user="clienteum")], [], events)
    delivery = FakeBinanceDelivery(events)
    credited, _ = process(
        monkeypatch, db, [bnc_mail(payer="clienteum")], delivery)
    assert credited == 1
    assert db.marks == [("m1", 1, "credited")]
    assert events == [("fulfill", 1), ("mark", "m1", "credited")]


def test_binance_fulfill_falha_nao_marca_e_nao_trava_outros(monkeypatch):
    events = []
    db = FakeBinanceDB(
        [bnc_order(1, usdt="10.00", user="clienteum"),
         bnc_order(2, usdt="20.00", user="clientedois")], [], events)
    delivery = FakeBinanceDelivery(
        events, results={1: RuntimeError("boom"), 2: True})
    credited, _ = process(monkeypatch, db, [
        bnc_mail("m1", amount="10.00", payer="clienteum"),
        bnc_mail("m2", amount="20.00", payer="clientedois"),
    ], delivery)
    assert credited == 1
    assert delivery.fulfilled == [1, 2]  # try por pedido
    assert db.marks == [("m2", 2, "credited")]  # m1 reprocessável


def test_binance_fulfill_false_nao_marca_credited(monkeypatch):
    events = []
    db = FakeBinanceDB([bnc_order(1)], [], events)
    delivery = FakeBinanceDelivery(events, results={1: False})
    credited, _ = process(monkeypatch, db, [bnc_mail()], delivery)
    assert credited == 0
    assert db.marks == []


def test_binance_pagador_diferente_nao_credita_unico_pendente(monkeypatch):
    events = []
    db = FakeBinanceDB([bnc_order(1, user="clienteum",
                                  created_at=NOW - 8 * 3600)], [], events)
    delivery = FakeBinanceDelivery(events)
    # E-mail recente: segura sem marcar nem alertar ainda.
    credited, bot = process(
        monkeypatch, db, [bnc_mail(payer="outrapessoa")], delivery)
    assert credited == 0 and delivery.fulfilled == []
    assert db.marks == [] and bot.messages == []
    # Passada a carência: marca ambiguous e alerta o dono.
    old = bnc_mail(payer="outrapessoa",
                   date_ts=NOW - binance_pay.UNMATCHED_GRACE - 60)
    credited, bot = process(monkeypatch, db, [old], delivery)
    assert credited == 0 and delivery.fulfilled == []
    assert db.marks == [("m1", None, "ambiguous")]
    assert bot.messages and "sem identificação" in bot.messages[0][1]


def test_binance_valor_com_encerrado_recente_e_ambiguo(monkeypatch):
    events = []
    pending = bnc_order(1, user="clienteum", created_at=NOW - 8 * 3600)
    closed = bnc_order(2, status="expired", user="clientedois",
                       created_at=NOW - 9 * 3600)
    db = FakeBinanceDB([pending], [closed], events)
    delivery = FakeBinanceDelivery(events)
    # Sem pagador: não dá para saber se é do pendente ou do encerrado.
    old = bnc_mail(date_ts=NOW - binance_pay.UNMATCHED_GRACE - 60)
    credited, bot = process(monkeypatch, db, [old], delivery)
    assert credited == 0 and delivery.fulfilled == []
    assert db.marks == [("m1", None, "ambiguous")]
    assert bot.messages and "#1" in bot.messages[0][1]
    assert "#2" in bot.messages[0][1]


def test_binance_pagador_desempata_pendente_x_encerrado(monkeypatch):
    events = []
    pending = bnc_order(1, user="clienteum")
    closed = bnc_order(2, status="cancelled", user="clientedois",
                       created_at=NOW - 7200)
    db = FakeBinanceDB([pending], [closed], events)
    delivery = FakeBinanceDelivery(events)
    credited, _ = process(
        monkeypatch, db, [bnc_mail(payer="clienteum")], delivery)
    assert credited == 1
    assert delivery.fulfilled == [1]
    assert db.marks == [("m1", 1, "credited")]


def test_binance_pagador_do_encerrado_vira_late_sem_creditar(monkeypatch):
    events = []
    pending = bnc_order(1, user="clienteum", created_at=NOW - 8 * 3600)
    closed = bnc_order(2, status="expired", user="clientedois",
                       created_at=NOW - 9 * 3600)
    db = FakeBinanceDB([pending], [closed], events)
    delivery = FakeBinanceDelivery(events)
    credited, bot = process(
        monkeypatch, db, [bnc_mail(payer="clientedois")], delivery)
    assert credited == 0 and delivery.fulfilled == []
    assert db.marks == [("m1", None, "late")]
    assert bot.messages and "encerrado" in bot.messages[0][1]


# ------------------------------------------------------------------ loja

class FakeMessage:
    def __init__(self):
        self.answers = []
        self.edits = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)
        return self

    async def edit_text(self, text, **kwargs):
        self.edits.append(text)
        return self

    async def edit_reply_markup(self, **kwargs):
        return None


class FakeQuery:
    def __init__(self, data, user_id=111):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = FakeMessage()
        self.acks = []

    async def answer(self, text=None, **kwargs):
        self.acks.append(text)


def test_check_confere_dono_do_pedido():
    order = {"id": 7, "user_id": 222, "status": "pending",
             "payment_id": "pay7"}
    db = SimpleNamespace(
        get_order_by_payment=lambda pid: _async(order))
    delivery = FakeDelivery()
    query = FakeQuery("check:pay7", user_id=111)  # não é o dono
    run(store.cb_check(query, db, SimpleNamespace(), delivery))
    assert query.message.answers == ["Pedido não encontrado."]
    assert delivery.fulfilled == []


async def _async(value):
    return value


def test_check_dono_outcome_failed_nao_manda_pagar_de_novo(monkeypatch):
    order = {"id": 7, "user_id": 111, "status": "pending",
             "payment_id": "pay7"}
    db = SimpleNamespace(get_order_by_payment=lambda pid: _async(order))

    async def fake_handle(db_, gateway, delivery, order_, payment_id, config=None):
        return "failed"

    monkeypatch.setattr("app.webhook.handle_payment_update", fake_handle)
    query = FakeQuery("check:pay7", user_id=111)
    run(store.cb_check(query, db, SimpleNamespace(), FakeDelivery()))
    assert query.message.answers
    assert "não pague de novo" in query.message.answers[0]


def test_checkout_passe_exige_available(monkeypatch):
    async def fake_resolve(config, db, code):
        return SimpleNamespace(
            available=False, stock=-1, price=Decimal("5.00"),
            title="Passe", product=SimpleNamespace(days=0))

    async def fake_price(db, rp, user_id):
        return Decimal("5.00"), False, 0

    monkeypatch.setattr(store, "resolve_product", fake_resolve)
    monkeypatch.setattr(store, "_effective_price", fake_price)
    details = run(store._checkout_details(
        SimpleNamespace(), SimpleNamespace(), 111, "passe", "123456789"))
    assert details is None


def test_checkout_saldo_usa_spend_wallet_once(monkeypatch):
    async def fake_details(db, config, user_id, code, ref, ffhub=None):
        return Decimal("10.00"), "VIP", "", 30, "{}"

    monkeypatch.setattr(store, "_checkout_details", fake_details)
    calls = []

    class DB:
        async def get_balance_cents(self, user_id):
            return 5000

        async def create_order(self, **kwargs):
            return 55

        async def spend_wallet(self, *args, **kwargs):
            raise AssertionError("spend_wallet não pode ser usado")

        async def spend_wallet_once(self, user_id, cents, order_id, description):
            calls.append((user_id, cents, order_id))
            return True, 4000, False

        async def update_order_status(self, order_id, status):
            calls.append(("status", order_id, status))

    delivery = FakeDelivery()
    query = FakeQuery("paybal:vip_access:", user_id=111)
    run(store._checkout_balance_locked(
        query, DB(), SimpleNamespace(), delivery, None))
    assert calls[0] == (111, 1000, 55)
    assert delivery.fulfilled == [55]


def test_passe_escapa_nick(monkeypatch):
    async def fake_resolve(config, db, code):
        return SimpleNamespace(
            available=True, delivery="passe", title="Passe",
            stock=-1, price=Decimal("5.00"))

    async def fake_price(db, rp, user_id):
        return Decimal("5.00"), False, 0

    monkeypatch.setattr(store, "resolve_product", fake_resolve)
    monkeypatch.setattr(store, "_effective_price", fake_price)

    class State:
        async def get_data(self):
            return {"product_code": "passe"}

        async def clear(self):
            pass

    class Passe:
        async def confirmar(self, game_id, region=None):
            return SimpleNamespace(ok=True, data={
                "nickname": "<b>hack</b>&", "nivel": "<i>9</i>",
                "regiao": "BR"})

    checking = FakeMessage()
    message = SimpleNamespace(
        text="123456789",
        from_user=SimpleNamespace(id=111),
        answer=lambda text, **kw: _async(checking),
    )
    config = SimpleNamespace(default_region="BR")
    run(store.purchase_receive_id(
        message, State(), config, SimpleNamespace(), Passe()))
    assert checking.edits
    text = checking.edits[0]
    assert "&lt;b&gt;hack&lt;/b&gt;&amp;" in text
    assert "<b>hack</b>" not in text


# ------------------------------------------------------------------ suporte

def make_agent(order, db_extra=None):
    agent = SupportAgent.__new__(SupportAgent)
    agent.config = SimpleNamespace(admin_ids=[999], products={})
    agent.gateway = SimpleNamespace(
        get_status=lambda pid: (_ for _ in ()).throw(
            AssertionError("get_status direto não pode ser usado")))
    agent.delivery = FakeDelivery()
    agent.bot = FakeBot()

    class DB:
        async def get_order(self, order_id):
            return dict(order)

        async def get_order_by_payment(self, payment_id):
            return dict(order)

    agent.db = DB()
    return agent


def test_suporte_verificar_usa_handle_payment_update(monkeypatch):
    order = {"id": 42, "user_id": 111, "status": "pending",
             "paid_with": "pix", "payment_id": "pay1", "amount": "14.00"}
    agent = make_agent(order)
    calls = []

    async def fake_handle(db, gateway, delivery, order_, payment_id, config=None):
        calls.append((order_["id"], payment_id))
        return "mismatch"

    monkeypatch.setattr("app.webhook.handle_payment_update", fake_handle)
    result = run(agent._tool_verificar_pagamento(111, False, {"order_id": 42}))
    assert calls == [(42, "pay1")]
    assert result["resultado"] == "mismatch"
    assert result["entrega_ok"] is False
    assert agent.delivery.fulfilled == []


def test_suporte_reentregar_refunded_bloqueado():
    order = {"id": 42, "user_id": 111, "status": "refunded",
             "paid_with": "pix", "payment_id": "pay1", "amount": "14.00"}
    agent = make_agent(order)
    result = run(agent._tool_reentregar_pedido(999, True, {"order_id": 42}))
    assert "bloqueada" in result["obs"]
    assert agent.delivery.fulfilled == []


# ------------------------------------------------------------------ FFHub

def ffhub_request(monkeypatch, status, payload):
    api = ffhub_shop.FFHubShopApi("https://exemplo.invalid", "chave")

    class FakeResp:
        def __init__(self):
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class FakeSession:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def request(self, method, url, **kwargs):
            return FakeResp()

    async def fake_read(resp):
        return json.dumps(payload).encode(), False

    monkeypatch.setattr(ffhub_shop.aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(ffhub_shop, "read_body_tolerant", fake_read)
    return run(api._request("POST", "/api/buy/gift", {"gift_id": "1"}))


@pytest.mark.parametrize("payload", [
    {"erro": "saldo insuficiente"},
    {"error": "invalid uid"},
    {"sucesso": True, "erro": "falhou"},
    {"success": False},
])
def test_ffhub_200_com_erro_e_falha(monkeypatch, payload):
    result = ffhub_request(monkeypatch, 200, payload)
    assert result.ok is False


def test_ffhub_200_sucesso_sem_erro_ok(monkeypatch):
    result = ffhub_request(
        monkeypatch, 200, {"sucesso": True, "mensagem": "enviado"})
    assert result.ok is True


def test_ffhub_503_fora_do_reembolso_seguro():
    result = FFHubResult(ok=False, status=503, data={}, error="unavailable")
    assert failure_kind(result) == "unavailable"
    assert failure_is_safe_to_refund(result) is False
    # Sanidade: falha definitiva continua reembolsável.
    invalid = FFHubResult(ok=False, status=400, data={}, error="uid invalido")
    assert failure_is_safe_to_refund(invalid) is True
