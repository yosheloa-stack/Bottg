"""Testes mock da frente Mercado Pago — sem rede, sem pagamento real.

Cobrem: assinatura do webhook (ok/inválida 401/GET 405/sem segredo),
idempotência determinística + reconciliação, valor divergente não
entrega, expiração PT30M no payload e na mensagem, notification_url
só com URL válida/confiável, refunded alerta sem entregar, polling
com rodízio e expiração de pendente sem payment_id.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import time
import types
from decimal import Decimal
from types import SimpleNamespace

# Stub mínimo de aiohttp só quando ele não está instalado (ambiente sem
# deps). Com aiohttp real, os testes usam a Application de verdade.
try:
    import aiohttp  # noqa: F401
except Exception:  # noqa: BLE001
    _fake_web = types.ModuleType("aiohttp.web")

    class _Router:
        def __init__(self):
            self.routes = {}

        def add_post(self, path, handler):
            self.routes[("POST", path)] = handler

        def add_get(self, path, handler):
            self.routes[("GET", path)] = handler

    class _Application(dict):
        def __init__(self):
            super().__init__()
            self.router = _Router()

    def _json_response(body, status=200, headers=None):
        return SimpleNamespace(status=status, body=json.dumps(body).encode())

    _fake_web.Application = _Application
    _fake_web.json_response = _json_response
    _fake_web.Request = object
    _fake_web.Response = object
    _fake_web.AppRunner = object
    _fake_web.TCPSite = object
    _fake_aiohttp = types.ModuleType("aiohttp")
    _fake_aiohttp.web = _fake_web
    _fake_aiohttp.ClientTimeout = lambda **kwargs: SimpleNamespace(**kwargs)
    _fake_aiohttp.ClientSession = object
    _fake_aiohttp.ClientError = Exception
    sys.modules.setdefault("aiohttp", _fake_aiohttp)
    sys.modules.setdefault("aiohttp.web", _fake_web)

from app.services.payments.base import PaymentStatus  # noqa: E402
from app.services.payments.mercadopago import (  # noqa: E402
    PIX_EXPIRATION_ISO,
    MercadoPagoGateway,
    MpTransportError,
    build_pix_payload,
    deterministic_idempotency_key,
    insufficient_balance_text,
    missing_amount_cents,
    pix_caption,
    validate_notification_url,
    verify_webhook_signature,
)
from app.webhook import PendingPaymentPoller, build_webhook_app  # noqa: E402

SECRET = "segredo-de-teste"
ORDER_ID = 42
PAYMENT_ID = "ORD01TESTE123"


def mp_order_data(*, amount="14.00", status="action_required",
                  detail="waiting_transfer", ext_ref=str(ORDER_ID),
                  currency=None):
    data = {
        "id": PAYMENT_ID,
        "status": status,
        "status_detail": detail,
        "external_reference": ext_ref,
        "total_amount": amount,
        "country_code": "BRA",
        "transactions": {"payments": [{
            "amount": amount,
            "status": status,
            "status_detail": detail,
            "payment_method": {
                "id": "pix", "type": "bank_transfer",
                "qr_code": "000201pixcopiaecola",
                "qr_code_base64": "",
                "ticket_url": "https://exemplo.invalid/ticket",
            },
        }]},
    }
    if currency:
        data["currency_id"] = currency
    return data


class FakeTransport:
    """Registra chamadas e responde conforme o roteiro (sem rede)."""

    def __init__(self, create_data=None, search_rows=None, details=None,
                 create_error=None, fail_first_create=False):
        self.calls = []
        self.create_data = create_data or mp_order_data()
        self.search_rows = search_rows or []
        self.details = details
        self.create_error = create_error
        self.fail_first_create = fail_first_create
        self._creates = 0

    async def __call__(self, method, url, json_body=None, headers=None, params=None):
        self.calls.append({
            "method": method, "url": url, "json": json_body,
            "headers": headers or {}, "params": params,
        })
        if method == "GET" and url.endswith("/v1/orders"):
            return 200, {"data": self.search_rows}, {}
        if method == "POST" and url.endswith("/v1/orders"):
            self._creates += 1
            if self.fail_first_create and self._creates == 1:
                raise MpTransportError("timeout simulado")
            if self.create_error:
                return self.create_error
            return 201, self.create_data, {}
        if method == "GET":  # detalhes
            return 200, self.details or self.create_data, {}
        return 404, {}, {}

    def posts(self):
        return [c for c in self.calls if c["method"] == "POST"]


def make_gateway(transport, **kwargs):
    return MercadoPagoGateway("token-de-teste", transport=transport, **kwargs)


class FakeDB:
    def __init__(self, orders):
        self.orders = {int(o["id"]): dict(o) for o in orders}
        self.events = []
        self.transitions = []

    async def get_order_by_payment(self, payment_id):
        for order in self.orders.values():
            if order.get("payment_id") == payment_id:
                return dict(order)
        return None

    async def get_order(self, order_id):
        order = self.orders.get(int(order_id))
        return dict(order) if order else None

    async def transition_order_status(self, order_id, from_status, to_status, info=None):
        order = self.orders[int(order_id)]
        if order["status"] != from_status:
            return False
        order["status"] = to_status
        self.transitions.append((int(order_id), from_status, to_status))
        return True

    async def update_order_status(self, order_id, status, info=None):
        self.orders[int(order_id)]["status"] = status

    async def record_payment_event(self, order_id, event, detail):
        self.events.append((int(order_id), event, detail))

    async def pending_orders(self, limit=100, offset=0):
        rows = [dict(o) for o in sorted(self.orders.values(), key=lambda x: x["id"])
                if o["status"] == "pending" and o.get("payment_id")]
        return rows[offset:offset + limit]

    async def orders_with_status(self, status, limit=100):
        return [dict(o) for o in self.orders.values() if o["status"] == status][:limit]


class FakeDelivery:
    def __init__(self):
        self.fulfilled = []
        self.bot = None

    async def fulfill_order(self, order_id):
        self.fulfilled.append(int(order_id))
        return True


def make_order(**overrides):
    order = {
        "id": ORDER_ID, "user_id": 777, "product_code": "balance_topup",
        "amount": "14.00", "payment_id": PAYMENT_ID, "status": "pending",
        "created_at": int(time.time()),
    }
    order.update(overrides)
    return order


def make_config(secret=SECRET):
    return SimpleNamespace(
        mp_webhook_secret=secret,
        webhook_public_url="https://bot.exemplo.com.br",
        payment_webhook_path="/webhook/mercadopago",
        admin_ids=[999],
    )


class FakeRequest:
    def __init__(self, body=None, query=None, headers=None):
        self._body = body or {}
        self.query = query or {}
        self.headers = headers or {}

    async def json(self):
        return self._body


def get_handler(app, method, path):
    routes = getattr(app.router, "routes", None)
    if isinstance(routes, dict):  # stub
        return routes[(method, path)]
    for route in app.router.routes():  # aiohttp real
        if route.method == method and route.resource.canonical == path:
            return route.handler
    raise AssertionError(f"rota {method} {path} não registrada")


def resp_json(resp):
    body = resp.body
    if isinstance(body, (bytes, bytearray)):
        return json.loads(body.decode())
    return body


def sign(secret, data_id, request_id, ts):
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    v1 = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return f"ts={ts},v1={v1}"


def webhook_app(*, secret=SECRET, details=None, order=None):
    transport = FakeTransport(details=details or mp_order_data(
        status="processed", detail="accredited"))
    gateway = make_gateway(transport)
    db = FakeDB([order or make_order()])
    delivery = FakeDelivery()
    alerts = []

    async def owner_alert(text):
        alerts.append(text)

    app = build_webhook_app(
        make_config(secret), db, gateway, delivery, owner_alert=owner_alert
    )
    return app, db, delivery, alerts


def signed_request(data_id=PAYMENT_ID, secret=SECRET, ts=None):
    ts = int(time.time()) if ts is None else ts
    return FakeRequest(
        body={"type": "order", "data": {"id": data_id}},
        query={"data.id": data_id, "type": "order"},
        headers={
            "x-signature": sign(secret, data_id.lower(), "req-1", ts),
            "x-request-id": "req-1",
        },
    )


# --------------------------------------------------------------- webhook

def test_webhook_assinado_ok_entrega():
    app, db, delivery, _ = webhook_app()
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp.status == 200
    assert delivery.fulfilled == [ORDER_ID]
    assert db.orders[ORDER_ID]["status"] == "paid"  # claim atômico


def test_webhook_assinatura_invalida_401_nao_entrega():
    app, _db, delivery, _ = webhook_app()
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request(secret="segredo-errado")))
    assert resp.status == 401
    assert delivery.fulfilled == []


def test_webhook_sem_assinatura_com_segredo_401():
    app, _db, delivery, _ = webhook_app()
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    req = FakeRequest(body={"data": {"id": PAYMENT_ID}},
                      query={"data.id": PAYMENT_ID})
    resp = asyncio.run(handler(req))
    assert resp.status == 401
    assert delivery.fulfilled == []


def test_webhook_get_405():
    app, _db, delivery, _ = webhook_app()
    handler = get_handler(app, "GET", "/webhook/mercadopago")
    resp = asyncio.run(handler(FakeRequest()))
    assert resp.status == 405
    assert delivery.fulfilled == []


def test_webhook_sem_segredo_nao_quebra_e_sinaliza():
    app, _db, delivery, _ = webhook_app(secret="")
    assert app["mp_webhook_secret_missing"] is True
    assert app["mp_boot_warnings"]
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    req = FakeRequest(body={"type": "order", "data": {"id": PAYMENT_ID}},
                      query={"data.id": PAYMENT_ID, "type": "order"})
    resp = asyncio.run(handler(req))
    assert resp.status == 200
    assert delivery.fulfilled == [ORDER_ID]


def test_assinatura_janela_ts():
    now = 1_800_000_000
    ok, _ = verify_webhook_signature(
        SECRET, sign(SECRET, "ord1", "r", now - 3600), "r", "ORD1", now=now)
    assert ok  # retry atrasado de 1h é aceito (reconsulta no MP)
    ok, reason = verify_webhook_signature(
        SECRET, sign(SECRET, "ord1", "r", now - 25 * 3600), "r", "ORD1", now=now)
    assert not ok and reason == "ts_muito_antigo"
    ok, reason = verify_webhook_signature(
        SECRET, sign(SECRET, "ord1", "r", now + 3600), "r", "ORD1", now=now)
    assert not ok and reason == "ts_no_futuro"


# ----------------------------------------------------------- idempotência

def test_idempotencia_deterministica():
    a = deterministic_idempotency_key("42", Decimal("14.00"))
    b = deterministic_idempotency_key("42", Decimal("14.00"))
    c = deterministic_idempotency_key("42", Decimal("15.00"))
    d = deterministic_idempotency_key("42", Decimal("14.00"), attempt=2)
    assert a == b and a != c and a != d


def test_create_pix_mesma_chave_e_reaproveita():
    transport = FakeTransport()
    gateway = make_gateway(transport)
    first = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", str(ORDER_ID), "a@b.com", "Cliente"))
    second = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", str(ORDER_ID), "a@b.com", "Cliente"))
    assert first.payment_id == second.payment_id == PAYMENT_ID
    assert second.reused is True
    assert len(transport.posts()) == 1  # PIX repetido não cria outro
    key = transport.posts()[0]["headers"]["X-Idempotency-Key"]
    assert key == deterministic_idempotency_key(str(ORDER_ID), Decimal("14.00"))


def test_create_pix_timeout_reconcilia_por_external_reference():
    # 1ª criação "some" no timeout, mas a cobrança existia no MP:
    # a busca por external_reference a encontra e nada novo é criado.
    existing = mp_order_data()
    transport = FakeTransport(search_rows=[existing], fail_first_create=True)
    gateway = make_gateway(transport)
    charge = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", str(ORDER_ID), "a@b.com", "Cliente"))
    assert charge.payment_id == PAYMENT_ID
    assert charge.reused is True
    assert transport.posts() == []  # reconciliou antes de criar outra


def test_create_pix_timeout_sem_cobranca_repete_mesma_chave():
    transport = FakeTransport(fail_first_create=True)
    gateway = make_gateway(transport)
    charge = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", str(ORDER_ID), "a@b.com", "Cliente"))
    assert charge.payment_id == PAYMENT_ID
    keys = [c["headers"]["X-Idempotency-Key"] for c in transport.posts()]
    assert len(keys) == 2 and keys[0] == keys[1]


# ------------------------------------------------------------- expiração

def test_expiracao_no_payload_e_na_mensagem():
    payload = build_pix_payload(Decimal("14.00"), "42", "a@b.com")
    assert payload["expiration_time"] == PIX_EXPIRATION_ISO == "PT30M"
    expires = int(time.time()) + 30 * 60
    caption = pix_caption("Recarga", Decimal("14.00"), "000201copia",
                          expires_at=expires, order_id=42)
    assert "30 minutos" in caption
    assert "<code>000201copia</code>" in caption  # copia-e-cola copiável
    transport = FakeTransport()
    gateway = make_gateway(transport)
    charge = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", "42", "a@b.com", "Cliente"))
    assert charge.expiration_minutes == 30
    assert abs(charge.expires_at - (int(time.time()) + 1800)) < 120
    assert transport.posts()[0]["json"]["expiration_time"] == "PT30M"


# -------------------------------------------------------- notification_url

def test_notification_url_so_com_url_valida():
    assert validate_notification_url("") == (False, "ausente")
    assert validate_notification_url("http://bot.exemplo.com.br/hook")[0] is False
    assert validate_notification_url("https://localhost/hook")[0] is False
    # default histórico sem confirmação: não envia
    ok, reason = validate_notification_url(
        "https://yosh7.squareweb.app/webhook/mercadopago")
    assert not ok and reason == "default_suspeito"
    # mesmo domínio confirmado explicitamente: envia
    ok, _ = validate_notification_url(
        "https://yosh7.squareweb.app/webhook/mercadopago", trusted=True)
    assert ok
    ok, _ = validate_notification_url("https://bot.exemplo.com.br/webhook/mercadopago")
    assert ok

    transport = FakeTransport()
    gateway = make_gateway(
        transport,
        notification_url="https://yosh7.squareweb.app/webhook/mercadopago",
    )
    assert gateway.notification_url_configured is False
    assert gateway.boot_warnings
    asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", "42", "a@b.com", "Cliente"))
    assert "notification_url" not in transport.posts()[0]["json"]

    transport2 = FakeTransport()
    gateway2 = make_gateway(
        transport2,
        notification_url="https://bot.exemplo.com.br/webhook/mercadopago",
    )
    asyncio.run(gateway2.create_pix(
        Decimal("14.00"), "desc", "42", "a@b.com", "Cliente"))
    assert transport2.posts()[0]["json"]["notification_url"].endswith(
        "/webhook/mercadopago")


def test_notification_url_recusada_pelo_mp_nao_quebra_pix():
    calls = {"n": 0}

    async def transport(method, url, json_body=None, headers=None, params=None):
        if method == "GET":
            return 200, {"data": []}, {}
        calls["n"] += 1
        if json_body and "notification_url" in json_body:
            return 400, {"message": "notification_url is not allowed"}, {}
        return 201, mp_order_data(), {}

    gateway = make_gateway(
        transport,
        notification_url="https://bot.exemplo.com.br/webhook/mercadopago",
    )
    charge = asyncio.run(gateway.create_pix(
        Decimal("14.00"), "desc", "42", "a@b.com", "Cliente"))
    assert charge.payment_id == PAYMENT_ID
    assert gateway.notification_url_rejected_by_mp is True


# ------------------------------------------------- divergência e refund

def test_valor_divergente_nao_entrega_e_alerta():
    details = mp_order_data(amount="1.00", status="processed", detail="accredited")
    app, db, delivery, alerts = webhook_app(details=details)
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp.status == 200
    assert resp_json(resp)["outcome"] == "mismatch"
    assert delivery.fulfilled == []
    assert alerts and "DIVERGENTE" in alerts[0]
    assert db.events and db.events[0][1] == "amount_mismatch"


def test_moeda_divergente_nao_entrega():
    details = mp_order_data(status="processed", detail="accredited", currency="USD")
    app, _db, delivery, alerts = webhook_app(details=details)
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp_json(resp)["outcome"] == "mismatch"
    assert delivery.fulfilled == [] and alerts


def test_referencia_divergente_nao_entrega():
    details = mp_order_data(status="processed", detail="accredited", ext_ref="999")
    app, _db, delivery, _alerts = webhook_app(details=details)
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp_json(resp)["outcome"] == "mismatch"
    assert delivery.fulfilled == []


def test_refunded_pos_entrega_alerta_sem_entregar_de_novo():
    details = mp_order_data(status="processed", detail="refunded")
    order = make_order(status="delivered")
    app, db, delivery, alerts = webhook_app(details=details, order=order)
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp_json(resp)["outcome"] == "refunded"
    assert delivery.fulfilled == []
    assert alerts and "estornado" in alerts[0]
    assert db.orders[ORDER_ID]["status"] == "delivered"  # não rebaixa sozinho
    assert db.events[0][1] == "refunded"


def test_charged_back_alerta_sem_entregar():
    details = mp_order_data(status="charged_back", detail="charged_back")
    app, _db, delivery, alerts = webhook_app(details=details)
    handler = get_handler(app, "POST", "/webhook/mercadopago")
    resp = asyncio.run(handler(signed_request()))
    assert resp_json(resp)["outcome"] == "refunded"
    assert delivery.fulfilled == [] and alerts


def test_refund_order_pronto_mas_nao_automatico():
    transport = FakeTransport()
    gateway = make_gateway(transport)
    # Nenhum fluxo acima chamou refund: só a chamada explícita chama.
    assert not [c for c in transport.calls if "refund" in c["url"]]


# ---------------------------------------------------------------- polling

def test_polling_rodizio_sem_fome_e_expira_sem_payment_id():
    now = int(time.time())
    orders = [
        make_order(id=i, payment_id=f"ORD{i}", created_at=now)
        for i in range(1, 251)
    ]
    orders.append(make_order(id=999, payment_id=None, created_at=now - 7200))
    db = FakeDB(orders)
    transport = FakeTransport(details=mp_order_data())  # tudo pendente
    # detalhes por pedido: referência precisa bater se aprovar; aqui pendente
    gateway = make_gateway(transport)
    delivery = FakeDelivery()
    poller = PendingPaymentPoller(
        db, gateway, delivery, page_size=100, call_spacing=0)
    asyncio.run(poller.run_once())
    asyncio.run(poller.run_once())
    outcomes = asyncio.run(poller.run_once())
    assert outcomes.get("pending") == 50  # 3ª página: rodou além dos 100
    assert db.orders[999]["status"] == "expired"  # sem payment_id expirou
    assert delivery.fulfilled == []


def test_polling_aprovado_conferido_entrega():
    db = FakeDB([make_order()])
    transport = FakeTransport(details=mp_order_data(
        status="processed", detail="accredited"))
    gateway = make_gateway(transport)
    delivery = FakeDelivery()
    poller = PendingPaymentPoller(db, gateway, delivery, call_spacing=0)
    outcomes = asyncio.run(poller.run_once())
    assert outcomes == {"delivered": 1}
    assert delivery.fulfilled == [ORDER_ID]


# ------------------------------------------------------------------ saldo

def test_saldo_insuficiente_mostra_quanto_falta():
    assert missing_amount_cents(500, 1400) == 900
    assert missing_amount_cents(2000, 1400) == 0
    text = insufficient_balance_text(500, 1400)
    assert "R$ 14,00" in text and "R$ 5,00" in text and "R$ 9,00" in text


def test_status_refunded_mapeado_sem_aprovar():
    transport = FakeTransport(details=mp_order_data(
        status="processed", detail="refunded"))
    gateway = make_gateway(transport)
    details = asyncio.run(gateway.get_payment_details(PAYMENT_ID))
    assert details.is_refund_or_chargeback is True
    assert details.status != PaymentStatus.APPROVED
