"""Cliente exclusivo da Likes Painel API.

Contrato da API:
- GET /api/like?uid=<ID>&quantity=<1-220>
- GET /api/quota
- Header obrigatório: X-API-Key
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

from app.services.http_utils import read_json_tolerant

logger = logging.getLogger(__name__)

# A rota /api/like pode levar bem mais de 35s para confirmar o contador.
# Mantemos uma janela maior para não transformar processamento lento em falso erro.
TIMEOUT = aiohttp.ClientTimeout(
    total=110,
    connect=15,
    sock_connect=15,
    sock_read=100,
)


@dataclass
class LikesApiResult:
    ok: bool
    status: int
    data: dict[str, Any]
    error: str | None = None


# Quantidade prometida e enviada pelo /like e pelo Auto Like 220.
LIKE_QUANTITY = 220


def measured_delta(before: Any, after: Any) -> int | None:
    """Likes realmente entregues: só o delta medido do contador.

    Retorna None quando não há antes/depois confiáveis. Nunca usa o
    valor reportado/confirmado pela API como substituto da medição.
    """
    before_int = _counter_int(before)
    after_int = _counter_int(after)
    if before_int is None or after_int is None or after_int < before_int:
        return None
    return after_int - before_int


def _counter_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip().replace(".", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


class LikesApi:
    def __init__(self, base_url: str, api_key: str, quantity: int = LIKE_QUANTITY) -> None:
        base = base_url.rstrip("/")
        if base == "http://likespainel.squareweb.app":
            base = "https://likespainel.squareweb.app"
        self._base = base
        self._key = api_key.strip()
        self._quantity = max(1, min(int(quantity), LIKE_QUANTITY))

    async def _get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> LikesApiResult:
        url = f"{self._base}{path}"
        headers = {
            "X-API-Key": self._key,
            "Accept": "application/json",
        }

        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
                async with session.get(url, params=params or {}, headers=headers) as resp:
                    payload, raw, truncated = await read_json_tolerant(resp)
                    if not isinstance(payload, dict):
                        logger.warning(
                            "Likes API resposta inválida | status=%s | truncado=%s | body=%r",
                            resp.status,
                            truncated,
                            raw[:300],
                        )
                        return LikesApiResult(
                            ok=False,
                            status=0 if truncated else resp.status,
                            data={
                                "raw": raw[:500],
                                "truncated": truncated,
                                "delivery_unknown": truncated and path == "/api/like",
                            },
                            error="Resposta inválida da API de likes.",
                        )

                    api_data = payload.get("data")
                    if not isinstance(api_data, dict):
                        api_data = {}

                    error = payload.get("error")
                    return LikesApiResult(
                        ok=resp.status == 200 and payload.get("success") is True,
                        status=resp.status,
                        data=api_data,
                        error=str(error) if error else None,
                    )

        except (asyncio.TimeoutError, TimeoutError) as exc:
            logger.warning("Timeout na Likes Painel API %s: %s", path, exc)
            return LikesApiResult(
                ok=False,
                status=0,
                data={
                    "timeout": True,
                    "delivery_unknown": path == "/api/like",
                },
                error=(
                    "A API demorou para confirmar o resultado."
                    if path == "/api/like"
                    else "A API demorou para responder."
                ),
            )
        except aiohttp.ClientError as exc:
            logger.warning("Erro de rede na Likes Painel API %s: %s", path, exc)
            return LikesApiResult(
                ok=False,
                status=0,
                data={},
                error="Falha de comunicação com a API de likes.",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Erro inesperado na Likes Painel API %s", path)
            return LikesApiResult(ok=False, status=0, data={}, error=str(exc))

    async def quota(self) -> LikesApiResult:
        """Consulta quota da Key. Não consome likes."""
        return await self._get("/api/quota")

    async def send_like(
        self, uid: str, quantity: int | None = None
    ) -> LikesApiResult:
        """Envia 220 e normaliza a quantidade REAL pelo contador medido."""
        requested = self._quantity if quantity is None else int(quantity)
        requested = max(1, min(requested, LIKE_QUANTITY))

        quota = await self.quota()
        if not quota.ok:
            # Mantém exatamente o status/erro retornado pela API.
            return quota

        remaining = quota.data.get("remaining")
        per_request_limit = quota.data.get("per_request_limit")

        try:
            remaining_int = int(remaining)
        except (TypeError, ValueError):
            remaining_int = requested

        try:
            per_request_int = int(per_request_limit)
        except (TypeError, ValueError):
            per_request_int = LIKE_QUANTITY

        if remaining_int <= 0:
            return LikesApiResult(
                ok=False,
                status=429,
                data=quota.data,
                error="Limite diário atingido.",
            )

        # Não reduzimos silenciosamente o pedido para um
        # per_request_limit antigo retornado pelo /api/quota: o /like
        # promete 220, então pede 220 e a /api/like devolve o erro real
        # se a key não aceitar.
        amount = min(requested, remaining_int, LIKE_QUANTITY)
        if amount <= 0:
            return LikesApiResult(
                ok=False,
                status=429,
                data=quota.data,
                error="Quota diária insuficiente para a quantidade solicitada.",
            )

        logger.info(
            "Envio Likes API | uid=%s | solicitado=%s | enviado_para_api=%s | "
            "quota_restante=%s | limite_req=%s",
            uid,
            requested,
            amount,
            remaining_int,
            per_request_int,
        )

        result = await self._get(
            "/api/like",
            {"uid": uid, "quantity": amount},
        )
        if isinstance(result.data, dict):
            result.data.setdefault("region", "BR")
            result.data.setdefault("requested", amount)

            before = _counter_int(result.data.get("likes_before"))
            after = _counter_int(result.data.get("likes_after"))
            reported = _counter_int(result.data.get("likes_sent"))

            # Fonte da verdade: só o delta medido do contador antes/depois.
            # Reportado/confirmado nunca infla o recibo; sem contador,
            # o enviado é 0 e "measured" sinaliza a falta de medição.
            delta = measured_delta(before, after)
            real_sent = delta if delta is not None else 0

            result.data["likes_sent"] = real_sent
            result.data["likes_confirmed"] = real_sent
            result.data["measured"] = delta is not None

            logger.info(
                "Likes API confirmado | uid=%s antes=%s depois=%s real=%s reportado=%s",
                uid,
                before,
                after,
                real_sent,
                reported,
            )
        return result
