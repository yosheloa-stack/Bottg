"""Scarpe 500 do Auto Like 720: credencial do painel ou kasane.

Ordem (Yosh 2026-12-16): se o dono preencheu usuário e senha do
Like System no Painel do dono -> Chaves e URLs (LS_USUARIO/LS_SENHA),
a etapa Scarpe 500 roda direto no painel Like System com essas
credenciais. Campos vazios = zero-config: cai pra kasane
(POST /api/bottg/scarpe), como antes.

Credencial preenchida mas recusada NÃO cai pra kasane (esconderia o
erro do dono) e envio incerto também não (re-disparo duplicaria).
Usuário/senha nunca vão para log nem para a tela: só booleanos.
"""
from __future__ import annotations

import logging
import re

from app.services.kasane_etapas import EtapaResult, KasaneEtapasApi, _chama_com_regiao
from app.services.likesystem import LikeSystemResult, LikeSystemScarpe

logger = logging.getLogger(__name__)


def _num(value) -> int | None:
    try:
        numero = int(value)
    except (TypeError, ValueError):
        return None
    return numero if numero >= 0 else None


class Scarpe720Api:
    """Etapa Scarpe 500: local (painel) quando configurado, senão kasane."""

    def __init__(
        self,
        local: LikeSystemScarpe,
        kasane: KasaneEtapasApi,
    ) -> None:
        self._local = local
        self._kasane = kasane

    @property
    def local_configurado(self) -> bool:
        return self._local.configured

    @property
    def configured(self) -> bool:
        return self._local.configured or self._kasane.configured

    def set_usuario(self, value: str) -> None:
        self._local.set_usuario(value)

    def set_senha(self, value: str) -> None:
        self._local.set_senha(value)

    async def scarpe(
        self, game_id: str, quantidade: int, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """Mesma assinatura que o Orquestrador720 já usa."""
        if int(quantidade) != 500:
            return EtapaResult(
                ok=False, status=400,
                erro=f"Quantidade Scarpe inválida: {quantidade}",
            )
        if not self._local.configured:
            # Zero-config: usuário/senha ficam na kasane.
            return await _chama_com_regiao(
                self._kasane.scarpe, game_id, quantidade,
                chave_idempotencia, region=region,
            )
        return await self._scarpe_local(game_id, region)

    async def _scarpe_local(self, game_id: str, region: str | None = None) -> EtapaResult:
        alvo = re.sub(r"\D", "", str(game_id or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return EtapaResult(ok=False, status=400, erro="ID inválido")
        antes, nick = await self._perfil(alvo, region)
        resultado = await _chama_com_regiao(
            self._local.send_likes, alvo, amount=500,
            region=str(region or "BR").upper(),
        )
        depois, nick_depois = await self._perfil(alvo, region)
        nick = nick_depois or nick or _nick(resultado)
        entrou = _entrou(resultado, antes, depois)
        if depois is None and antes is not None and entrou is not None:
            depois = antes + entrou
        if resultado.ok and entrou:
            logger.info(
                "Scarpe 500 local ok | id=%s antes=%s depois=%s entrou=%s",
                alvo, antes, depois, entrou,
            )
            return EtapaResult(
                ok=True, status=200, antes=antes, depois=depois,
                entrou=entrou, nick=nick,
            )
        if resultado.credencial:
            logger.warning("Scarpe 500 local: login recusado pelo painel")
            return EtapaResult(
                ok=False, status=int(resultado.status or 401),
                antes=antes, depois=depois, entrou=entrou, nick=nick,
                erro=(
                    "Scarpe recusou o login do Like System. Confira "
                    "usuário e senha em Painel do dono > Chaves e URLs."
                ),
            )
        if resultado.incerto or resultado.ok:
            # ok sem contador confiável também é incerto: não prova
            # entrega e nunca re-dispara pela kasane por cima.
            logger.warning(
                "Scarpe 500 local incerto | id=%s entrou=%s", alvo, entrou
            )
            return EtapaResult(
                ok=False, status=int(resultado.status or 0),
                antes=antes, depois=depois, entrou=entrou, nick=nick,
                incerto=True,
                erro="Scarpe não confirmou o envio de 500.",
            )
        logger.warning(
            "Scarpe 500 local falhou (provado) | id=%s entrou=%s",
            alvo, entrou,
        )
        return EtapaResult(
            ok=False, status=int(resultado.status or 502),
            antes=antes, depois=depois, entrou=entrou, nick=nick,
            nao_configurado=bool(resultado.nao_configurado),
            erro=resultado.error or "Scarpe recusou o envio de 500.",
        )

    async def _perfil(
        self, alvo: str, region: str | None = None
    ) -> tuple[int | None, str | None]:
        try:
            r = await _chama_com_regiao(
                self._local.player_info, alvo,
                region=str(region or "BR").upper(),
            )
        except Exception:  # noqa: BLE001 - medição não derruba a etapa
            return None, None
        if not r.ok:
            return None, None
        basic = (r.data or {}).get("basicInfo") or {}
        nick = basic.get("nickname") or basic.get("nick")
        return _num(basic.get("liked")), (
            str(nick).strip() if isinstance(nick, str) and nick.strip() else None
        )


def _nick(resultado: LikeSystemResult) -> str | None:
    nick = (resultado.data or {}).get("player_nickname")
    return nick.strip() if isinstance(nick, str) and nick.strip() else None


def _entrou(
    resultado: LikeSystemResult,
    antes: int | None,
    depois: int | None,
) -> int | None:
    """Menor número confiável: confirmado pelo painel x delta medido."""
    candidatos: list[int] = []
    confirmado = _num((resultado.data or {}).get("likes_sent"))
    if confirmado is not None:
        candidatos.append(confirmado)
    if antes is not None and depois is not None:
        candidatos.append(max(0, depois - antes))
    return min(candidatos) if candidatos else None
