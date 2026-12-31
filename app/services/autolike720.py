"""Auto Like 720 do Bottg: Scarpe 500 + FreeFireLikes 220, via kasane.

Desenho fechado (Yosh, 2026-12-15):
- Assinatura reusa ``ffhub_autolike_subscriptions`` com
  ``provider='kasane720'``; a tabela de tentativas é
  ``autolike720_attempts`` com UNIQUE(subscription_id, data_brt): uma
  tentativa por assinatura por dia, sem retry no mesmo dia.
- Rodada diária às 06:10 BRT, serial, um ID por vez, janela fixa SEM
  catch-up (igual ao 2220): janela perdida vai pro dia seguinte, nunca
  repete no mesmo dia.
- Etapas seriais, nesta ordem: Scarpe 500 primeiro (kasane
  POST /api/bottg/scarpe quantidade=500, uma vez), depois
  FreeFireLikes 220 (kasane POST /api/bottg/freefirelikes220). Sem
  gate: falha provada da primeira etapa não impede a segunda (o cliente
  recebe o que der), mas incerto/não-configurado/sem contador na
  primeira para o dia ali (fail-closed, igual ao 2220).
- Medido por etapa: vale o MENOR número confiável entre ``entrou`` e o
  delta antes->depois. ``ok=true`` sem contador = incerto (análise).

Regra de desconto do dia (mesmo padrão do 2220, documentada):
- As duas etapas entregaram algo confirmado (> 0 cada): dia DESCONTADO.
  Total abaixo de 720 (alguma etapa abaixo da meta 500/220) = parcial
  confirmado: avisa cliente e dono e desconta.
- Só uma etapa entregou (a outra falhou provada com 0): dia NÃO
  desconta, avisa cliente e dono (etapa sozinha não é o plano vendido,
  igual à primeira etapa sozinha do 2220).
- Qualquer incerto: análise, dia NÃO desconta até resolver, alerta dono.
- Não configurado na kasane: indisponível, dia NÃO desconta, alerta dono.
- Restart no meio: tentativa ``processando`` vira ``analise`` no boot
  (``recuperar_processando``), nunca re-dispara.

Quem desconta o dia: o orquestrador decide e grava ``dia_descontado=1``
na tentativa (livro-razão). ``aplicar_dia`` injetado é chamado uma única
vez para aplicar sends_done+1/next_send_at e pode devolver os dias
restantes; precisa ser idempotente por (subscription_id, data_brt).

Texto para o cliente nunca nomeia provedor: "primeira etapa"/"segunda
etapa" e só números reais medidos (linha sem número é omitida).
"""
from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable

from app.services.autolike2220 import (
    STATUS_ANALISE,
    STATUS_ENTREGUE,
    STATUS_FALHA,
    STATUS_JA_EXECUTADO,
    STATUS_NAO_CONFIGURADO,
    STATUS_PARCIAL,
    STATUS_PROCESSANDO,
    STATUS_SEM_DIAS,
    TZ_BRT,
    Disponibilidade,
    _Etapa,
    _chama_scarpe,
    _em_brt,
    _fmt,
    _inteiro,
    _medido_gate,
    _normaliza_reserva,
    data_brt,
    devida_hoje,
    proxima_rodada_2220,
    rodada_do_dia,
)

logger = logging.getLogger(__name__)


async def _chama_ffl(fn, game_id: str, chave: str, region: str | None = None):
    """ffl_fn novo aceita region=; mock antigo (2 args) continua válido."""
    import inspect

    try:
        aceita = "region" in inspect.signature(fn).parameters or any(
            p.kind == p.VAR_KEYWORD
            for p in inspect.signature(fn).parameters.values()
        )
    except (TypeError, ValueError):
        aceita = True
    if aceita and region:
        return await fn(game_id, chave, region=region)
    return await fn(game_id, chave)

PROVIDER = "kasane720"
META_PRIMEIRA_ETAPA = 500
META_SEGUNDA_ETAPA = 220
META_TOTAL = META_PRIMEIRA_ETAPA + META_SEGUNDA_ETAPA

# Janela fixa do Auto Like 720: 06:10 BRT (uma por dia, sem catch-up).
# Reusa as funções puras do 2220, passando a janela do 720.
RODADA_HORA_720 = 6
RODADA_MINUTO_720 = 10


def rodada_do_dia_720(dia):
    return rodada_do_dia(dia, RODADA_HORA_720, RODADA_MINUTO_720)


def proxima_rodada_720(now):
    return proxima_rodada_2220(now, RODADA_HORA_720, RODADA_MINUTO_720)


def devida_hoje_720(now, *, ultima_data_executada=None, nao_antes_de=None):
    return devida_hoje(
        now,
        ultima_data_executada=ultima_data_executada,
        nao_antes_de=nao_antes_de,
        hora=RODADA_HORA_720,
        minuto=RODADA_MINUTO_720,
    )

__all__ = [
    "PROVIDER",
    "META_PRIMEIRA_ETAPA",
    "META_SEGUNDA_ETAPA",
    "META_TOTAL",
    "STATUS_ANALISE",
    "STATUS_ENTREGUE",
    "STATUS_FALHA",
    "STATUS_JA_EXECUTADO",
    "STATUS_NAO_CONFIGURADO",
    "STATUS_PARCIAL",
    "STATUS_PROCESSANDO",
    "STATUS_SEM_DIAS",
    "TZ_BRT",
    "Orquestrador720",
    "Resultado720",
    "chave_idempotencia_720",
    "data_brt",
    "devida_hoje",
    "disponibilidade_720",
    "ensure_schema",
    "criar_tentativa",
    "obter_tentativa",
    "atualizar_tentativa",
    "listar_tentativas",
    "recuperar_processando",
    "montar_resumo",
    "resumo_assinatura",
    "texto_aviso_cliente",
    "texto_aviso_dono",
    "texto_resumo",
    "proxima_rodada_720",
    "rodada_do_dia",
    "rodada_do_dia_720",
    "devida_hoje_720",
    "RODADA_HORA_720",
    "RODADA_MINUTO_720",
]


def chave_idempotencia_720(subscription_id: int, dia: date | str) -> str:
    """Chave determinística do dia: mesma assinatura+data, mesma chave."""
    dia_str = dia.isoformat() if isinstance(dia, date) else str(dia)
    return f"bottg720:{int(subscription_id)}:{dia_str}"


def disponibilidade_720(kasane: Any) -> Disponibilidade:
    """720 só depende da kasane (KASANE_URL/BOTTG_SERVICE_KEY).

    Aceita bool ou objeto com ``.configured``. Sem a service key a
    compra fica indisponível e nada é cobrado; se a kasane responder
    nao_configurado na hora do envio, o dia fecha indisponível sem
    desconto e o dono é alertado (ver orquestrador).
    """
    configurado = (
        kasane if isinstance(kasane, bool)
        else bool(getattr(kasane, "configured", False))
    )
    if configurado:
        return Disponibilidade(disponivel=True)
    return Disponibilidade(
        disponivel=False,
        motivo_cliente="O Auto Like 720 está indisponível no momento.",
        motivo_dono=(
            "Auto Like 720 sem configurar: kasane "
            "(KASANE_URL/BOTTG_SERVICE_KEY)"
        ),
    )


# ── schema e CRUD das tentativas ──────────────────────────────────────

SCHEMA_720 = """
CREATE TABLE IF NOT EXISTS autolike720_attempts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id     INTEGER NOT NULL,
    data_brt            TEXT NOT NULL,
    game_id             TEXT NOT NULL,
    user_id             INTEGER,
    status              TEXT NOT NULL DEFAULT 'processando',
    etapa               TEXT NOT NULL DEFAULT 'scarpe',
    chave_idempotencia  TEXT NOT NULL,
    nick                TEXT,
    scarpe_antes        INTEGER,
    scarpe_depois       INTEGER,
    scarpe_entrou       INTEGER,
    scarpe_status       TEXT,
    scarpe_erro         TEXT,
    ffl_antes           INTEGER,
    ffl_depois          INTEGER,
    ffl_entrou          INTEGER,
    ffl_status          TEXT,
    ffl_erro            TEXT,
    total_entrou        INTEGER,
    dia_descontado      INTEGER NOT NULL DEFAULT 0,
    motivo              TEXT,
    criado_em           INTEGER NOT NULL,
    atualizado_em       INTEGER NOT NULL,
    concluido_em        INTEGER,
    UNIQUE(subscription_id, data_brt)
);
CREATE INDEX IF NOT EXISTS idx_autolike720_attempts_status
ON autolike720_attempts(status, data_brt);
CREATE INDEX IF NOT EXISTS idx_autolike720_attempts_sub
ON autolike720_attempts(subscription_id, data_brt);
"""

_COLUNAS_ATUALIZAVEIS = {
    "status", "etapa", "nick",
    "scarpe_antes", "scarpe_depois", "scarpe_entrou",
    "scarpe_status", "scarpe_erro",
    "ffl_antes", "ffl_depois", "ffl_entrou",
    "ffl_status", "ffl_erro",
    "total_entrou", "dia_descontado", "motivo", "concluido_em",
}


def _linha_para_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {chave: row[chave] for chave in row.keys()}


async def ensure_schema(conn: Any) -> None:
    """Cria autolike720_attempts (idempotente). Chamar no connect."""
    await conn.executescript(SCHEMA_720)
    await conn.commit()


async def criar_tentativa(
    conn: Any,
    *,
    subscription_id: int,
    data_brt: date | str,
    game_id: str,
    user_id: int | None,
    chave_idempotencia: str,
    agora_ts: int,
) -> dict[str, Any] | None:
    """Reserva o dia (status processando). None = dia já tinha tentativa."""
    dia = data_brt.isoformat() if isinstance(data_brt, date) else str(data_brt)
    cursor = await conn.execute(
        """
        INSERT OR IGNORE INTO autolike720_attempts
            (subscription_id, data_brt, game_id, user_id, status, etapa,
             chave_idempotencia, criado_em, atualizado_em)
        VALUES (?, ?, ?, ?, 'processando', 'scarpe', ?, ?, ?)
        """,
        (int(subscription_id), dia, str(game_id), user_id,
         str(chave_idempotencia), int(agora_ts), int(agora_ts)),
    )
    await conn.commit()
    if cursor.rowcount == 0:
        return None
    return await obter_tentativa(conn, subscription_id, dia)


async def obter_tentativa(
    conn: Any, subscription_id: int, data_brt: date | str
) -> dict[str, Any] | None:
    dia = data_brt.isoformat() if isinstance(data_brt, date) else str(data_brt)
    async with conn.execute(
        "SELECT * FROM autolike720_attempts "
        "WHERE subscription_id = ? AND data_brt = ?",
        (int(subscription_id), dia),
    ) as cursor:
        return _linha_para_dict(await cursor.fetchone())


async def atualizar_tentativa(
    conn: Any, tentativa_id: int, *, agora_ts: int, **campos: Any
) -> None:
    """Atualiza colunas conhecidas da tentativa (whitelist)."""
    itens = {k: v for k, v in campos.items() if k in _COLUNAS_ATUALIZAVEIS}
    if not itens:
        return
    sets = ", ".join(f"{coluna} = ?" for coluna in itens)
    await conn.execute(
        f"UPDATE autolike720_attempts SET {sets}, atualizado_em = ? "
        "WHERE id = ?",
        (*itens.values(), int(agora_ts), int(tentativa_id)),
    )
    await conn.commit()


async def listar_tentativas(
    conn: Any, subscription_id: int, *, limite: int = 90
) -> list[dict[str, Any]]:
    """Histórico da assinatura, dia mais recente primeiro."""
    async with conn.execute(
        "SELECT * FROM autolike720_attempts WHERE subscription_id = ? "
        "ORDER BY data_brt DESC LIMIT ?",
        (int(subscription_id), max(1, int(limite))),
    ) as cursor:
        return [_linha_para_dict(row) for row in await cursor.fetchall()]


async def recuperar_processando(
    conn: Any, *, agora_ts: int
) -> list[dict[str, Any]]:
    """Boot: tentativa interrompida vira analise, nunca re-dispara."""
    async with conn.execute(
        "SELECT * FROM autolike720_attempts WHERE status = 'processando'"
    ) as cursor:
        afetadas = [_linha_para_dict(row) for row in await cursor.fetchall()]
    if afetadas:
        await conn.execute(
            """
            UPDATE autolike720_attempts
            SET status = 'analise',
                motivo = 'interrompido_restart',
                atualizado_em = ?
            WHERE status = 'processando'
            """,
            (int(agora_ts),),
        )
        await conn.commit()
        logger.warning(
            "Auto Like 720: %s tentativa(s) interrompida(s) -> analise",
            len(afetadas),
        )
    return afetadas


# ── resultado estruturado do dia ──────────────────────────────────────


@dataclass
class Resultado720:
    status: str
    subscription_id: int
    data_brt: str
    game_id: str
    nick: str | None = None
    antes: int | None = None
    scarpe_entrou: int | None = None
    ffl_entrou: int | None = None
    total: int | None = None
    depois: int | None = None
    dias_restantes: int | None = None
    dia_descontado: bool = False
    motivo: str | None = None
    tentativa_id: int | None = None
    ja_existia: bool = False

    @property
    def etapa1_entrou(self) -> int | None:
        return self.scarpe_entrou

    @property
    def etapa2_entrou(self) -> int | None:
        return self.ffl_entrou

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "subscription_id": self.subscription_id,
            "data_brt": self.data_brt,
            "game_id": self.game_id,
            "nick": self.nick,
            "antes": self.antes,
            "primeira_etapa": self.scarpe_entrou,
            "segunda_etapa": self.ffl_entrou,
            "scarpe_entrou": self.scarpe_entrou,
            "ffl_entrou": self.ffl_entrou,
            "total": self.total,
            "depois": self.depois,
            "dias_restantes": self.dias_restantes,
            "dia_descontado": self.dia_descontado,
            "motivo": self.motivo,
            "tentativa_id": self.tentativa_id,
            "ja_existia": self.ja_existia,
        }


def _linhas_numeros(resultado: Resultado720) -> list[str]:
    linhas = []
    linhas.append(f"ID: <code>{html.escape(str(resultado.game_id))}</code>")
    if resultado.antes is not None:
        linhas.append(f"Likes antes: <b>{_fmt(resultado.antes)}</b>")
    if resultado.total is not None:
        linhas.append(f"Total de hoje: <b>+{_fmt(resultado.total)}</b>")
    if resultado.depois is not None:
        linhas.append(f"Likes depois: <b>{_fmt(resultado.depois)}</b>")
    return linhas


def texto_aviso_cliente(resultado: Resultado720) -> str:
    """Aviso do dia para o cliente: pt-BR, sem emoji, sem nome de provedor."""
    numeros = _linhas_numeros(resultado)
    dias = (
        f"Dias restantes: <b>{resultado.dias_restantes}</b>"
        if resultado.dias_restantes is not None
        else None
    )

    def monta(titulo: str, *extras: str | None) -> str:
        linhas = [f"<b>{titulo}</b>", "━━━━━━━━━━━━━━━━━━━━", *numeros]
        linhas += [extra for extra in extras if extra]
        if dias:
            linhas.append(dias)
        return "\n".join(linhas)

    if resultado.status == STATUS_ENTREGUE:
        from app.premium import emoji_premium as e
        from app.premium import titulo_letras

        nick = str(resultado.nick or "").strip()
        nick_txt = f" · <b>{html.escape(nick)}</b>" if nick and nick.lower() != "jogador" else ""
        total_hoje = resultado.total or 0
        if resultado.antes is not None and resultado.depois is not None:
            contador = (
                f"{e('likes')} {_fmt(resultado.antes)} {e('enviar')} "
                f"<b>{_fmt(resultado.depois)}</b> · {e('presente')} "
                f"<b>+{_fmt(total_hoje)} hoje</b>"
            )
        else:
            contador = f"{e('likes')} <b>+{_fmt(total_hoje)} likes hoje</b>"
        dias_txt = (
            f" · {e('historico')} <b>{resultado.dias_restantes} dias</b> restantes"
            if resultado.dias_restantes is not None else ""
        )
        return "\n".join([
            f"{e('autolike')} <b>Auto Like ativo</b>{nick_txt}",
            f"{e('presente')} <b>720/dia</b>{dias_txt}",
            contador,
            "",
            "<blockquote expandable>"
            f"{e('conta')} ID: <code>{html.escape(str(resultado.game_id))}</code>\n"
            f"{e('historico')} Próximo envio automático amanhã às 06:10"
            "</blockquote>",
            titulo_letras("AURORA"),
        ])
    if resultado.status == STATUS_PARCIAL:
        return monta(
            "AUTO LIKE 720 — ENVIO DO DIA PARCIAL",
            "O envio de hoje entregou menos que os 720 likes. "
            "O dia foi descontado pela entrega confirmada acima. "
            "Nossa equipe já foi avisada.",
        )
    if resultado.status == STATUS_ANALISE:
        return monta(
            "AUTO LIKE 720 — ENVIO DE HOJE EM ANÁLISE",
            "O envio de hoje não foi confirmado por completo e ficou em "
            "análise para conferência.",
            "Seu dia <b>não foi descontado</b> enquanto a análise não "
            "termina. Você será avisado aqui.",
        )
    if resultado.status == STATUS_SEM_DIAS:
        return monta(
            "AUTO LIKE 720 — PLANO CONCLUÍDO",
            "Todos os dias do seu plano já foram entregues.",
        )
    # falha / nao_configurado / qualquer outro: genérico, sem detalhe interno.
    if resultado.scarpe_entrou and not resultado.ffl_entrou:
        detalhe = (
            "O envio de hoje não foi entregue por completo. "
            "Nossa equipe já foi avisada."
        )
    elif resultado.ffl_entrou and not resultado.scarpe_entrou:
        detalhe = (
            "O envio de hoje não foi entregue por completo. "
            "Nossa equipe já foi avisada."
        )
    elif resultado.status == STATUS_NAO_CONFIGURADO:
        detalhe = (
            "O envio de hoje está temporariamente indisponível. "
            "Nossa equipe já foi avisada."
        )
    else:
        detalhe = "Não foi possível fazer o envio de hoje."
    return monta(
        "AUTO LIKE 720 — ENVIO DE HOJE NÃO FEITO",
        detalhe,
        "Seu dia <b>não foi descontado</b>. A próxima tentativa é amanhã "
        "às 06:10 (horário de Brasília).",
    )


def texto_aviso_dono(resultado: Resultado720) -> str:
    """Aviso interno (pode nomear as etapas e o motivo técnico)."""
    linhas = [
        "<b>Auto Like 720 precisa de atenção</b>",
        f"Status: <code>{html.escape(resultado.status)}</code>",
        f"Assinatura: <code>{resultado.subscription_id}</code> "
        f"· dia <code>{html.escape(resultado.data_brt)}</code>",
        f"ID: <code>{html.escape(str(resultado.game_id))}</code>",
    ]
    if resultado.nick:
        linhas.append(f"Nick: <b>{html.escape(str(resultado.nick))}</b>")
    if resultado.antes is not None:
        linhas.append(f"Antes: <b>{_fmt(resultado.antes)}</b>")
    if resultado.scarpe_entrou is not None:
        linhas.append(f"Scarpe 500: <b>+{_fmt(resultado.scarpe_entrou)}</b>")
    if resultado.ffl_entrou is not None:
        linhas.append(f"FreeFireLikes 220: <b>+{_fmt(resultado.ffl_entrou)}</b>")
    if resultado.total is not None:
        linhas.append(f"Total: <b>+{_fmt(resultado.total)}</b>")
    if resultado.depois is not None:
        linhas.append(f"Depois: <b>{_fmt(resultado.depois)}</b>")
    linhas.append(
        "Dia descontado: <b>sim</b>" if resultado.dia_descontado
        else "Dia descontado: <b>não</b>"
    )
    if resultado.motivo:
        linhas.append(
            f"Motivo: <code>{html.escape(str(resultado.motivo))[:500]}</code>"
        )
    return "\n".join(linhas)


# ── orquestrador ──────────────────────────────────────────────────────
# Dependências injetadas (testável com mock, sem rede):
#   scarpe_fn(game_id, quantidade, chave_idempotencia) -> EtapaResult|dict
#   ffl_fn(game_id, chave_idempotencia)                -> EtapaResult|dict
#   perfil_fn(game_id) -> dict|None (nick/likes) [opcional]
#   notify_client(assinatura, texto, resultado)
#   notify_owner(texto, resultado)
#   aplicar_dia(assinatura, resultado) -> dias_restantes|None [opcional]
#   clock() -> datetime

ScarpeFn = Callable[..., Awaitable[Any]]
FflFn = Callable[[str, str], Awaitable[Any]]
PerfilFn = Callable[[str], Awaitable[Any]]
NotifyClient = Callable[[dict, str, Resultado720], Awaitable[None]]
NotifyOwner = Callable[[str, Resultado720], Awaitable[None]]
AplicarDia = Callable[[dict, Resultado720], Awaitable["int | None"]]


def _status_etapa(etapa: _Etapa) -> str:
    return (
        "nao_configurado" if etapa.nao_configurado
        else "incerto" if etapa.incerto
        else "ok" if etapa.ok
        else "falha"
    )


class Orquestrador720:
    """Executa o dia de uma assinatura 720, serial, etapas em ordem."""

    def __init__(
        self,
        conn: Any,
        *,
        scarpe_fn: ScarpeFn,
        ffl_fn: FflFn,
        notify_client: NotifyClient | None = None,
        notify_owner: NotifyOwner | None = None,
        aplicar_dia: AplicarDia | None = None,
        perfil_fn: PerfilFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._conn = conn
        self._scarpe_fn = scarpe_fn
        self._ffl_fn = ffl_fn
        self._notify_client = notify_client
        self._notify_owner = notify_owner
        self._aplicar_dia = aplicar_dia
        self._perfil_fn = perfil_fn
        self._clock = clock or (lambda: datetime.now(TZ_BRT))
        self._fila = asyncio.Lock()

    async def executar_dia(
        self,
        assinatura: dict[str, Any],
        data_brt: date | str | None = None,
    ) -> Resultado720:
        """Executa (ou devolve o já executado) o dia da assinatura.

        Segunda chamada no mesmo dia devolve o resultado gravado sem
        chamar nenhuma etapa e sem avisar de novo.
        """
        async with self._fila:
            return await self._executar_dia(assinatura, data_brt)

    async def executar_rodada(
        self,
        assinaturas: list[dict[str, Any]],
        data_brt: date | str | None = None,
    ) -> list[Resultado720]:
        """Rodada serial: uma assinatura por vez, erro de uma não para as outras."""
        resultados = []
        for assinatura in assinaturas:
            try:
                resultados.append(
                    await self.executar_dia(assinatura, data_brt)
                )
            except Exception:  # noqa: BLE001 - rodada segue para o próximo ID
                logger.exception(
                    "Auto Like 720: erro inesperado na assinatura %s",
                    assinatura.get("id"),
                )
        return resultados

    async def _executar_dia(
        self, assinatura: dict[str, Any], data_brt: date | str | None
    ) -> Resultado720:
        agora = _em_brt(self._clock())
        dia = (
            data_brt
            if isinstance(data_brt, date)
            else date.fromisoformat(str(data_brt))
            if data_brt
            else agora.date()
        )
        dia_str = dia.isoformat()
        sub_id = int(assinatura["id"])
        game_id = str(assinatura["game_id"])
        days_total = int(assinatura.get("days_total") or 0)
        sends_done = int(assinatura.get("sends_done") or 0)
        dias_restantes = max(0, days_total - sends_done)

        existente = await obter_tentativa(self._conn, sub_id, dia_str)
        if existente is not None:
            return self._resultado_da_tentativa(
                existente, dias_restantes=dias_restantes
            )

        if days_total <= 0 or sends_done >= days_total:
            resultado = Resultado720(
                status=STATUS_SEM_DIAS,
                subscription_id=sub_id,
                data_brt=dia_str,
                game_id=game_id,
                dias_restantes=0,
                motivo="sem_dias_restantes",
            )
            await self._avisa_cliente(assinatura, resultado)
            return resultado

        chave = chave_idempotencia_720(sub_id, dia)
        tentativa = await criar_tentativa(
            self._conn,
            subscription_id=sub_id,
            data_brt=dia_str,
            game_id=game_id,
            user_id=_inteiro(assinatura.get("user_id")),
            chave_idempotencia=chave,
            agora_ts=int(agora.timestamp()),
        )
        if tentativa is None:  # corrida: outro processo reservou o dia
            existente = await obter_tentativa(self._conn, sub_id, dia_str)
            if existente is not None:
                return self._resultado_da_tentativa(
                    existente, dias_restantes=dias_restantes
                )
            raise RuntimeError("tentativa 720 sumiu após conflito de UNIQUE")
        tentativa_id = int(tentativa["id"])

        resultado = Resultado720(
            status=STATUS_PROCESSANDO,
            subscription_id=sub_id,
            data_brt=dia_str,
            game_id=game_id,
            dias_restantes=dias_restantes,
            tentativa_id=tentativa_id,
        )

        perfil_antes = await self._perfil(game_id)
        if perfil_antes:
            resultado.antes = _inteiro(perfil_antes.get("likes"))
            resultado.nick = perfil_antes.get("nick") or None

        # ── primeira etapa: Scarpe 500 (uma vez) ──────────────────────
        try:
            bruto = await _chama_scarpe(
                self._scarpe_fn, game_id, META_PRIMEIRA_ETAPA,
                f"{chave}:scarpe500",
                region=str(assinatura.get("region") or "BR").upper(),
            )
            scarpe = _normaliza_reserva(bruto)
        except Exception as exc:  # noqa: BLE001 - exceção = incerto
            logger.exception("Auto Like 720: scarpe_fn levantou exceção")
            scarpe = _Etapa(
                incerto=True, erro=f"exceção na primeira etapa: {type(exc).__name__}"
            )

        medido1 = _medido_gate(scarpe)
        if scarpe.antes is not None:
            resultado.antes = scarpe.antes
        resultado.nick = scarpe.nick or resultado.nick
        resultado.scarpe_entrou = medido1
        if scarpe.depois is not None:
            resultado.depois = scarpe.depois
        elif resultado.antes is not None and medido1 is not None:
            resultado.depois = resultado.antes + medido1
        resultado.total = medido1
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            nick=resultado.nick,
            scarpe_antes=scarpe.antes,
            scarpe_depois=scarpe.depois,
            scarpe_entrou=medido1,
            scarpe_status=_status_etapa(scarpe),
            scarpe_erro=scarpe.erro,
        )

        if scarpe.nao_configurado:
            resultado.status = STATUS_NAO_CONFIGURADO
            resultado.motivo = scarpe.erro or "primeira_etapa_nao_configurada"
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if scarpe.incerto or (scarpe.ok and medido1 is None):
            # Incerto (ou sucesso sem contador): não chama a segunda
            # etapa no escuro e não desconta até resolver.
            resultado.status = STATUS_ANALISE
            resultado.motivo = scarpe.erro or "primeira_etapa_incerta"
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if medido1 is None:
            # Falha sem contador nenhum: trata como 0 provado só se a
            # kasane afirmou ok=false/incerto=false.
            medido1 = 0
            resultado.scarpe_entrou = 0
            resultado.total = 0

        # ── segunda etapa: FreeFireLikes 220, em série ────────────────
        ffl_antes = resultado.depois
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            etapa="ffl",
            ffl_antes=ffl_antes,
        )
        try:
            bruto = await _chama_ffl(
                self._ffl_fn, game_id, f"{chave}:ffl220",
                region=str(assinatura.get("region") or "BR").upper(),
            )
            ffl = _normaliza_reserva(bruto)
        except Exception as exc:  # noqa: BLE001 - exceção = incerto
            logger.exception("Auto Like 720: ffl_fn levantou exceção")
            ffl = _Etapa(
                incerto=True, erro=f"exceção na segunda etapa: {type(exc).__name__}"
            )

        medido2 = _medido_gate(ffl)
        resultado.nick = ffl.nick or resultado.nick
        if ffl.antes is not None and resultado.antes is None:
            resultado.antes = ffl.antes
        if medido2 is not None:
            resultado.ffl_entrou = medido2
            resultado.total = medido1 + medido2
        if ffl.depois is not None:
            resultado.depois = ffl.depois
        elif ffl_antes is not None and medido2 is not None:
            resultado.depois = ffl_antes + medido2
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            nick=resultado.nick,
            ffl_depois=ffl.depois,
            ffl_entrou=medido2,
            ffl_status=_status_etapa(ffl),
            ffl_erro=ffl.erro,
        )

        if ffl.nao_configurado:
            resultado.status = STATUS_NAO_CONFIGURADO
            resultado.motivo = ffl.erro or "segunda_etapa_nao_configurada"
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if ffl.incerto or (ffl.ok and medido2 is None):
            resultado.status = STATUS_ANALISE
            resultado.motivo = ffl.erro or "segunda_etapa_incerta"
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if medido2 is None:
            medido2 = 0
            resultado.ffl_entrou = 0
            resultado.total = medido1

        # ── fechamento: regra de desconto documentada no topo ────────
        if medido1 > 0 and medido2 > 0:
            resultado.dia_descontado = True
            if medido1 >= META_PRIMEIRA_ETAPA and medido2 >= META_SEGUNDA_ETAPA:
                resultado.status = STATUS_ENTREGUE
            else:
                resultado.status = STATUS_PARCIAL
                resultado.motivo = (
                    f"parcial_{medido1}_de_{META_PRIMEIRA_ETAPA}"
                    f"+{medido2}_de_{META_SEGUNDA_ETAPA}"
                )
            return await self._fecha(
                assinatura,
                resultado,
                avisar_dono=resultado.status == STATUS_PARCIAL,
            )

        # Uma etapa (ou as duas) com 0 provado: dia não desconta.
        resultado.status = STATUS_FALHA
        if medido1 == 0 and medido2 == 0:
            resultado.motivo = scarpe.erro or ffl.erro or "nenhuma_etapa_entregou"
        elif medido1 == 0:
            resultado.motivo = scarpe.erro or "primeira_etapa_zero"
        else:
            resultado.motivo = ffl.erro or "segunda_etapa_zero"
        return await self._fecha(assinatura, resultado, avisar_dono=True)

    async def _fecha(
        self,
        assinatura: dict[str, Any],
        resultado: Resultado720,
        *,
        avisar_dono: bool,
    ) -> Resultado720:
        """Grava o fechamento, aplica o desconto e avisa cliente/dono."""
        agora_ts = int(_em_brt(self._clock()).timestamp())
        if resultado.dia_descontado:
            resultado.dias_restantes = max(
                0, (resultado.dias_restantes or 0) - 1
            )
        if resultado.tentativa_id is not None:
            await atualizar_tentativa(
                self._conn,
                resultado.tentativa_id,
                agora_ts=agora_ts,
                status=resultado.status,
                etapa="concluida",
                nick=resultado.nick,
                total_entrou=resultado.total,
                dia_descontado=1 if resultado.dia_descontado else 0,
                motivo=resultado.motivo,
                concluido_em=agora_ts,
            )
        if resultado.dia_descontado and self._aplicar_dia is not None:
            try:
                restantes = await self._aplicar_dia(assinatura, resultado)
                if restantes is not None:
                    resultado.dias_restantes = int(restantes)
            except Exception:  # noqa: BLE001 - desconto já está no razão
                logger.exception(
                    "Auto Like 720: aplicar_dia falhou sub=%s data=%s; "
                    "coordenador reconcilia por autolike720_attempts",
                    resultado.subscription_id,
                    resultado.data_brt,
                )
                avisar_dono = True
                resultado.motivo = (
                    (resultado.motivo + "; " if resultado.motivo else "")
                    + "aplicar_dia_falhou"
                )
        logger.info(
            "Auto Like 720 | sub=%s data=%s status=%s scarpe=%s "
            "ffl=%s total=%s dia_descontado=%s",
            resultado.subscription_id, resultado.data_brt, resultado.status,
            resultado.scarpe_entrou, resultado.ffl_entrou,
            resultado.total, resultado.dia_descontado,
        )
        await self._avisa_cliente(assinatura, resultado)
        if avisar_dono:
            await self._avisa_dono(resultado)
        return resultado

    def _resultado_da_tentativa(
        self, tentativa: dict[str, Any], *, dias_restantes: int
    ) -> Resultado720:
        status = str(tentativa.get("status") or STATUS_ANALISE)
        if status == STATUS_PROCESSANDO:
            status = STATUS_ANALISE
        return Resultado720(
            status=status,
            subscription_id=int(tentativa["subscription_id"]),
            data_brt=str(tentativa["data_brt"]),
            game_id=str(tentativa["game_id"]),
            nick=tentativa.get("nick"),
            antes=tentativa.get("scarpe_antes"),
            scarpe_entrou=tentativa.get("scarpe_entrou"),
            ffl_entrou=tentativa.get("ffl_entrou"),
            total=tentativa.get("total_entrou"),
            depois=(
                tentativa.get("ffl_depois")
                if tentativa.get("ffl_depois") is not None
                else tentativa.get("scarpe_depois")
            ),
            dias_restantes=dias_restantes,
            dia_descontado=bool(tentativa.get("dia_descontado")),
            motivo=tentativa.get("motivo") or STATUS_JA_EXECUTADO,
            tentativa_id=int(tentativa["id"]),
            ja_existia=True,
        )

    async def _perfil(self, game_id: str) -> dict[str, Any] | None:
        if self._perfil_fn is None:
            return None
        try:
            bruto = await self._perfil_fn(game_id)
        except Exception:  # noqa: BLE001 - perfil é só medição extra
            logger.exception("Auto Like 720: perfil_fn falhou")
            return None
        if not isinstance(bruto, dict):
            return None
        return {
            "nick": bruto.get("nick") or bruto.get("nickname"),
            "likes": _inteiro(bruto.get("likes", bruto.get("liked"))),
        }

    async def _avisa_cliente(
        self, assinatura: dict[str, Any], resultado: Resultado720
    ) -> None:
        if self._notify_client is None:
            return
        try:
            await self._notify_client(
                assinatura, texto_aviso_cliente(resultado), resultado
            )
        except Exception:  # noqa: BLE001 - aviso nunca muda o resultado
            logger.exception(
                "Auto Like 720: falha ao avisar cliente sub=%s",
                resultado.subscription_id,
            )

    async def _avisa_dono(self, resultado: Resultado720) -> None:
        if self._notify_owner is None:
            return
        try:
            await self._notify_owner(texto_aviso_dono(resultado), resultado)
        except Exception:  # noqa: BLE001
            logger.exception("Auto Like 720: falha ao avisar o dono")


# ── estatísticas / histórico ──────────────────────────────────────────

_ROTULO_STATUS = {
    STATUS_ENTREGUE: "entregue",
    STATUS_PARCIAL: "parcial",
    STATUS_FALHA: "não entregue",
    STATUS_ANALISE: "em análise",
    STATUS_NAO_CONFIGURADO: "indisponível",
    STATUS_PROCESSANDO: "processando",
}


def montar_resumo(
    assinatura: dict[str, Any],
    tentativas: list[dict[str, Any]],
    *,
    agora: datetime | None = None,
) -> dict[str, Any]:
    """Resumo puro da assinatura a partir das tentativas (Meus envios)."""
    agora_brt = _em_brt(agora or datetime.now(TZ_BRT))
    days_total = int(assinatura.get("days_total") or 0)
    sends_done = int(assinatura.get("sends_done") or 0)
    dias_restantes = max(0, days_total - sends_done)
    ordenadas = sorted(
        tentativas, key=lambda t: str(t.get("data_brt") or ""), reverse=True
    )
    historico = [
        {
            "data_brt": str(t.get("data_brt")),
            "status": str(t.get("status")),
            "nick": t.get("nick"),
            "antes": t.get("scarpe_antes"),
            "scarpe_entrou": t.get("scarpe_entrou"),
            "ffl_entrou": t.get("ffl_entrou"),
            "total": t.get("total_entrou"),
            "depois": (
                t.get("ffl_depois")
                if t.get("ffl_depois") is not None
                else t.get("scarpe_depois")
            ),
            "dia_descontado": bool(t.get("dia_descontado")),
        }
        for t in ordenadas
    ]
    proximo: datetime | None = None
    if dias_restantes > 0 and str(assinatura.get("status") or "active") == "active":
        next_send_at = _inteiro(assinatura.get("next_send_at"))
        if next_send_at:
            proximo = datetime.fromtimestamp(next_send_at, TZ_BRT)
        elif historico and historico[0]["data_brt"] >= agora_brt.date().isoformat():
            proximo = rodada_do_dia_720(agora_brt.date() + timedelta(days=1))
        else:
            # Sem next_send_at persistido (degenerado): próxima janela fixa
            # de 06:10. Se a de hoje já passou, amanhã — sem catch-up.
            hoje = rodada_do_dia_720(agora_brt.date())
            proximo = (
                hoje if agora_brt < hoje
                else rodada_do_dia_720(agora_brt.date() + timedelta(days=1))
            )
    return {
        "subscription_id": int(assinatura["id"]),
        "game_id": str(assinatura["game_id"]),
        "nick": next((h["nick"] for h in historico if h["nick"]), None),
        "dias_total": days_total,
        "dias_feitos": sends_done,
        "dias_restantes": dias_restantes,
        "status_assinatura": str(assinatura.get("status") or "active"),
        "proximo_envio": proximo,
        "total_likes_confirmados": sum(
            int(h["total"] or 0) for h in historico
        ),
        "historico": historico,
    }


async def resumo_assinatura(
    conn: Any,
    assinatura: dict[str, Any],
    *,
    agora: datetime | None = None,
) -> dict[str, Any]:
    tentativas = await listar_tentativas(conn, int(assinatura["id"]))
    return montar_resumo(assinatura, tentativas, agora=agora)


def texto_resumo(
    resumo: dict[str, Any], *, pagina: int = 0, por_pagina: int = 7
) -> str:
    """Texto puro paginável do resumo (sem nome de provedor)."""
    historico = resumo.get("historico") or []
    por_pagina = max(1, int(por_pagina))
    total_paginas = max(1, (len(historico) + por_pagina - 1) // por_pagina)
    pagina = min(max(0, int(pagina)), total_paginas - 1)
    linhas = ["<b>AUTO LIKE 720 — MEUS ENVIOS</b>", "━━━━━━━━━━━━━━━━━━━━"]
    if resumo.get("nick"):
        linhas.append(f"Nick: <b>{html.escape(str(resumo['nick']))}</b>")
    linhas.append(f"ID: <code>{html.escape(str(resumo['game_id']))}</code>")
    linhas.append(
        f"Dias entregues: <b>{resumo['dias_feitos']} de "
        f"{resumo['dias_total']}</b>"
    )
    linhas.append(f"Dias restantes: <b>{resumo['dias_restantes']}</b>")
    proximo = resumo.get("proximo_envio")
    if proximo is not None:
        linhas.append(
            "Próximo envio: <b>"
            + _em_brt(proximo).strftime("%d/%m/%Y às %H:%M")
            + " (horário de Brasília)</b>"
        )
    else:
        linhas.append("Próximo envio: <b>plano concluído</b>")
    if resumo.get("total_likes_confirmados"):
        linhas.append(
            "Likes confirmados no plano: <b>+"
            + _fmt(int(resumo["total_likes_confirmados"]))
            + "</b>"
        )
    linhas.append("")
    linhas.append("<b>Histórico</b>")
    if not historico:
        linhas.append("Nenhum envio ainda. O primeiro é às 06:10 "
                      "(horário de Brasília).")
    for item in historico[pagina * por_pagina:(pagina + 1) * por_pagina]:
        dia = date.fromisoformat(item["data_brt"]).strftime("%d/%m/%Y")
        rotulo = _ROTULO_STATUS.get(item["status"], item["status"])
        partes = [f"{dia} — {rotulo}"]
        if item.get("scarpe_entrou") is not None:
            partes.append(f"primeira etapa +{_fmt(int(item['scarpe_entrou']))}")
        if item.get("ffl_entrou") is not None:
            partes.append(f"segunda etapa +{_fmt(int(item['ffl_entrou']))}")
        if item.get("total") is not None:
            partes.append(f"+{_fmt(int(item['total']))} likes")
        if item.get("antes") is not None and item.get("depois") is not None:
            partes.append(
                f"antes {_fmt(int(item['antes']))}, "
                f"depois {_fmt(int(item['depois']))}"
            )
        if not item.get("dia_descontado") and item["status"] not in (
            STATUS_ENTREGUE, STATUS_PARCIAL
        ):
            partes.append("dia não descontado")
        linhas.append(" · ".join(partes))
    if total_paginas > 1:
        linhas.append("")
        linhas.append(f"Página {pagina + 1} de {total_paginas}")
    return "\n".join(linhas)
