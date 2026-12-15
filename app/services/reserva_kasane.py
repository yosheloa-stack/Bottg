"""Cliente da Reserva 220 via kasane (contrato POST /api/bottg/reserva220).

A Reserva é a API Reserva do plano dos bots (Auto Like System, a mesma do
#like2 VIP do Botnovo) — NÃO é o Hublike. Nenhuma chave da Reserva atravessa
para o Bottg: quem chama a Reserva é a kasane, com a chave já configurada
lá. Daqui só sai o POST autenticado com a mesma service key da loja de
produtos (``x-service-key: BOTTG_SERVICE_KEY``, ver kasane_products.py).

Classificação (fail-closed, igual ao resto do Bottg):
- timeout / rede / 5xx / resposta ilegível = INCERTO (pode ter enviado;
  nunca é falha provada, nunca libera a segunda etapa, nunca desconta dia);
- 401 / 404 = NÃO CONFIGURADO (endpoint ou service key ausentes na kasane);
- 4xx com ``ok=false`` e ``incerto=false``, ou 200 com ``ok=false`` e
  ``incerto=false`` = FALHA PROVADA (a kasane afirmou que não entregou);
- 200 com ``ok=true`` traz os contadores medidos (antes/depois/entrou).
  ``ok=true`` sem contador confiável NÃO libera o gate: quem decide é o
  orquestrador (autolike2220.py), aqui só transportamos os números.

A service key nunca vai para log.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import aiohttp

logger = logging.getLogger(__name__)

# A Reserva pode demorar (envio real de 220 likes): teto generoso para o
# nosso relógio não transformar entrega lenta em "incerto" à toa.
TIMEOUT_S_PADRAO = 300.0
CAMINHO = "/api/bottg/reserva220"

# Transporte injetável pra teste: (url, headers, body, timeout_s)
# -> (http_status, payload_dict_ou_None). Levantar exceção = rede/timeout.
Transport = Callable[
    [str, dict[str, str], dict[str, Any], float],
    Awaitable[tuple[int, "dict[str, Any] | None"]],
]


@dataclass
class ReservaResult:
    """Resultado normalizado de uma chamada à Reserva 220."""

    ok: bool
    status: int = 0  # HTTP; 0 = rede/timeout/sem chamada
    antes: int | None = None
    depois: int | None = None
    entrou: int | None = None
    nick: str | None = None
    erro: str | None = None
    incerto: bool = False
    nao_configurado: bool = False

    @property
    def falha_provada(self) -> bool:
        """True só quando dá para afirmar que a Reserva não entregou."""
        return not self.ok and not self.incerto and not self.nao_configurado


def _num(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numero = int(value)
    except (TypeError, ValueError):
        return None
    return numero if numero >= 0 else None


def _texto(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class ReservaKasaneApi:
    """POST {kasane_url}/api/bottg/reserva220 com x-service-key."""

    def __init__(
        self,
        base_url: str,
        service_key: str,
        *,
        timeout_s: float = TIMEOUT_S_PADRAO,
        transport: Transport | None = None,
    ) -> None:
        self._base = (base_url or "").rstrip("/")
        self._key = (service_key or "").strip()
        self._timeout_s = max(10.0, float(timeout_s or TIMEOUT_S_PADRAO))
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    @property
    def base_url(self) -> str:
        return self._base

    async def enviar220(
        self, game_id: str, chave_idempotencia: str
    ) -> ReservaResult:
        """Pede os 220 da Reserva para ``game_id`` (uma chamada, sem retry).

        Retry aqui seria re-disparo: quem chama registra a tentativa do dia
        antes (UNIQUE assinatura+data) e usa sempre a mesma
        ``chave_idempotencia`` para a kasane deduplicar.
        """
        alvo = re.sub(r"\D", "", str(game_id or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return ReservaResult(ok=False, status=400, erro="ID inválido")
        if not self.configured:
            return ReservaResult(
                ok=False,
                status=0,
                nao_configurado=True,
                erro="Reserva não configurada (KASANE_URL/BOTTG_SERVICE_KEY).",
            )
        headers = {
            "x-service-key": self._key,
            "Content-Type": "application/json",
        }
        body = {"id": alvo, "chave_idempotencia": str(chave_idempotencia)}
        try:
            if self._transport is not None:
                status, payload = await self._transport(
                    self._base + CAMINHO, headers, body, self._timeout_s
                )
            else:
                status, payload = await self._post_http(headers, body)
        except Exception as exc:  # noqa: BLE001 - rede/timeout = incerto
            logger.warning(
                "Reserva 220 sem resposta | id=%s erro=%s",
                alvo,
                type(exc).__name__,
            )
            return ReservaResult(
                ok=False,
                status=0,
                incerto=True,
                erro="A Reserva não respondeu (timeout ou rede).",
            )
        return self._classifica(alvo, int(status or 0), payload)

    async def _post_http(
        self, headers: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | None]:
        timeout = aiohttp.ClientTimeout(total=self._timeout_s, connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                self._base + CAMINHO, json=body, headers=headers
            ) as resp:
                try:
                    payload = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001 - corpo ilegível
                    payload = None
                if not isinstance(payload, dict):
                    payload = None
                return resp.status, payload

    def _classifica(
        self, alvo: str, status: int, payload: dict[str, Any] | None
    ) -> ReservaResult:
        if status in (401, 404):
            logger.warning(
                "Reserva 220 não configurada na kasane | id=%s http=%s",
                alvo,
                status,
            )
            return ReservaResult(
                ok=False,
                status=status,
                nao_configurado=True,
                erro=(
                    "Endpoint da Reserva indisponível na kasane "
                    f"(HTTP {status})."
                ),
            )
        if status == 0 or status >= 500 or payload is None:
            # 5xx/timeout/corpo ilegível: pode ter enviado. Incerto.
            logger.warning(
                "Reserva 220 incerta | id=%s http=%s corpo=%s",
                alvo,
                status,
                "ok" if payload is not None else "ilegível",
            )
            return ReservaResult(
                ok=False,
                status=status,
                incerto=True,
                erro="A Reserva não confirmou o envio.",
            )

        antes = _num(payload.get("antes"))
        depois = _num(payload.get("depois"))
        entrou = _num(payload.get("entrou"))
        nick = _texto(payload.get("nick"))
        erro = _texto(payload.get("erro"))

        if payload.get("incerto") is True:
            return ReservaResult(
                ok=False, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick, incerto=True,
                erro=erro or "A Reserva não confirmou o envio.",
            )
        if payload.get("ok") is True and 200 <= status < 300:
            logger.info(
                "Reserva 220 ok | id=%s antes=%s depois=%s entrou=%s",
                alvo, antes, depois, entrou,
            )
            return ReservaResult(
                ok=True, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick, erro=None,
            )
        if payload.get("ok") is False and payload.get("incerto") is False:
            # A kasane afirmou que não entregou: falha provada.
            logger.warning(
                "Reserva 220 falhou (provado) | id=%s http=%s erro=%s",
                alvo, status, erro,
            )
            return ReservaResult(
                ok=False, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick,
                erro=erro or "A Reserva recusou o envio.",
            )
        # Qualquer outro formato (ok ausente, 3xx, 4xx sem contrato):
        # não dá para provar que não enviou. Fail-closed: incerto.
        logger.warning(
            "Reserva 220 resposta fora do contrato | id=%s http=%s",
            alvo, status,
        )
        return ReservaResult(
            ok=False, status=status, antes=antes, depois=depois,
            entrou=entrou, nick=nick, incerto=True,
            erro=erro or "Resposta inesperada da Reserva.",
        )
