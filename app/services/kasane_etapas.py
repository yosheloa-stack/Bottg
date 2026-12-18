"""Cliente das etapas de likes via kasane (contrato /api/bottg/*).

Contratos (Yosh, 2026-12-15):
- POST /api/bottg/reserva220        {id, chave_idempotencia}
- POST /api/bottg/userbot2000       {id, chave_idempotencia}
  (segunda etapa do 2220: userbot Telegram requisitando FFD VIP;
  NÃO é Scarpe — correção do Yosh 2026-12-15 20:20 BRT)
- POST /api/bottg/scarpe            {id, quantidade: 500,
                                     chave_idempotencia}
  (só a primeira etapa do 720; quantidade=2000 não é usado em
  nenhum produto do Bottg)
- POST /api/bottg/freefirelikes220  {id, chave_idempotencia}

Auth igual à loja de produtos: ``x-service-key: BOTTG_SERVICE_KEY``.
Resposta: {ok, antes, depois, entrou, nick, erro, incerto,
nao_configurado}. Nenhuma credencial de provedor (usuário/senha do painel
Scarpe, chave FreeFireLikes, chave Reserva) atravessa para o Bottg: quem
chama os provedores é a kasane, com o que já está configurado lá. Daqui
só sai o POST autenticado com a service key que o Bottg já tem.

Classificação (fail-closed, igual ao resto do Bottg):
- timeout / rede / 5xx / resposta ilegível = INCERTO (pode ter enviado;
  nunca é falha provada, nunca desconta dia);
- 401 / 404 ou ``nao_configurado=true`` = NÃO CONFIGURADO na kasane
  (indisponível sem cobrar + alerta ao dono, quem chama decide);
- 4xx/200 com ``ok=false`` e ``incerto=false`` = FALHA PROVADA (a kasane
  afirmou que não entregou; ``entrou`` pode trazer parcial confirmado);
- 200 com ``ok=true`` traz os contadores medidos (antes/depois/entrou).
  ``ok=true`` sem contador confiável NÃO prova entrega: quem decide é o
  orquestrador, aqui só transportamos os números.

Sem retry em nenhuma chamada: retry aqui seria re-disparo. Quem chama
registra a tentativa do dia antes (UNIQUE assinatura+data) e usa sempre
a mesma ``chave_idempotencia`` para a kasane deduplicar.

A service key nunca vai para log.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import aiohttp

logger = logging.getLogger(__name__)

# Envio real de likes pode demorar (userbot/FFD, painel Scarpe):
# teto generoso para o nosso relógio não transformar entrega lenta em
# "incerto" à toa.
TIMEOUT_S_PADRAO = 300.0
CAMINHO_RESERVA220 = "/api/bottg/reserva220"
CAMINHO_SCARPE = "/api/bottg/scarpe"
CAMINHO_FREEFIRELIKES220 = "/api/bottg/freefirelikes220"
CAMINHO_USERBOT2000 = "/api/bottg/userbot2000"
CAMINHO_FFHUB500 = "/api/bottg/ffhub500"
CAMINHO_STATUS = "/api/bottg/status"
CAMINHO_INFO = "/api/bottg/info"
# Info é leitura com sessão pré-aquecida + cache na kasane: teto curto
# (era 90s, tela travada). 8s cobre o frio; estourou = indisponível.
TIMEOUT_INFO_S = 8.0
CACHE_INFO_S = 30.0
# Scarpe no Bottg é só 500 (720 etapa 1). 2000 nunca: segunda etapa do
# 2220 é userbot2000 e o 2000 avulso foi removido da venda.
QUANTIDADES_SCARPE = (500,)

# Transporte injetável pra teste: (url, headers, body, timeout_s)
# -> (http_status, payload_dict_ou_None). Levantar exceção = rede/timeout.
Transport = Callable[
    [str, dict[str, str], dict[str, Any], float],
    Awaitable[tuple[int, "dict[str, Any] | None"]],
]


@dataclass
class EtapaResult:
    """Resultado normalizado de uma etapa de likes via kasane."""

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
        """True só quando dá para afirmar que a etapa não entregou."""
        return not self.ok and not self.incerto and not self.nao_configurado


# Nome histórico (cliente da Reserva nasceu primeiro).
ReservaResult = EtapaResult


@dataclass
class InfoResult:
    """Verificação de ID pela API de info própria da kasane.

    encontrado=False + indisponivel=False = o jogo não devolveu esse ID
    em nenhuma região sondada. indisponivel=True = não deu pra conferir
    (nunca afirmar que o ID não existe). Campo ausente sai None.
    """

    encontrado: bool = False
    nick: str | None = None
    regiao: str | None = None
    nivel: int | None = None
    likes: int | None = None
    bloqueada: bool = False
    indisponivel: bool = False
    erro: str | None = None
    tempo_ms: int | None = None


# Regiões bloqueadas (Yosh 17/12: todas menos Rússia e Índia).
# CIS = servidor da Rússia no jogo; IND/IN = Índia.
REGIOES_BLOQUEADAS = {"RU", "CIS", "IND", "IN"}


def regiao_bloqueada(regiao) -> bool:
    return str(regiao or "").strip().upper() in REGIOES_BLOQUEADAS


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


async def _chama_com_regiao(fn, *args, region: str | None = None, **kwargs):
    """Chama etapa nova com region=; fake antigo sem o parâmetro segue."""
    import inspect

    try:
        aceita = "region" in inspect.signature(fn).parameters or any(
            p.kind == p.VAR_KEYWORD
            for p in inspect.signature(fn).parameters.values()
        )
    except (TypeError, ValueError):
        aceita = True
    if aceita and region:
        return await fn(*args, region=region, **kwargs)
    return await fn(*args, **kwargs)


def _extra_regiao(chave_idempotencia: str, region: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {"chave_idempotencia": str(chave_idempotencia)}
    regiao = str(region or "").strip().upper()
    if regiao:
        extra["regiao"] = regiao
    return extra


class KasaneEtapasApi:
    """POSTs /api/bottg/* na kasane com x-service-key (uma chamada cada)."""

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
        self._info_cache: dict[str, tuple[float, InfoResult]] = {}

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    @property
    def base_url(self) -> str:
        return self._base

    def set_key(self, value: str) -> None:
        """Aplica a service key nova sem reiniciar (painel do dono)."""
        self._key = (value or "").strip()

    def set_base(self, value: str) -> None:
        self._base = (value or "").strip().rstrip("/")

    async def reserva220(
        self, game_id: str, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """Reserva 220 (primeira etapa do Auto Like 2220)."""
        return await self._post(
            CAMINHO_RESERVA220, "Reserva 220", game_id,
            _extra_regiao(chave_idempotencia, region),
        )

    async def userbot2000(
        self, game_id: str, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """Grande 2.000 do 2220 via kasane (userbot Telegram / FFD VIP).

        Resposta sanitizada no mesmo contrato das outras etapas; nenhuma
        sessão/credencial do userbot atravessa para o Bottg.
        """
        return await self._post(
            CAMINHO_USERBOT2000, "Userbot 2000", game_id,
            _extra_regiao(chave_idempotencia, region),
        )

    async def scarpe(
        self, game_id: str, quantidade: int, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """Scarpe via kasane: só 500 (primeira etapa do 720), uma vez."""
        if int(quantidade) not in QUANTIDADES_SCARPE:
            return EtapaResult(
                ok=False, status=400,
                erro=f"Quantidade Scarpe inválida: {quantidade}",
            )
        return await self._post(
            CAMINHO_SCARPE, f"Scarpe {int(quantidade)}", game_id,
            {
                "quantidade": int(quantidade),
                **_extra_regiao(chave_idempotencia, region),
            },
        )

    async def freefirelikes220(
        self, game_id: str, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """FreeFireLikes 220 (segunda etapa do Auto Like 720)."""
        return await self._post(
            CAMINHO_FREEFIRELIKES220, "FreeFireLikes 220", game_id,
            _extra_regiao(chave_idempotencia, region),
        )

    async def ffhub500(
        self, game_id: str, chave_idempotencia: str,
        region: str | None = None,
    ) -> EtapaResult:
        """Auto Like 500: FFHub 500-1000 via kasane (a chave fica lá)."""
        return await self._post(
            CAMINHO_FFHUB500, "FFHub 500", game_id,
            _extra_regiao(chave_idempotencia, region),
        )

    async def info(self, game_id: str) -> InfoResult:
        """Verifica o ID na API de info própria da kasane (só leitura).

        POST /api/bottg/info {id} -> {ok, encontrado, nick, regiao,
        nivel, likes, bloqueada, indisponivel}. Kasane antiga sem a
        rota (404), rede/timeout ou nao_configurado = indisponivel
        (quem chama oferece tentar de novo ou declarar a região).
        """
        alvo = re.sub(r"\D", "", str(game_id or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return InfoResult(erro="ID inválido")
        inicio = time.monotonic()
        cache = self._info_cache.get(alvo)
        if cache and time.monotonic() - cache[0] < CACHE_INFO_S:
            hit = cache[1]
            return InfoResult(
                encontrado=hit.encontrado, nick=hit.nick, regiao=hit.regiao,
                nivel=hit.nivel, likes=hit.likes, bloqueada=hit.bloqueada,
                indisponivel=hit.indisponivel, erro=hit.erro,
                tempo_ms=int((time.monotonic() - inicio) * 1000),
            )
        if not self.configured:
            return InfoResult(
                indisponivel=True,
                erro="Verificação de ID não configurada (kasane).",
            )
        headers = {
            "x-service-key": self._key,
            "Content-Type": "application/json",
        }
        try:
            if self._transport is not None:
                status, payload = await self._transport(
                    self._base + CAMINHO_INFO, headers, {"id": alvo}, TIMEOUT_INFO_S
                )
            else:
                timeout = aiohttp.ClientTimeout(total=TIMEOUT_INFO_S, connect=5)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(
                        self._base + CAMINHO_INFO,
                        json={"id": alvo},
                        headers=headers,
                    ) as resp:
                        try:
                            payload = await resp.json(content_type=None)
                        except Exception:  # noqa: BLE001
                            payload = None
                        status = resp.status
        except Exception as exc:  # noqa: BLE001 - rede/timeout = indisponível
            logger.warning(
                "Info ID sem resposta | id=%s erro=%s", alvo, type(exc).__name__
            )
            return InfoResult(
                indisponivel=True, erro="Não deu pra conferir o ID agora."
            )
        if status != 200 or not isinstance(payload, dict):
            logger.warning("Info ID indisponível | id=%s http=%s", alvo, status)
            return InfoResult(
                indisponivel=True, erro="Não deu pra conferir o ID agora."
            )
        regiao = _texto(payload.get("regiao"))
        resultado = InfoResult(
            encontrado=bool(payload.get("encontrado")),
            nick=_texto(payload.get("nick")),
            regiao=regiao.upper() if regiao else None,
            nivel=_num(payload.get("nivel")),
            likes=_num(payload.get("likes")),
            bloqueada=bool(payload.get("bloqueada"))
            or regiao_bloqueada(regiao),
            indisponivel=bool(payload.get("indisponivel")),
            erro=_texto(payload.get("erro")),
            tempo_ms=int((time.monotonic() - inicio) * 1000),
        )
        logger.info(
            "Info ID | id=%s tempo_ms=%s encontrado=%s",
            alvo, resultado.tempo_ms, resultado.encontrado,
        )
        if resultado.encontrado and not resultado.indisponivel:
            self._info_cache[alvo] = (time.monotonic(), resultado)
        return resultado

    async def status(self) -> dict[str, bool] | None:
        """Booleanos de configuração da kasane, ou None se não deu pra saber.

        POST /api/bottg/status -> {ok, configurado:{reserva, scarpe,
        freefirelikes, userbot, ffhub, produtos}}. Só booleanos, sem
        segredo. None = desconhecido (rede/404 kasane antiga): quem chama
        não bloqueia a venda só por isso; o nao_configurado da etapa na
        hora do envio continua protegendo sem cobrar.
        """
        if not self.configured:
            return None
        if self._transport is not None:
            try:
                http_status, data = await self._transport(
                    f"{self._base}{CAMINHO_STATUS}",
                    {"x-service-key": self._key},
                    {},
                    5.0,
                )
            except Exception:  # noqa: BLE001
                return None
            if http_status != 200 or not isinstance(data, dict):
                return None
            configurado = data.get("configurado")
            if not isinstance(configurado, dict):
                return None
            return {str(k): bool(v) for k, v in configurado.items()}
        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{self._base}{CAMINHO_STATUS}",
                    json={},
                    headers={"x-service-key": self._key},
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json(content_type=None)
        except Exception:  # noqa: BLE001 - status é diagnóstico, nunca quebra a venda
            return None
        if not isinstance(data, dict):
            return None
        configurado = data.get("configurado")
        if not isinstance(configurado, dict):
            return None
        return {str(k): bool(v) for k, v in configurado.items()}

    async def _post(
        self,
        caminho: str,
        rotulo: str,
        game_id: str,
        extra: dict[str, Any],
    ) -> EtapaResult:
        alvo = re.sub(r"\D", "", str(game_id or ""))
        if not re.fullmatch(r"\d{5,20}", alvo):
            return EtapaResult(ok=False, status=400, erro="ID inválido")
        if not self.configured:
            return EtapaResult(
                ok=False,
                status=0,
                nao_configurado=True,
                erro=f"{rotulo} não configurado (KASANE_URL/BOTTG_SERVICE_KEY).",
            )
        headers = {
            "x-service-key": self._key,
            "Content-Type": "application/json",
        }
        body = {"id": alvo, **extra}
        try:
            if self._transport is not None:
                status, payload = await self._transport(
                    self._base + caminho, headers, body, self._timeout_s
                )
            else:
                status, payload = await self._post_http(caminho, headers, body)
        except Exception as exc:  # noqa: BLE001 - rede/timeout = incerto
            logger.warning(
                "%s sem resposta | id=%s erro=%s",
                rotulo, alvo, type(exc).__name__,
            )
            return EtapaResult(
                ok=False,
                status=0,
                incerto=True,
                erro=f"{rotulo} não respondeu (timeout ou rede).",
            )
        return self._classifica(rotulo, alvo, int(status or 0), payload)

    async def _post_http(
        self, caminho: str, headers: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | None]:
        timeout = aiohttp.ClientTimeout(total=self._timeout_s, connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                self._base + caminho, json=body, headers=headers
            ) as resp:
                try:
                    payload = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001 - corpo ilegível
                    payload = None
                if not isinstance(payload, dict):
                    payload = None
                return resp.status, payload

    def _classifica(
        self,
        rotulo: str,
        alvo: str,
        status: int,
        payload: dict[str, Any] | None,
    ) -> EtapaResult:
        if status in (401, 404):
            logger.warning(
                "%s não configurado na kasane | id=%s http=%s",
                rotulo, alvo, status,
            )
            return EtapaResult(
                ok=False,
                status=status,
                nao_configurado=True,
                erro=(
                    f"Endpoint {rotulo} indisponível na kasane "
                    f"(HTTP {status})."
                ),
            )
        if status == 0 or status >= 500 or payload is None:
            # 5xx/timeout/corpo ilegível: pode ter enviado. Incerto.
            logger.warning(
                "%s incerto | id=%s http=%s corpo=%s",
                rotulo, alvo, status,
                "ok" if payload is not None else "ilegível",
            )
            return EtapaResult(
                ok=False,
                status=status,
                incerto=True,
                erro=f"{rotulo} não confirmou o envio.",
            )

        antes = _num(payload.get("antes"))
        depois = _num(payload.get("depois"))
        entrou = _num(payload.get("entrou"))
        nick = _texto(payload.get("nick"))
        erro = _texto(payload.get("erro"))

        if payload.get("nao_configurado") is True:
            logger.warning(
                "%s nao_configurado na kasane | id=%s http=%s",
                rotulo, alvo, status,
            )
            return EtapaResult(
                ok=False, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick, nao_configurado=True,
                erro=erro or f"{rotulo} não configurado na kasane.",
            )
        if payload.get("incerto") is True:
            return EtapaResult(
                ok=False, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick, incerto=True,
                erro=erro or f"{rotulo} não confirmou o envio.",
            )
        if payload.get("ok") is True and 200 <= status < 300:
            logger.info(
                "%s ok | id=%s antes=%s depois=%s entrou=%s",
                rotulo, alvo, antes, depois, entrou,
            )
            return EtapaResult(
                ok=True, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick, erro=None,
            )
        if payload.get("ok") is False and payload.get("incerto") is False:
            # A kasane afirmou que não entregou (entrou pode ser parcial
            # confirmado): falha provada.
            logger.warning(
                "%s falhou (provado) | id=%s http=%s erro=%s",
                rotulo, alvo, status, erro,
            )
            return EtapaResult(
                ok=False, status=status, antes=antes, depois=depois,
                entrou=entrou, nick=nick,
                erro=erro or f"{rotulo} recusou o envio.",
            )
        # Qualquer outro formato (ok ausente, 3xx, 4xx sem contrato):
        # não dá para provar que não enviou. Fail-closed: incerto.
        logger.warning(
            "%s resposta fora do contrato | id=%s http=%s",
            rotulo, alvo, status,
        )
        return EtapaResult(
            ok=False, status=status, antes=antes, depois=depois,
            entrou=entrou, nick=nick, incerto=True,
            erro=erro or f"Resposta inesperada de {rotulo}.",
        )


# ---------------------------------------------------------------------------
# Adaptadores 220/500: mesma interface que os schedulers/handlers já usam
# (enabled/configured, send_like/send_paid_likes, result.ok/status/data/
# error), mas a fonte é a kasane — nenhuma chave de provedor local.
#   Auto Like 220 + /like 220 -> freefirelikes220 (Auto Like System)
#   Auto Like 500             -> ffhub500 (FFHub ~500-1.000 medido;
#                                nunca promete 500 exato)
# Recibo só com medido: menor número confiável entre `entrou` e o delta
# antes->depois. Incerto = status 0 (schedulers não repetem no dia);
# nao_configurado = 503 (indisponível sem cobrar, motivo no log/dono).
# ---------------------------------------------------------------------------
import uuid as _uuid


@dataclass
class EtapaShimResult:
    ok: bool
    status: int = 0
    data: dict[str, Any] | None = None
    error: str = ""


def _medido_etapa(result: EtapaResult) -> int | None:
    candidatos: list[int] = []
    if result.entrou is not None:
        candidatos.append(max(0, int(result.entrou)))
    if result.antes is not None and result.depois is not None:
        candidatos.append(max(0, int(result.depois) - int(result.antes)))
    return min(candidatos) if candidatos else None


def _shim(result: EtapaResult, rotulo: str, region: str | None = None) -> EtapaShimResult:
    medido = _medido_etapa(result)
    data: dict[str, Any] = {
        "nickname": result.nick,
        "likes_before": result.antes,
        "likes_after": result.depois,
        "likes_sent": medido if medido is not None else 0,
        "likes_confirmed": medido,
        "region": str(region or "BR").upper(),
        "nao_configurado": bool(result.nao_configurado),
    }
    if result.nao_configurado:
        logger.warning("%s indisponível: kasane nao_configurado", rotulo)
        return EtapaShimResult(
            ok=False, status=503, data=data,
            error=result.erro or "Serviço não configurado.",
        )
    if result.incerto or (result.ok and medido is None):
        # Sem contador confiável não prova entrega: incerto, sem retry.
        data["probably_sent"] = True
        data["delivery_unknown"] = True
        return EtapaShimResult(
            ok=False, status=0, data=data,
            error=result.erro or "Envio sem confirmação do contador.",
        )
    if not result.ok:
        return EtapaShimResult(
            ok=False, status=int(result.status or 502), data=data,
            error=result.erro or "O serviço não entregou agora.",
        )
    return EtapaShimResult(ok=True, status=200, data=data)


class Kasane220Api:
    """Auto Like 220 e /like 220 via kasane freefirelikes220."""

    def __init__(self, etapas: KasaneEtapasApi) -> None:
        self._etapas = etapas

    @property
    def enabled(self) -> bool:
        return self._etapas.configured

    @property
    def configured(self) -> bool:
        return self._etapas.configured

    async def send_like(
        self,
        game_id: str,
        *,
        quantity: int = 220,
        region: str = "BR",
        chave_idempotencia: str | None = None,
    ) -> EtapaShimResult:
        chave = chave_idempotencia or (
            f"bottg-like220:{game_id}:{_uuid.uuid4().hex}"
        )
        result = await _chama_com_regiao(
            self._etapas.freefirelikes220, str(game_id), chave, region=region
        )
        return _shim(result, "Auto Like 220", region)


class Kasane500Api:
    """Auto Like 500 via kasane ffhub500 (entrega ~500-1.000 medido)."""

    def __init__(self, etapas: KasaneEtapasApi) -> None:
        self._etapas = etapas

    @property
    def configured(self) -> bool:
        return self._etapas.configured

    @property
    def enabled(self) -> bool:
        return self._etapas.configured

    async def send_paid_likes(
        self,
        game_id: str,
        *,
        chave_idempotencia: str | None = None,
        region: str | None = None,
    ) -> EtapaShimResult:
        chave = chave_idempotencia or (
            f"bottg500-avulso:{game_id}:{_uuid.uuid4().hex}"
        )
        result = await _chama_com_regiao(
            self._etapas.ffhub500, str(game_id), chave, region=region
        )
        return _shim(result, "Auto Like 500", region)
