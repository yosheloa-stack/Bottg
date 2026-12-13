"""Cliente da Hublike API (hublike.squareweb.app).

Endpoints:
  GET /like?uid=ID   — envia ~220 likes (pode demorar até 3 min)
  GET /status        — saúde e pools de contas
  GET /health        — health check simples
"""
from __future__ import annotations

import logging
from typing import Any

import aiohttp

from app.services.likes import LikesApiResult

logger = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=130)


class HublikeApi:
    def __init__(self, base_url: str, *, enabled: bool = False, api_key: str = "") -> None:
        self._base = base_url.rstrip("/") if base_url else ""
        self._enabled = enabled
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        return self._base

    @base_url.setter
    def base_url(self, value: str) -> None:
        self._base = value.rstrip("/") if value else ""

    @property
    def configured(self) -> bool:
        return bool(self._base)

    @property
    def api_key(self) -> str:
        return self._api_key

    @api_key.setter
    def api_key(self, value: str) -> None:
        self._api_key = value

    @property
    def enabled(self) -> bool:
        return self._enabled and self.configured

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value

    async def send_like(self, uid: str) -> LikesApiResult:
        if not self.configured:
            return LikesApiResult(ok=False, status=0, data={}, error="Hublike não configurada.")

        url = f"{self._base}/like"
        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
                headers = {}
                if self._api_key:
                    headers["X-API-Key"] = self._api_key
                async with session.get(url, params={"uid": uid}, headers=headers) as resp:
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        raw = await resp.text()
                        return LikesApiResult(
                            ok=False, status=resp.status,
                            data={"raw": raw},
                            error="Resposta inválida da Hublike.",
                        )

                    if not isinstance(payload, dict):
                        payload = {}

                    status_field = str(payload.get("status") or "")
                    ok = status_field == "success"

                    normalized: dict[str, Any] = {
                        "uid": str(payload.get("uid") or uid),
                        "nickname": payload.get("nickname") or payload.get("nick"),
                        "likes_before": payload.get("likes_before"),
                        "likes_after": payload.get("likes_after"),
                        "likes_sent": payload.get("likes_sent", 0),
                        "provider": "hublike",
                    }

                    if ok:
                        return LikesApiResult(ok=True, status=200, data=normalized)

                    error = (
                        payload.get("message")
                        or payload.get("error")
                        or "Hublike não entregou likes agora."
                    )
                    return LikesApiResult(
                        ok=False,
                        status=resp.status,
                        data=normalized,
                        error=str(error),
                    )

        except aiohttp.ClientError as exc:
            logger.warning("Erro de rede Hublike uid=%s: %s", uid, exc)
            return LikesApiResult(ok=False, status=0, data={}, error=str(exc))
        except TimeoutError:
            logger.warning("Timeout Hublike uid=%s (pode estar rodando em segundo plano)", uid)
            return LikesApiResult(
                ok=False, status=0, data={},
                error="A Hublike demorou além do esperado. O envio pode estar rodando — confira o perfil.",
            )
        except Exception as exc:
            logger.exception("Erro inesperado Hublike uid=%s", uid)
            return LikesApiResult(ok=False, status=0, data={}, error=str(exc))

    async def status(self) -> dict[str, Any]:
        if not self.configured:
            return {"error": "não configurada"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(f"{self._base}/status") as resp:
                    return await resp.json(content_type=None)
        except Exception as exc:
            logger.warning("Hublike /status falhou: %s", exc)
            return {"error": str(exc)}
