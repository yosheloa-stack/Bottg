"""Cliente da LikeSystem API para envio de 2000 likes.

Base: https://likesystem.squareweb.app
Autenticação: X-Api-Key
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(
    total=120,
    connect=15,
    sock_connect=15,
    sock_read=105,
)


@dataclass
class LikeSystemResult:
    ok: bool
    status: int
    data: dict[str, Any]
    error: str | None = None


class LikeSystemApi:
    def __init__(self, base_url: str, api_key: str) -> None:
        self._base = base_url.rstrip("/")
        self._key = api_key.strip()

    @property
    def configured(self) -> bool:
        return bool(self._key)

    def _headers(self) -> dict[str, str]:
        return {
            "X-Api-Key": self._key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> LikeSystemResult:
        if not self.configured:
            return LikeSystemResult(
                ok=False,
                status=0,
                data={},
                error="LikeSystem API não configurada.",
            )

        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
                async with session.request(
                    method,
                    f"{self._base}{path}",
                    headers=self._headers(),
                    json=payload if method != "GET" else None,
                ) as resp:
                    raw = await resp.text()

                    logger.info(
                        "LikeSystem resposta | path=%s status=%s bytes=%s",
                        path,
                        resp.status,
                        len(raw),
                    )

                    try:
                        parsed = json.loads(raw) if raw else {}
                    except json.JSONDecodeError:
                        parsed = {"raw": raw}

                    if isinstance(parsed, dict):
                        data = parsed
                    else:
                        data = {"result": parsed}

                    # HTTP 200 não basta: success=false ou campo de erro
                    # significam que nada foi entregue.
                    error = (
                        data.get("error")
                        or data.get("message")
                        or data.get("detail")
                    )
                    success = data.get("success")
                    ok = (
                        200 <= resp.status < 300
                        and success is not False
                        and str(success).lower() != "false"
                        and not data.get("error")
                    )
                    if ok:
                        error = None

                    if not ok:
                        logger.warning(
                            "LikeSystem falhou path=%s status=%s body=%s",
                            path,
                            resp.status,
                            raw[:1500],
                        )

                    return LikeSystemResult(
                        ok=ok,
                        status=resp.status,
                        data=data,
                        error=str(error) if error else None,
                    )

        except asyncio.TimeoutError:
            logger.warning("Timeout LikeSystem %s após 120s", path)
            return LikeSystemResult(
                ok=False,
                status=0,
                data={},
                error="A LikeSystem não respondeu em até 120 segundos.",
            )
        except aiohttp.ClientError as exc:
            logger.warning("Erro de rede LikeSystem %s: %s", path, exc)
            return LikeSystemResult(ok=False, status=0, data={}, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Erro inesperado LikeSystem %s", path)
            return LikeSystemResult(ok=False, status=0, data={}, error=str(exc))

    async def send_likes(self, uid: str, *, amount: int = 2000) -> LikeSystemResult:
        return await self._request(
            "POST",
            "/api/likes/send",
            {"target_id": uid, "amount": amount},
        )

    async def balance(self) -> LikeSystemResult:
        return await self._request("GET", "/api/balance")

    async def player_info(self, uid: str) -> LikeSystemResult:
        return await self._request("GET", f"/api/player/{uid}")
