"""Gateway de pagamento Mercado Pago (PIX) — Orders API.

Usa a API REST do Mercado Pago diretamente (sem SDK) via aiohttp.

Regras de segurança/idempotência (auditoria Bottg 2026-12-15):

- ``external_reference`` é estável por pedido (o ``order_id`` local) e a
  ``X-Idempotency-Key`` é determinística (UUIDv5 de referência+valor+
  tentativa lógica): retry da mesma cobrança nunca cria outra.
- Timeout/erro de rede na criação é incerto: antes de criar de novo, a
  cobrança é reconciliada por ``external_reference`` (busca na Orders API);
  o retry usa a MESMA chave de idempotência.
- A cobrança nasce com ``expiration_time=PT30M`` (30 min) e a validade
  local (``MpPixCharge.expires_at``) é a mesma mostrada ao cliente.
- ``notification_url`` só é enviada com URL pública https confiável.
  URL vazia, placeholder, localhost ou o default histórico suspeito
  (sem confirmação explícita) NÃO é enviada; o motivo fica em
  ``gateway.notification_url_status`` para o boot alertar o dono.
  Se o MP recusar o campo (a Orders API pode não aceitá-lo), a criação
  é repetida uma vez sem ele — o PIX nunca quebra por causa disso.
- Aprovação só é aceita conferindo valor, moeda (BRL quando o MP a
  informa) e ``external_reference`` contra o pedido local
  (``verify_approved_payment``).
- Refund/chargeback são detectados em ``get_payment_details``
  (``is_refund_or_chargeback``). ``refund_order`` existe pronto, mas
  NUNCA é chamado automaticamente: estorno é decisão do dono.
- O token vem só de config/env (``MercadoPagoGateway.from_config``).
  Se alguém construir o gateway com token vindo do banco/painel
  (``token_source="database"``), isso fica sinalizado em
  ``gateway.token_from_database`` para o boot alertar. O token nunca
  é logado.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

try:  # aiohttp existe em produção; testes podem injetar transport.
    import aiohttp
except Exception:  # noqa: BLE001
    aiohttp = None  # type: ignore[assignment]

from app.services.payments.base import PaymentGateway, PaymentStatus, PixCharge

logger = logging.getLogger(__name__)

API_URL = "https://api.mercadopago.com"
TIMEOUT_SECONDS = 30
# Espera mínima/máxima depois de um 429 (limite de requisições) do MP.
RATE_LIMIT_MIN_BACKOFF = 60
RATE_LIMIT_MAX_BACKOFF = 600

# Validade da cobrança PIX: 30 minutos na Orders API e localmente.
PIX_EXPIRATION_MINUTES = 30
PIX_EXPIRATION_SECONDS = PIX_EXPIRATION_MINUTES * 60
PIX_EXPIRATION_ISO = f"PT{PIX_EXPIRATION_MINUTES}M"

# Assinatura de webhook: relógio adiantado tolerado 5 min; webhook
# atrasado (retry do MP com o servidor fora do ar) tolerado até 24h.
# Replay não entrega nada sozinho: o corpo nunca é confiável, o status
# é sempre reconsultado no MP e a entrega é idempotente.
WEBHOOK_TS_FUTURE_TOLERANCE = 5 * 60
WEBHOOK_TS_PAST_TOLERANCE = 24 * 60 * 60

# Default histórico de WEBHOOK_PUBLIC_URL no config.py. Se ele vier sem
# confirmação explícita de que é o domínio real, tratamos como suspeito
# e não enviamos notification_url para um endereço possivelmente errado.
SUSPECT_DEFAULT_HOSTS = {"yosh7.squareweb.app"}
_PLACEHOLDER_HOSTS = {
    "localhost",
    "example.com",
    "example.org",
    "seu-dominio.com",
    "seudominio.com",
    "dominio.com",
}
_EXTERNAL_REFERENCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IDEMPOTENCY_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")
_TZ_BR = ZoneInfo("America/Sao_Paulo")

_STATUS_MAP = {
    "pending": PaymentStatus.PENDING,
    "in_process": PaymentStatus.PENDING,
    "authorized": PaymentStatus.PENDING,
    "approved": PaymentStatus.APPROVED,
    "rejected": PaymentStatus.REJECTED,
    "cancelled": PaymentStatus.CANCELLED,
    "canceled": PaymentStatus.CANCELLED,
    "refunded": PaymentStatus.CANCELLED,
    "charged_back": PaymentStatus.CANCELLED,
    "expired": PaymentStatus.EXPIRED,
}

_ORDER_STATUS_MAP = {
    "created": PaymentStatus.PENDING,
    "processing": PaymentStatus.PENDING,
    "action_required": PaymentStatus.PENDING,
    "processed": PaymentStatus.APPROVED,
    "failed": PaymentStatus.REJECTED,
    "canceled": PaymentStatus.CANCELLED,
    "cancelled": PaymentStatus.CANCELLED,
    "expired": PaymentStatus.EXPIRED,
    "refunded": PaymentStatus.CANCELLED,
    "charged_back": PaymentStatus.CANCELLED,
}

_REFUND_MARKERS = {"refunded", "charged_back", "chargeback", "refunded_partial"}

# transport(method, url, json_body=, headers=, params=) -> (status, data, headers)
Transport = Callable[..., Awaitable[tuple[int, dict, dict]]]


class MpTransportError(RuntimeError):
    """Erro de rede/timeout: o resultado no MP é incerto."""


@dataclass
class MpPixCharge(PixCharge):
    """PixCharge + validade/referência para a mensagem e o polling."""

    expires_at: int = 0  # epoch; igual à expiração da cobrança (30 min)
    expiration_minutes: int = PIX_EXPIRATION_MINUTES
    external_reference: str = ""
    idempotency_key: str = ""
    reused: bool = False  # reaproveitou cobrança pendente do mesmo pedido


@dataclass
class PaymentDetails:
    """Detalhes reconsultados no MP (nunca vindos do corpo do webhook)."""

    payment_id: str
    status: PaymentStatus
    raw_status: str = ""
    status_detail: str = ""
    amount: Optional[Decimal] = None
    currency: Optional[str] = None  # None = MP não informou
    external_reference: Optional[str] = None
    is_refund_or_chargeback: bool = False
    expires_at: Optional[int] = None


@dataclass
class VerificationResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- helpers

def external_reference_for_order(order_id: int | str) -> str:
    """Referência externa estável por pedido (nunca muda entre retries)."""
    return str(order_id).strip()


def deterministic_idempotency_key(
    external_reference: str,
    amount: Decimal | str,
    attempt: int = 1,
    variant: str = "",
) -> str:
    """Mesma cobrança lógica = mesma chave; tentativa nova = chave nova.

    ``attempt`` só muda quando a cobrança anterior expirou/cancelou e uma
    nova é gerada de propósito para o mesmo pedido.
    """
    amount_text = f"{Decimal(amount).quantize(Decimal('0.01')):.2f}"
    seed = (
        f"bottg:mp:pix:{external_reference}:{amount_text}:"
        f"attempt={int(attempt)}:{variant}"
    )
    return str(uuid.uuid5(_IDEMPOTENCY_NAMESPACE, seed))


def validate_notification_url(
    url: str, trusted: bool | None = None
) -> tuple[bool, str]:
    """(pode_enviar, motivo). URL errada nunca vai para o MP."""
    url = (url or "").strip()
    if not url:
        return False, "ausente"
    if trusted is False:
        return False, "nao_confirmada"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False, "invalida"
    if parsed.username or parsed.password:
        return False, "invalida"
    if (
        host in _PLACEHOLDER_HOSTS
        or host.endswith((".local", ".test", ".invalid", ".example"))
        or host in {"127.0.0.1", "0.0.0.0", "::1"}
        or host.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.",
                            "172.19.", "172.2", "172.30.", "172.31."))
    ):
        return False, "placeholder_ou_local"
    if host in SUSPECT_DEFAULT_HOSTS and trusted is not True:
        return False, "default_suspeito"
    return True, "ok"


def mp_error_message(data: dict) -> str:
    """Extrai código+mensagem do erro do MP em qualquer formato conhecido.

    Orders API devolve ``{"errors": [{"code": ..., "message": ...}]}``;
    Payments API devolve ``{"message": ..., "error": ..., "cause": [...]}``.
    Sem isso o log só mostrava "erro desconhecido" (pedido #252, 17/12).
    """
    if not isinstance(data, dict):
        return "erro desconhecido"
    parts: list[str] = []
    errors = data.get("errors")
    if isinstance(errors, list):
        for err in errors[:3]:
            if isinstance(err, dict):
                code = str(err.get("code") or "").strip()
                msg = str(err.get("message") or err.get("description") or "").strip()
                parts.append(f"{code}: {msg}".strip(": ") if code or msg else "")
            elif err:
                parts.append(str(err))
    elif isinstance(errors, dict):
        for code, msg in list(errors.items())[:3]:
            parts.append(f"{code}: {msg}")
    cause = data.get("cause")
    if isinstance(cause, list):
        for item in cause[:3]:
            if isinstance(item, dict):
                code = str(item.get("code") or "").strip()
                desc = str(item.get("description") or item.get("message") or "").strip()
                if code or desc:
                    parts.append(f"{code}: {desc}".strip(": "))
    for key in ("message", "error"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    text = " | ".join(part for part in parts if part)
    return text[:300] or "erro desconhecido"


def build_pix_payload(
    amount: Decimal,
    external_reference: str,
    payer_email: str,
    notification_url: str = "",
) -> dict:
    """Payload da Orders API com expiração alinhada (PT30M)."""
    amount_text = f"{Decimal(amount).quantize(Decimal('0.01')):.2f}"
    payload: dict[str, Any] = {
        "type": "online",
        "total_amount": amount_text,
        "external_reference": str(external_reference),
        "processing_mode": "automatic",
        "expiration_time": PIX_EXPIRATION_ISO,
        "transactions": {
            "payments": [
                {
                    "amount": amount_text,
                    "payment_method": {"id": "pix", "type": "bank_transfer"},
                }
            ]
        },
        "payer": {"email": payer_email or "cliente@bottg.com"},
    }
    if notification_url:
        payload["notification_url"] = notification_url
    return payload


def pix_caption(
    description: str,
    amount: Decimal,
    qr_code: str,
    expires_at: int | None = None,
    *,
    title: str = "PIX GERADO",
    order_id: int | str | None = None,
) -> str:
    """Mensagem do PIX: copia-e-cola copiável (<code>) + validade real."""
    amount_text = f"{Decimal(amount).quantize(Decimal('0.01')):.2f}".replace(".", ",")
    if expires_at:
        until = datetime.fromtimestamp(int(expires_at), _TZ_BR).strftime("%H:%M")
        validity = (
            f"Válido por <b>{PIX_EXPIRATION_MINUTES} minutos</b> "
            f"(até <b>{until}</b>). Depois disso, gere um novo PIX."
        )
    else:
        validity = f"Válido por <b>{PIX_EXPIRATION_MINUTES} minutos</b>."
    lines = [f"<b>{html.escape(title)}</b>", "━━━━━━━━━━━━━━━━━━━━"]
    if order_id is not None:
        lines.append(f"Pedido: <code>#{html.escape(str(order_id))}</code>")
    if description:
        lines.append(html.escape(description))
    lines += [f"Valor: <b>R$ {amount_text}</b>", validity, ""]
    if qr_code:
        lines += [
            "Pix copia e cola (toque para copiar):",
            f"<code>{html.escape(qr_code)}</code>",
            "",
        ]
    lines += [
        "Depois de pagar, toque em <b>Já paguei / verificar</b>.",
        "",
        "<i>Aguardando pagamento...</i>",
    ]
    return "\n".join(lines)


def missing_amount_cents(balance_cents: int, price_cents: int) -> int:
    """Quanto falta de saldo para pagar ``price_cents`` (0 se já basta)."""
    return max(0, int(price_cents) - int(balance_cents))


def _money_cents(cents: int) -> str:
    reais, cent = divmod(abs(int(cents)), 100)
    return f"R$ {reais:,}".replace(",", ".") + f",{cent:02d}"


def insufficient_balance_text(balance_cents: int, price_cents: int) -> str:
    """Texto de saldo insuficiente mostrando exatamente quanto falta."""
    missing = missing_amount_cents(balance_cents, price_cents)
    return (
        "<b>Saldo insuficiente</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Valor da compra: <b>{_money_cents(price_cents)}</b>\n"
        f"Seu saldo: <b>{_money_cents(balance_cents)}</b>\n"
        f"Faltam: <b>{_money_cents(missing)}</b>\n\n"
        "Toque no botão abaixo para gerar um PIX só do valor que falta. "
        "Assim que cair, pague de novo com saldo."
    )


def parse_x_signature(header: str | None) -> dict[str, str]:
    """'ts=...,v1=...' -> {'ts': ..., 'v1': ...} ({} se malformado)."""
    parts: dict[str, str] = {}
    for chunk in str(header or "").split(","):
        if "=" in chunk:
            key, value = chunk.split("=", 1)
            parts[key.strip()] = value.strip()
    return parts


def verify_webhook_signature(
    secret: str,
    x_signature: str | None,
    x_request_id: str | None,
    data_id: str | None,
    *,
    now: float | None = None,
) -> tuple[bool, str]:
    """Valida o HMAC do MP. Retorna (ok, motivo) sem vazar o segredo.

    Manifest: ``id:<data.id>;request-id:<x-request-id>;ts:<ts>;``
    Aceita o data.id como veio e em minúsculas (a doc do MP manda
    minúsculas para IDs alfanuméricos; os dois exigem o segredo).
    """
    if not (secret or "").strip():
        return False, "sem_segredo"
    parts = parse_x_signature(x_signature)
    ts_raw, v1 = parts.get("ts", ""), parts.get("v1", "")
    if not ts_raw or not v1 or not x_request_id or not data_id:
        return False, "cabecalho_ausente_ou_malformado"
    try:
        ts = int(float(ts_raw))
    except ValueError:
        return False, "ts_invalido"
    if ts > 10_000_000_000:  # veio em milissegundos
        ts //= 1000
    current = time.time() if now is None else now
    if ts - current > WEBHOOK_TS_FUTURE_TOLERANCE:
        return False, "ts_no_futuro"
    if current - ts > WEBHOOK_TS_PAST_TOLERANCE:
        return False, "ts_muito_antigo"
    candidates = {str(data_id), str(data_id).lower()}
    for candidate in candidates:
        manifest = f"id:{candidate};request-id:{x_request_id};ts:{ts_raw};"
        expected = hmac.new(
            secret.strip().encode(), manifest.encode(), hashlib.sha256
        ).hexdigest()
        if hmac.compare_digest(expected, v1.lower()):
            return True, "ok"
    return False, "assinatura_invalida"


def verify_approved_payment(details: PaymentDetails, order: dict) -> VerificationResult:
    """Confere valor/moeda/referência do MP contra o pedido local.

    Divergência = NÃO entregar. Moeda ausente na resposta da Orders API
    (ela nem sempre informa) não bloqueia sozinha se valor e referência
    batem exatamente; moeda presente e diferente de BRL bloqueia.
    """
    problems: list[str] = []
    warnings: list[str] = []
    expected_ref = external_reference_for_order(order.get("id", ""))
    if not details.external_reference:
        problems.append("external_reference ausente na resposta do MP")
    elif str(details.external_reference) != expected_ref:
        problems.append(
            f"external_reference divergente (MP={details.external_reference} "
            f"pedido={expected_ref})"
        )
    try:
        expected_amount = Decimal(str(order.get("amount"))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        expected_amount = None
        problems.append("valor do pedido local ilegível")
    if details.amount is None:
        problems.append("valor ausente na resposta do MP")
    elif expected_amount is not None and details.amount.quantize(
        Decimal("0.01")
    ) != expected_amount:
        problems.append(
            f"valor divergente (MP={details.amount} pedido={expected_amount})"
        )
    if details.currency:
        if str(details.currency).upper() != "BRL":
            problems.append(f"moeda divergente (MP={details.currency}, esperado BRL)")
    else:
        warnings.append("MP não informou a moeda; valor e referência conferidos")
    return VerificationResult(ok=not problems, problems=problems, warnings=warnings)


def _decimal_or_none(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _parse_expiry(value: Any) -> Optional[int]:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def details_from_mp_data(identifier: str, data: dict, *, is_order: bool) -> PaymentDetails:
    """Normaliza resposta de /v1/orders/{id} ou /v1/payments/{id}."""
    data = data if isinstance(data, dict) else {}
    payments = ((data.get("transactions") or {}).get("payments") or [])
    payment = payments[0] if payments and isinstance(payments[0], dict) else {}

    raw_status = str(data.get("status") or "").lower()
    status_detail = str(
        data.get("status_detail") or payment.get("status_detail") or ""
    ).lower()
    payment_status = str(payment.get("status") or "").lower()
    markers = {raw_status, status_detail, payment_status}
    is_refund = bool(markers & _REFUND_MARKERS)

    if is_refund:
        status = PaymentStatus.CANCELLED
    elif status_detail == "accredited":
        status = PaymentStatus.APPROVED
    elif status_detail in {"expired"}:
        status = PaymentStatus.EXPIRED
    elif status_detail in {"canceled", "cancelled"}:
        status = PaymentStatus.CANCELLED
    elif is_order:
        status = _ORDER_STATUS_MAP.get(raw_status, PaymentStatus.UNKNOWN)
    else:
        status = _STATUS_MAP.get(raw_status, PaymentStatus.UNKNOWN)

    amount = (
        _decimal_or_none(data.get("total_paid_amount"))
        or _decimal_or_none(payment.get("paid_amount"))
        or _decimal_or_none(data.get("total_amount"))
        or _decimal_or_none(payment.get("amount"))
        or _decimal_or_none(data.get("transaction_amount"))
    )
    # total_paid_amount "0.00" antes do pagamento não é o valor da cobrança.
    if amount is not None and amount == 0:
        amount = (
            _decimal_or_none(data.get("total_amount"))
            or _decimal_or_none(payment.get("amount"))
            or _decimal_or_none(data.get("transaction_amount"))
            or amount
        )
    currency = (
        data.get("currency_id")
        or data.get("currency")
        or payment.get("currency_id")
        or payment.get("currency")
    )
    if not currency and str(data.get("country_code") or "").upper() == "BRA":
        currency = "BRL"
    expires_at = _parse_expiry(
        payment.get("date_of_expiration") or data.get("date_of_expiration")
    )
    return PaymentDetails(
        payment_id=str(data.get("id") or identifier),
        status=status,
        raw_status=raw_status,
        status_detail=status_detail,
        amount=amount,
        currency=str(currency) if currency else None,
        external_reference=(
            str(data["external_reference"])
            if data.get("external_reference") is not None
            else None
        ),
        is_refund_or_chargeback=is_refund,
        expires_at=expires_at,
    )


class MercadoPagoGateway(PaymentGateway):
    def __init__(
        self,
        access_token: str,
        notification_url: str = "",
        *,
        webhook_secret: str = "",
        notification_url_trusted: bool | None = None,
        token_source: str = "config",
        transport: Transport | None = None,
    ) -> None:
        self._token = (access_token or "").strip()
        self._transport = transport
        self.token_source = token_source
        self.token_from_database = token_source in {
            "database", "panel", "owner_settings", "db",
        }
        if self.token_from_database:
            logger.warning(
                "Token do Mercado Pago veio do banco/painel; o correto é "
                "só config/env (MERCADOPAGO_ACCESS_TOKEN). Migrar e rotacionar."
            )
        self.webhook_secret_configured = bool((webhook_secret or "").strip())
        ok, reason = validate_notification_url(
            notification_url, trusted=notification_url_trusted
        )
        self._notification_url = (notification_url or "").strip() if ok else ""
        self.notification_url_status = reason
        self.notification_url_configured = ok
        self.notification_url_rejected_by_mp = False
        if not ok and (notification_url or "").strip():
            logger.warning(
                "notification_url do MP não será enviada (motivo=%s); "
                "confirmação fica no polling/botão Já paguei.", reason,
            )
        # Até quando o monitor automático deve evitar novas consultas (429).
        self.rate_limited_until = 0.0
        self._rate_limit_backoff = RATE_LIMIT_MIN_BACKOFF
        # Cobranças criadas neste processo, por (referência, valor):
        # PIX repetido do mesmo pedido reaproveita a pendente.
        self._charges: dict[tuple[str, str], MpPixCharge] = {}

    @classmethod
    def from_config(cls, config: Any, **kwargs: Any) -> "MercadoPagoGateway":
        """Constrói só de config/env — nunca do banco/painel."""
        public_url = str(getattr(config, "webhook_public_url", "") or "").strip()
        notification_url = ""
        if public_url:
            getter = getattr(config, "payment_notification_url", "")
            notification_url = str(getter or "")
        return cls(
            str(getattr(config, "mp_access_token", "") or ""),
            notification_url=notification_url,
            webhook_secret=str(getattr(config, "mp_webhook_secret", "") or ""),
            token_source="config",
            **kwargs,
        )

    @property
    def configured(self) -> bool:
        return bool(self._token)

    @property
    def boot_warnings(self) -> list[str]:
        """Avisos para o coordenador alertar o dono no boot (sem segredos)."""
        warnings = []
        if not self.configured:
            warnings.append("Mercado Pago sem Access Token em config/env.")
        if self.token_from_database:
            warnings.append(
                "Token do Mercado Pago está vindo do banco/painel (texto puro). "
                "Mover para MERCADOPAGO_ACCESS_TOKEN no ambiente e rotacionar."
            )
        if not self.webhook_secret_configured:
            warnings.append(
                "MERCADOPAGO_WEBHOOK_SECRET ausente: webhook aceito sem "
                "assinatura (status é reconsultado no MP). Configurar o "
                "segredo no painel do MP e no ambiente."
            )
        if not self.notification_url_configured:
            warnings.append(
                "notification_url do Mercado Pago não enviada "
                f"(motivo={self.notification_url_status}). Conferir "
                "WEBHOOK_PUBLIC_URL e o webhook no painel do MP; "
                "polling/Já paguei seguem confirmando."
            )
        return warnings

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        return headers

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict | None = None,
        headers: dict | None = None,
        params: dict | None = None,
    ) -> tuple[int, dict, dict]:
        if self._transport is not None:
            return await self._transport(
                method, url, json_body=json_body, headers=headers, params=params
            )
        if aiohttp is None:
            raise MpTransportError("aiohttp indisponível")
        timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.request(
                    method, url, json=json_body, headers=headers, params=params
                ) as resp:
                    raw = await resp.text()
                    try:
                        import json

                        data = json.loads(raw) if raw else {}
                    except Exception:  # noqa: BLE001
                        data = {}
                    if not isinstance(data, dict):
                        data = {"data": data}
                    return resp.status, data, dict(resp.headers)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise MpTransportError("timeout ao falar com o Mercado Pago") from exc
        except Exception as exc:  # noqa: BLE001 - rede: resultado incerto
            raise MpTransportError(
                f"erro de rede ao falar com o Mercado Pago ({type(exc).__name__})"
            ) from exc

    # ------------------------------------------------------------ criação

    def _charge_from_order_data(
        self, data: dict, amount: Decimal, external_reference: str,
        idempotency_key: str, *, reused: bool = False,
    ) -> MpPixCharge | None:
        payments = ((data.get("transactions") or {}).get("payments") or [])
        payment = payments[0] if payments and isinstance(payments[0], dict) else {}
        method = payment.get("payment_method") or {}
        qr_code = method.get("qr_code") or data.get("qr_code") or ""
        qr_code_base64 = (
            method.get("qr_code_base64") or method.get("qr_code_based64") or ""
        )
        ticket_url = method.get("ticket_url") or ""
        if not data.get("id") or (not qr_code and not ticket_url):
            return None
        details = details_from_mp_data(str(data["id"]), data, is_order=True)
        created = _parse_expiry(data.get("created_date"))
        expires_at = details.expires_at or (
            (created or int(time.time())) + PIX_EXPIRATION_SECONDS
        )
        return MpPixCharge(
            payment_id=str(data["id"]),
            status=details.status,
            qr_code=qr_code,
            qr_code_base64=qr_code_base64,
            ticket_url=ticket_url,
            amount=Decimal(amount).quantize(Decimal("0.01")),
            expires_at=int(expires_at),
            external_reference=external_reference,
            idempotency_key=idempotency_key,
            reused=reused,
        )

    async def find_charge_by_external_reference(
        self, external_reference: str, amount: Decimal
    ) -> tuple[MpPixCharge | None, int]:
        """Reconcilia por external_reference. Retorna (cobrança viva, total).

        Cobrança viva = pendente/aprovada com QR. ``total`` conta as já
        existentes (para a próxima tentativa lógica após expiração).
        Falha de busca não bloqueia a criação (chave determinística protege).
        """
        now = datetime.now(timezone.utc)
        params = {
            "begin_date": (now - timedelta(days=29)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_date": (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "external_reference": str(external_reference),
            "type": "online",
            "page": "1",
            "page_size": "20",
        }
        try:
            status, data, headers = await self._request(
                "GET", f"{API_URL}/v1/orders",
                headers=self._headers(), params=params,
            )
        except MpTransportError:
            logger.warning("Busca de reconciliação MP falhou (rede); seguindo")
            return None, 0
        if status == 429:
            self._register_rate_limit(headers.get("Retry-After"))
            return None, 0
        if status != 200:
            logger.warning("Busca de reconciliação MP retornou %s", status)
            return None, 0
        rows = data.get("data") or data.get("results") or []
        if not isinstance(rows, list):
            return None, 0
        amount_text = f"{Decimal(amount).quantize(Decimal('0.01')):.2f}"
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("external_reference") or "") != str(external_reference):
                continue
            details = details_from_mp_data(str(row.get("id") or ""), row, is_order=True)
            if details.amount is not None and f"{details.amount:.2f}" != amount_text:
                continue
            if details.status in (PaymentStatus.PENDING, PaymentStatus.APPROVED):
                charge = self._charge_from_order_data(
                    row, amount, str(external_reference), "", reused=True
                )
                if charge is not None:
                    if charge.expires_at > int(time.time()) + 30 or (
                        details.status == PaymentStatus.APPROVED
                    ):
                        return charge, len(rows)
        return None, len(rows)

    async def create_pix(
        self,
        amount: Decimal,
        description: str,
        external_reference: str,
        payer_email: str,
        payer_name: str,
        *,
        attempt: int | None = None,
    ) -> MpPixCharge:
        """Cria (ou reaproveita) a cobrança PIX do pedido. Idempotente."""
        if not self.configured:
            raise RuntimeError("Mercado Pago não configurado. Informe o Access Token.")
        reference = external_reference_for_order(external_reference)
        if not _EXTERNAL_REFERENCE_RE.match(reference):
            raise ValueError("external_reference inválida para o Mercado Pago")
        amount = Decimal(amount).quantize(Decimal("0.01"))
        amount_text = f"{amount:.2f}"
        cache_key = (reference, amount_text)

        cached = self._charges.get(cache_key)
        if cached is not None and cached.expires_at > int(time.time()) + 30:
            cached.reused = True
            return cached

        # Reconcilia antes de criar: cobre crash/timeout de tentativa
        # anterior e PIX repetido do mesmo pedido após restart.
        existing, total_existing = await self.find_charge_by_external_reference(
            reference, amount
        )
        if existing is not None:
            self._charges[cache_key] = existing
            return existing

        logical_attempt = int(attempt) if attempt else total_existing + 1
        charge = await self._create_pix_once(
            amount, reference, payer_email, logical_attempt, description
        )
        # Se a chave determinística devolveu uma cobrança já vencida
        # (busca de reconciliação indisponível), gera a próxima
        # tentativa lógica em vez de mostrar QR expirado ao cliente.
        retries = 0
        while charge.status in (
            PaymentStatus.EXPIRED, PaymentStatus.CANCELLED, PaymentStatus.REJECTED,
        ) and retries < 2:
            retries += 1
            logical_attempt += 1
            charge = await self._create_pix_once(
                amount, reference, payer_email, logical_attempt
            )
        self._charges[cache_key] = charge
        return charge


    async def _create_pix_classic(
        self, amount: Decimal, reference: str, payer_email: str,
        attempt: int, description: str = "",
    ) -> MpPixCharge:
        """Fallback Payments API (/v1/payments) quando a Orders recusa.

        Mesma idempotência determinística (variante "classic"): retry do
        mesmo pedido nunca cria segunda cobrança. Status/polling já sabem
        ler payment_id numérico (get_payment_details).
        """
        expires = datetime.now(_TZ_BR) + timedelta(minutes=PIX_EXPIRATION_MINUTES)
        payload: dict[str, Any] = {
            "transaction_amount": float(Decimal(amount).quantize(Decimal("0.01"))),
            "description": (description or f"Pedido #{reference}")[:255],
            "payment_method_id": "pix",
            "external_reference": str(reference),
            "date_of_expiration": expires.strftime("%Y-%m-%dT%H:%M:%S.000-03:00"),
            "payer": {"email": payer_email or "cliente@bottg.com"},
        }
        if self._notification_url and not self.notification_url_rejected_by_mp:
            payload["notification_url"] = self._notification_url
        key = deterministic_idempotency_key(
            reference, amount, attempt=attempt, variant="classic"
        )
        status, data, headers = await self._request(
            "POST", f"{API_URL}/v1/payments", json_body=payload,
            headers=self._headers(idempotency_key=key),
        )
        if status in (200, 201) and data.get("id"):
            tx = ((data.get("point_of_interaction") or {}).get("transaction_data") or {})
            qr_code = tx.get("qr_code") or ""
            if qr_code:
                details = details_from_mp_data(str(data["id"]), data, is_order=False)
                return MpPixCharge(
                    payment_id=str(data["id"]),
                    status=details.status,
                    qr_code=qr_code,
                    qr_code_base64=tx.get("qr_code_base64") or "",
                    ticket_url=tx.get("ticket_url") or "",
                    amount=Decimal(amount).quantize(Decimal("0.01")),
                    expires_at=int(details.expires_at or expires.timestamp()),
                    external_reference=reference,
                    idempotency_key=key,
                )
        if status == 429:
            self._register_rate_limit(headers.get("Retry-After"))
        raise RuntimeError(
            f"Mercado Pago retornou {status}: {mp_error_message(data)}"
        )

    async def _create_pix_once(
        self, amount: Decimal, reference: str, payer_email: str, attempt: int,
        description: str = "",
    ) -> MpPixCharge:
        notification_url = (
            "" if self.notification_url_rejected_by_mp else self._notification_url
        )
        variant = ""
        for round_no in range(3):
            payload = build_pix_payload(
                amount, reference, payer_email, notification_url=notification_url
            )
            key = deterministic_idempotency_key(
                reference, amount, attempt=attempt, variant=variant
            )
            try:
                status, data, headers = await self._request(
                    "POST", f"{API_URL}/v1/orders", json_body=payload,
                    headers=self._headers(idempotency_key=key),
                )
            except MpTransportError:
                # Incerto: pode ter criado. Reconcilia; se não achou,
                # repete com a MESMA chave (o MP devolve a mesma cobrança).
                found, _ = await self.find_charge_by_external_reference(
                    reference, amount
                )
                if found is not None:
                    return found
                if round_no == 0:
                    continue
                raise RuntimeError(
                    "Mercado Pago não respondeu ao criar o PIX; "
                    "resultado incerto, conferir antes de gerar outro."
                ) from None

            if status in (200, 201):
                charge = self._charge_from_order_data(data, amount, reference, key)
                if charge is None:
                    logger.error(
                        "Orders API criou cobrança sem dados PIX (pedido=%s)",
                        reference,
                    )
                    raise RuntimeError(
                        "Mercado Pago criou a cobrança, mas não retornou o PIX."
                    )
                return charge

            message = mp_error_message(data)
            if (
                status == 400
                and notification_url
                and "notification" in (message + str(data.get("cause") or "")).lower()
            ):
                # Orders API sem notification_url: repete sem o campo.
                logger.warning(
                    "MP recusou notification_url; repetindo criação sem o campo"
                )
                self.notification_url_rejected_by_mp = True
                self.notification_url_configured = False
                self.notification_url_status = "recusada_pelo_mp"
                notification_url = ""
                variant = "nonotif"
                continue
            if status == 429:
                self._register_rate_limit(headers.get("Retry-After"))
                raise RuntimeError(
                    "Mercado Pago limitou as requisições (429); "
                    "tente novamente em instantes."
                )
            logger.error(
                "Falha ao criar PIX MP (%s) pedido=%s: %s", status, reference, message
            )
            if status == 400:
                # Orders recusou a cobrança (ex.: pedido #252 em 17/12,
                # 400 sem detalhe legível): tenta a Payments API clássica
                # com a mesma referência/idempotência antes de desistir.
                logger.warning(
                    "Orders API recusou (400) pedido=%s; tentando Pix "
                    "clássico /v1/payments", reference,
                )
                return await self._create_pix_classic(
                    amount, reference, payer_email, attempt, description
                )
            raise RuntimeError(f"Mercado Pago retornou {status}: {message}")
        raise RuntimeError("Mercado Pago não criou o PIX após as tentativas seguras.")

    # ------------------------------------------------------------- status

    async def get_payment_details(self, payment_id: str) -> PaymentDetails:
        identifier = str(payment_id or "").strip()
        unknown = PaymentDetails(payment_id=identifier, status=PaymentStatus.UNKNOWN)
        if not self.configured or not identifier:
            return unknown
        is_order = identifier.upper().startswith("ORD")
        endpoint = (
            f"{API_URL}/v1/orders/{identifier}"
            if is_order
            else f"{API_URL}/v1/payments/{identifier}"
        )
        try:
            status, data, headers = await self._request(
                "GET", endpoint, headers=self._headers()
            )
        except MpTransportError:
            logger.warning("Consulta MP falhou (rede) para %s", identifier)
            return unknown
        if status == 429:
            self._register_rate_limit(headers.get("Retry-After"))
            logger.warning(
                "Consulta MP retornou 429 para %s; pausando consultas "
                "automáticas por %ss",
                identifier, int(self.rate_limited_until - time.time()),
            )
            return unknown
        if status != 200:
            logger.warning("Consulta MP retornou %s para %s", status, identifier)
            return unknown
        self._rate_limit_backoff = RATE_LIMIT_MIN_BACKOFF
        return details_from_mp_data(identifier, data, is_order=is_order)

    async def get_status(self, payment_id: str) -> PaymentStatus:
        return (await self.get_payment_details(payment_id)).status

    @property
    def rate_limited(self) -> bool:
        return time.time() < self.rate_limited_until

    def _register_rate_limit(self, retry_after: str | None) -> None:
        """Marca uma pausa após 429, respeitando Retry-After ou dobrando a espera."""
        try:
            wait = int(float(retry_after)) if retry_after else 0
        except (TypeError, ValueError):
            wait = 0
        wait = max(wait, self._rate_limit_backoff)
        wait = min(wait, RATE_LIMIT_MAX_BACKOFF)
        self.rate_limited_until = time.time() + wait
        self._rate_limit_backoff = min(wait * 2, RATE_LIMIT_MAX_BACKOFF)

    # ------------------------------------------------------------- refund

    async def refund_order(
        self, payment_id: str, amount: Decimal | None = None
    ) -> dict:
        """Estorna no MP. PRONTO, mas nunca chamado automaticamente.

        Estorno pós-entrega é decisão do dono (produto já entregue não
        volta). Quem chamar deve registrar e avisar o cliente.
        """
        if not self.configured:
            raise RuntimeError("Mercado Pago não configurado.")
        identifier = str(payment_id or "").strip()
        is_order = identifier.upper().startswith("ORD")
        endpoint = (
            f"{API_URL}/v1/orders/{identifier}/refund"
            if is_order
            else f"{API_URL}/v1/payments/{identifier}/refunds"
        )
        body: dict[str, Any] = {}
        if amount is not None:
            body["amount"] = f"{Decimal(amount).quantize(Decimal('0.01')):.2f}"
        seed = f"bottg:mp:refund:{identifier}:{body.get('amount', 'full')}"
        key = str(uuid.uuid5(_IDEMPOTENCY_NAMESPACE, seed))
        status, data, _headers = await self._request(
            "POST", endpoint, json_body=body or None,
            headers=self._headers(idempotency_key=key),
        )
        if status not in (200, 201):
            message = str(data.get("message") or data.get("error") or "")[:200]
            raise RuntimeError(f"Estorno MP retornou {status}: {message}")
        return {"status": status, "id": str(data.get("id") or "")}

    # ------------------------------------------------------------ webhook

    async def parse_webhook(self, query: dict, body: dict) -> str | None:
        """Extrai ID de payment legado ou order da notificação do Mercado Pago."""
        body = body if isinstance(body, dict) else {}
        topic = (
            query.get("type")
            or query.get("topic")
            or body.get("type")
            or body.get("topic")
            or str(body.get("action") or "").split(".")[0]
        )
        topic_text = str(topic or "").lower()
        if topic_text and (
            "payment" not in topic_text
            and "order" not in topic_text
            and "orders_v2" not in topic_text
        ):
            return None
        data = body.get("data") or {}
        identifier = (
            query.get("data.id")
            or query.get("id")
            or (data.get("id") if isinstance(data, dict) else None)
            or body.get("id")
        )
        return str(identifier) if identifier else None
