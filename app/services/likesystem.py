"""Scarpe 2K: cliente do painel Like System (porte da kasane-api).

Extraído de ``lib/likesystem.js`` da kasane-api-likes-Yosh e portado fiel
para Python. Não é API com chave: é painel web com login/senha
(``LS_USUARIO``/``LS_SENHA``) e cookie de sessão. Por isso cada chamada
imita o navegador (Referer/Origin/X-Requested-With) — sem isso o painel
devolve a página de login em vez do JSON.

Regras herdadas da kasane:
- sessão vencida se disfarça de HTTP 200 com a página de login dentro;
- reentrar no máximo uma vez por chamada (senha errada não vira tempestade);
- teto de 2000 por envio; ``real_likes_sent`` é o número que o painel
  confirma, não o pedido;
- cookie de sessão e senha são credencial: nunca vão para log.
- envios em fila serial: uma sessão só, um envio por vez.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import aiohttp

logger = logging.getLogger(__name__)

BASE_PADRAO = "https://likesystem.squareweb.app"
# 120s porque é painel web, não API: teto curto mata o pedido pelo nosso
# relógio — o erro mais caro que a kasane já teve nesse fluxo.
TIMEOUT_S = max(20.0, float(os.getenv("LS_TIMEOUT_MS", "120000") or 120000) / 1000)
MAX_LIKES = max(1, int(os.getenv("LS_MAX", "2000") or 2000))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)

# Transporte injetável pra teste: (método, caminho, form, ajax, cookies)
# -> (status, texto, location, set_cookies). Status 0 = rede/timeout.
Transport = Callable[
    [str, str, "dict[str, str] | None", bool, "dict[str, str]"],
    Awaitable[tuple[int, str, "str | None", "list[str]"]],
]


@dataclass
class LikeSystemResult:
    ok: bool
    status: int
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    nao_configurado: bool = False
    credencial: bool = False
    incerto: bool = False


def _num(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mensagem(corpo: dict | None, texto: str) -> str | None:
    if isinstance(corpo, dict):
        for chave in ("message", "msg", "error", "erro", "detail"):
            valor = corpo.get(chave)
            if isinstance(valor, str) and valor.strip():
                return valor.strip()
    if texto and not texto.lstrip().startswith("<"):
        return texto[:200].strip() or None
    return None


class LikeSystemScarpe:
    """Cliente Scarpe do painel Like System, com fila serial de envios."""

    def __init__(
        self,
        base_url: str = BASE_PADRAO,
        usuario: str = "",
        senha: str = "",
        transport: Transport | None = None,
    ) -> None:
        self._base = (base_url or BASE_PADRAO).rstrip("/")
        self._usuario = (usuario or "").strip()
        self._senha = senha or ""
        self._transport = transport
        self._cookies: dict[str, str] = {}
        self._fila = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._usuario and self._senha)

    def set_usuario(self, value: str) -> None:
        self._usuario = (value or "").strip()
        self._cookies.clear()

    def set_senha(self, value: str) -> None:
        self._senha = value or ""
        self._cookies.clear()

    # ── transporte ────────────────────────────────────────────────────
    async def _chama(
        self, caminho: str, *, metodo: str = "GET",
        form: dict[str, str] | None = None, ajax: bool = False,
    ) -> tuple[int, str, str | None, dict | None]:
        if self._transport is not None:
            status, texto, location, set_cookies = await self._transport(
                metodo, caminho, form, ajax, dict(self._cookies)
            )
            self._guarda(set_cookies)
        else:
            status, texto, location = await self._chama_http(
                caminho, metodo=metodo, form=form, ajax=ajax
            )
        corpo = None
        try:
            parsed = json.loads(texto) if texto else None
            corpo = parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, TypeError):
            corpo = None
        return status, texto, location, corpo

    async def _chama_http(
        self, caminho: str, *, metodo: str,
        form: dict[str, str] | None, ajax: bool,
    ) -> tuple[int, str, str | None]:
        headers = {
            "User-Agent": UA,
            "Accept-Language": "pt-BR,pt;q=0.9",
            "Accept": (
                "application/json, text/plain, */*" if ajax
                else "text/html,application/xhtml+xml,*/*"
            ),
        }
        if self._cookies:
            headers["Cookie"] = "; ".join(
                f"{k}={v}" for k, v in self._cookies.items()
            )
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            # O painel olha o Referer: sem ele devolve a página de login
            # com HTTP 200, que parece sucesso até tentar ler o JSON.
            headers["Referer"] = self._base + "/user"
            headers["Origin"] = self._base
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        timeout = aiohttp.ClientTimeout(total=TIMEOUT_S, connect=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.request(
                    metodo, self._base + caminho, headers=headers,
                    data=form, allow_redirects=False,
                ) as resp:
                    texto = await resp.text()
                    self._guarda(resp.headers.getall("Set-Cookie", []))
                    return resp.status, texto, resp.headers.get("Location")
        except asyncio.TimeoutError:
            logger.warning("Scarpe 2K: painel passou de %ss em %s",
                           int(TIMEOUT_S), caminho)
            return 0, "", None
        except aiohttp.ClientError as exc:
            logger.warning("Scarpe 2K: rede falhou em %s (%s)",
                           caminho, type(exc).__name__)
            return 0, "", None

    def _guarda(self, set_cookies: list[str]) -> None:
        for linha in set_cookies or []:
            par = str(linha).split(";", 1)[0]
            if "=" in par:
                nome, valor = par.split("=", 1)
                if nome.strip():
                    self._cookies[nome.strip()] = valor.strip()

    @staticmethod
    def _venceu(status: int, texto: str, location: str | None) -> bool:
        return (
            status in (401, 403)
            or (status == 302 and "/login" in (location or ""))
            or bool(re.search(r'name="password"|id="loginForm"', texto or ""))
        )

    # ── login/sessão ──────────────────────────────────────────────────
    async def _entrar(self) -> LikeSystemResult | None:
        """None = entrou. Resultado = falha de entrada já classificada."""
        if not self.configured:
            return LikeSystemResult(
                ok=False, status=0, nao_configurado=True,
                error="Faltam LS_USUARIO e LS_SENHA do Like System.",
            )
        self._cookies.clear()
        await self._chama("/login")  # pega o cookie inicial
        status, _texto, location, _corpo = await self._chama(
            "/login", metodo="POST",
            form={"username": self._usuario, "password": self._senha},
        )
        # 302 pra fora do /login é sucesso; 200 é a tela de login de volta.
        if status == 302 and "/login" not in (location or ""):
            return None
        self._cookies.clear()
        if status == 0 or status >= 500:
            return LikeSystemResult(
                ok=False, status=status, incerto=True,
                error="O painel Like System não respondeu no login.",
            )
        return LikeSystemResult(
            ok=False, status=status, credencial=True,
            error=f"O painel recusou o login (HTTP {status}).",
        )

    async def _com_sessao(self, fn):
        """Roda fn com sessão; se venceu no meio, reentra UMA vez."""
        if not self._cookies:
            falha = await self._entrar()
            if falha is not None:
                return falha, None
        resultado = await fn()
        status, texto, location, _corpo = resultado
        if self._venceu(status, texto, location):
            falha = await self._entrar()
            if falha is not None:
                return falha, None
            resultado = await fn()
        return None, resultado

    # ── perfil (conferir sem gastar) ──────────────────────────────────
    async def player_info(self, uid: str, region: str = "BR") -> LikeSystemResult:
        alvo = re.sub(r"\D", "", str(uid or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return LikeSystemResult(ok=False, status=400, error="ID inválido")
        async with self._fila:
            falha, r = await self._com_sessao(lambda: self._chama(
                "/user/check_player", metodo="POST", ajax=True,
                form={"uid": alvo, "region": (region or "BR").upper()},
            ))
        if falha is not None:
            return falha
        status, texto, _loc, corpo = r
        if status == 0 or status >= 500:
            return LikeSystemResult(
                ok=False, status=status, incerto=True,
                error="O painel Like System não respondeu.",
            )
        basic = (corpo or {}).get("basicInfo") or None
        if not basic:
            return LikeSystemResult(
                ok=False, status=status,
                error=_mensagem(corpo, texto) or "O painel não devolveu o perfil.",
            )
        return LikeSystemResult(ok=True, status=200, data={"basicInfo": basic})

    # ── envio 2K ──────────────────────────────────────────────────────
    async def send_likes(
        self, uid: str, *, amount: int = 2000, region: str = "BR",
    ) -> LikeSystemResult:
        alvo = re.sub(r"\D", "", str(uid or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return LikeSystemResult(ok=False, status=400, error="ID inválido")
        pedido = min(MAX_LIKES, max(1, int(amount or MAX_LIKES)))
        # Fila serial: sessão compartilhada, um envio por vez.
        async with self._fila:
            falha, r = await self._com_sessao(lambda: self._chama(
                "/user/send_likes", metodo="POST", ajax=True,
                form={
                    "target_id": alvo,
                    "amount": str(pedido),
                    # Vai junto mesmo sem campo na tela: campo a mais é
                    # ignorado, campo a menos vira recusa sem causa visível.
                    "region": (region or "BR").upper(),
                },
            ))
        if falha is not None:
            return falha
        status, texto, _loc, corpo = r
        corpo = corpo or {}
        msg = _mensagem(corpo, texto)
        if status == 0 or status >= 500 or status in (408, 429):
            # Pode ter enviado: incerto, nunca estorno cego.
            return LikeSystemResult(
                ok=False, status=status, incerto=True, data=corpo,
                error=msg or "O painel Like System não confirmou o envio.",
            )
        if status != 200 or corpo.get("success") is False:
            return LikeSystemResult(
                ok=False, status=status, data=corpo,
                error=msg or f"O painel respondeu HTTP {status}.",
            )
        enviados = _num(corpo.get("real_likes_sent", corpo.get("likes_discounted")))
        data: dict[str, Any] = {"pedido": pedido}
        if enviados is not None:
            data["likes_sent"] = enviados
        if corpo.get("report_url"):
            data["report_url"] = corpo["report_url"]
        if corpo.get("player_nickname"):
            data["player_nickname"] = corpo["player_nickname"]
        logger.info("Scarpe 2K enviado | pedido=%s confirmados=%s",
                    pedido, enviados)
        return LikeSystemResult(ok=True, status=200, data=data, error=None)


# Nome antigo mantido: handlers e testes já importam LikeSystemApi.
LikeSystemApi = LikeSystemScarpe
