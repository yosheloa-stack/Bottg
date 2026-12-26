"""Auto Like 2220 do Bottg: Reserva (220) + userbot 2.000 via kasane, SEM gate.

Desenho fechado (Yosh, 2026-12-15; gate 200 em 2026-12-20; gate REMOVIDO
em 2026-12-26: "mesmo se der falha lá no duzentos e vinte continua pro
de dois mil, e pronto"):
- Assinatura reusa ``ffhub_autolike_subscriptions`` com
  ``provider='reserva2220'`` (days_total/sends_done/status/user_id/game_id/
  notify_*; ``next_send_at`` sempre na rodada das 13:01 BRT). A única tabela
  nova é ``autolike2220_attempts`` com UNIQUE(subscription_id, data_brt):
  uma tentativa por assinatura por dia, sem retry no mesmo dia.
- Rodada diária às 13:01 BRT, serial, um ID por vez, com catch-up no mesmo
  dia (boot às 15:00 roda a rodada de hoje; nunca remarcar para 04:10 —
  04:10 é a janela dos outros Auto Likes, não desta).
- Cooldown 24h do bot dos 2.000 (Yosh, 2026-12-20): o próximo envio
  automático de um ID nunca sai antes de 24h + 2 min de margem depois da
  última etapa 2.000 entregue pra esse ID (horário real gravado em
  ``autolike2220_cooldown``, por game_id). ID segurado não trava a fila:
  quem está fora do cooldown dispara 13:01 normal e o segurado dispara
  no horário dele, ainda no mesmo dia, sem desconto pelo adiamento.
- SEM gate (Yosh, 2026-12-26): a segunda etapa (userbot 2.000) sai
  SEMPRE, no mesmo envio, mesmo se a Reserva falhar, entregar < 200,
  der +0, erro, timeout/incerto ou vier sem contador confiável. A
  falha da primeira etapa fica registrada e alerta o dono; o cliente
  vê só o total medido, sem etapa/provedor.
- Dia desconta com a etapa 2.000 entregue em qualquer quantidade
  confirmada (> 0), com ou sem a Reserva. Os dois falharam (2.000 com
  falha provada 0/não configurado): dia NÃO desconta. Primeira
  sozinha (segunda falha provada com 0) também NÃO desconta e alerta o
  dono. Segunda etapa incerta NÃO desconta até resolver (``analise``).
- Restart no meio: tentativa ``processando`` vira ``analise`` no boot
  (``recuperar_processando``), nunca re-dispara.

Quem desconta o dia: o orquestrador decide e grava ``dia_descontado=1`` na
tentativa (livro-razão). Se ``aplicar_dia`` for injetado, ele é chamado uma
única vez para aplicar sends_done+1/next_send_at na assinatura e pode
devolver os dias restantes; sem ele, o coordenador aplica a partir de
``resultado.dia_descontado``. ``aplicar_dia`` precisa ser idempotente por
(subscription_id, data_brt).

Texto para o cliente nunca nomeia provedor: "primeira etapa"/"segunda
etapa" e só números reais medidos (linha sem número é omitida, nunca
inventada).
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TZ_BRT = ZoneInfo("America/Sao_Paulo")
PROVIDER = "reserva2220"
RODADA_HORA = 13
RODADA_MINUTO = 1
GATE_PRIMEIRA_ETAPA = 200
META_SEGUNDA_ETAPA = 2000
# Cooldown da etapa 2.000: 24h + margem de segurança de 2 minutos.
COOLDOWN_SEGUNDOS = 24 * 60 * 60
COOLDOWN_MARGEM_SEGUNDOS = 2 * 60

# Status da tentativa / do resultado do dia.
STATUS_PROCESSANDO = "processando"
STATUS_ENTREGUE = "entregue"
STATUS_PARCIAL = "parcial"
STATUS_GATE_FALHOU = "gate_falhou"
STATUS_FALHA = "falha"
STATUS_ANALISE = "analise"
STATUS_NAO_CONFIGURADO = "nao_configurado"
STATUS_JA_EXECUTADO = "ja_executado"
STATUS_SEM_DIAS = "sem_dias"
# Segurado pelo cooldown 24h: sem tentativa, sem desconto, sem aviso;
# o watcher não fecha o dia e tenta de novo no próximo poll.
STATUS_COOLDOWN = "cooldown"
# Assinatura removida/cancelada/concluída na hora de disparar: idem.
STATUS_INATIVA = "inativa"

# ── horário da rodada (funções puras) ─────────────────────────────────
# A rodada do 2220 é 13:01 BRT com catch-up no mesmo dia. Isto é separado
# da janela das 04:10 dos outros Auto Likes: boot depois das 13:01 executa
# a rodada de hoje na hora (se ainda não executou), não espera amanhã e
# nunca cai para 04:10.


def _em_brt(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=TZ_BRT)
    return now.astimezone(TZ_BRT)


def data_brt(now: datetime) -> date:
    """Data do dia em Brasília para um instante qualquer."""
    return _em_brt(now).date()


def rodada_do_dia(dia: date) -> datetime:
    """Instante da rodada (13:01 BRT) de um dia."""
    return datetime.combine(dia, time(RODADA_HORA, RODADA_MINUTO), TZ_BRT)


def proxima_rodada_2220(now: datetime) -> datetime:
    """Próxima rodada futura: hoje 13:01 se ainda não passou, senão amanhã.

    Atenção: depois das 13:01 isto devolve AMANHÃ. Quem agenda precisa
    checar ``devida_hoje`` primeiro — se a rodada de hoje ainda não rodou,
    ela é devida agora (catch-up), não amanhã.
    """
    agora = _em_brt(now)
    hoje = rodada_do_dia(agora.date())
    if agora < hoje:
        return hoje
    return rodada_do_dia(agora.date() + timedelta(days=1))


def devida_hoje(
    now: datetime,
    *,
    ultima_data_executada: date | str | None = None,
    nao_antes_de: datetime | None = None,
) -> bool:
    """True se a rodada de hoje já venceu (13:01) e ainda não executou.

    ``ultima_data_executada``: data_brt da última tentativa (ou None).
    ``nao_antes_de``: elegibilidade da assinatura (ex.: compra feita depois
    das 13:01 só entra na rodada de amanhã — o coordenador passa o
    ``next_send_at`` inicial aqui ou filtra por ele antes).
    """
    agora = _em_brt(now)
    if agora < rodada_do_dia(agora.date()):
        return False
    if ultima_data_executada is not None:
        ultima = (
            ultima_data_executada
            if isinstance(ultima_data_executada, date)
            else date.fromisoformat(str(ultima_data_executada))
        )
        if ultima >= agora.date():
            return False
    if nao_antes_de is not None and _em_brt(nao_antes_de) > agora:
        return False
    return True


def chave_idempotencia_2220(subscription_id: int, dia: date | str) -> str:
    """Chave determinística do dia: mesma assinatura+data, mesma chave."""
    dia_str = dia.isoformat() if isinstance(dia, date) else str(dia)
    return f"bottg2220:{int(subscription_id)}:{dia_str}"


# ── disponibilidade (compra indisponível sem cobrar) ──────────────────


@dataclass(frozen=True)
class Disponibilidade:
    disponivel: bool
    motivo_cliente: str | None = None
    motivo_dono: str | None = None


def _configurado(valor: Any) -> bool:
    if isinstance(valor, bool):
        return valor
    return bool(getattr(valor, "configured", False))


def disponibilidade_2220(reserva: Any, userbot: Any = None) -> Disponibilidade:
    """2220 só depende da kasane (KASANE_URL/BOTTG_SERVICE_KEY).

    As duas etapas (Reserva e userbot 2.000/FFD VIP) saem pela
    kasane com a mesma service key; sessão do userbot fica lá, nunca no
    Bottg. Aceita bool ou objeto com ``.configured``. Sem a service key
    a compra fica indisponível e nada é cobrado; se a kasane responder
    nao_configurado (reserva ou userbot2000) na hora do envio, o dia
    fecha indisponível sem desconto e o dono é alertado — nunca vende
    nem entrega sem o userbot configurado de verdade na kasane.
    """
    if _configurado(reserva) and (userbot is None or _configurado(userbot)):
        return Disponibilidade(disponivel=True)
    return Disponibilidade(
        disponivel=False,
        motivo_cliente="O Auto Like 2220 está indisponível no momento.",
        motivo_dono=(
            "Auto Like 2220 sem configurar: kasane "
            "(KASANE_URL/BOTTG_SERVICE_KEY)"
        ),
    )


# ── schema e CRUD das tentativas ──────────────────────────────────────
# A conexão é a do Database (aiosqlite, row_factory=Row). O coordenador
# chama ensure_schema(conn) no connect e recuperar_processando(conn) logo
# depois, antes de qualquer rodada.

SCHEMA_2220 = """
CREATE TABLE IF NOT EXISTS autolike2220_attempts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id     INTEGER NOT NULL,
    data_brt            TEXT NOT NULL,
    game_id             TEXT NOT NULL,
    user_id             INTEGER,
    status              TEXT NOT NULL DEFAULT 'processando',
    etapa               TEXT NOT NULL DEFAULT 'reserva',
    chave_idempotencia  TEXT NOT NULL,
    nick                TEXT,
    reserva_antes       INTEGER,
    reserva_depois      INTEGER,
    reserva_entrou      INTEGER,
    reserva_status      TEXT,
    reserva_erro        TEXT,
    scarpe_antes        INTEGER,
    scarpe_depois       INTEGER,
    scarpe_entrou       INTEGER,
    scarpe_status       TEXT,
    scarpe_erro         TEXT,
    total_entrou        INTEGER,
    dia_descontado      INTEGER NOT NULL DEFAULT 0,
    motivo              TEXT,
    criado_em           INTEGER NOT NULL,
    atualizado_em       INTEGER NOT NULL,
    concluido_em        INTEGER,
    UNIQUE(subscription_id, data_brt)
);
CREATE INDEX IF NOT EXISTS idx_autolike2220_attempts_status
ON autolike2220_attempts(status, data_brt);
CREATE INDEX IF NOT EXISTS idx_autolike2220_attempts_sub
ON autolike2220_attempts(subscription_id, data_brt);
CREATE TABLE IF NOT EXISTS autolike2220_cooldown (
    game_id              TEXT PRIMARY KEY,
    subscription_id      INTEGER,
    ultima_etapa2000_em  INTEGER NOT NULL,
    nao_antes_de         INTEGER NOT NULL,
    atualizado_em        INTEGER NOT NULL
);
"""

_COLUNAS_ATUALIZAVEIS = {
    "status", "etapa", "nick",
    "reserva_antes", "reserva_depois", "reserva_entrou",
    "reserva_status", "reserva_erro",
    "scarpe_antes", "scarpe_depois", "scarpe_entrou",
    "scarpe_status", "scarpe_erro",
    "total_entrou", "dia_descontado", "motivo", "concluido_em",
}


def _linha_para_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {chave: row[chave] for chave in row.keys()}


def nao_antes_de_ts(etapa2000_entregue_em: int) -> int:
    """Cooldown: última etapa 2.000 entregue + 24h + 2 min de margem."""
    return (
        int(etapa2000_entregue_em)
        + COOLDOWN_SEGUNDOS
        + COOLDOWN_MARGEM_SEGUNDOS
    )


async def registrar_cooldown(
    conn: Any,
    *,
    game_id: str,
    subscription_id: int | None,
    etapa2000_entregue_em: int,
) -> int:
    """Grava a entrega da etapa 2.000 do ID (só avança, nunca volta)."""
    entregue = int(etapa2000_entregue_em)
    nao_antes = nao_antes_de_ts(entregue)
    await conn.execute(
        """
        INSERT INTO autolike2220_cooldown
            (game_id, subscription_id, ultima_etapa2000_em,
             nao_antes_de, atualizado_em)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(game_id) DO UPDATE SET
            subscription_id = excluded.subscription_id,
            ultima_etapa2000_em = excluded.ultima_etapa2000_em,
            nao_antes_de = excluded.nao_antes_de,
            atualizado_em = excluded.atualizado_em
        WHERE excluded.ultima_etapa2000_em
              > autolike2220_cooldown.ultima_etapa2000_em
        """,
        (str(game_id), subscription_id, entregue, nao_antes, entregue),
    )
    await conn.commit()
    logger.info(
        "COOLDOWN2220_REGISTRADO game=%s sub=%s etapa2000_em=%s "
        "nao_antes_de=%s",
        game_id, subscription_id,
        datetime.fromtimestamp(entregue, TZ_BRT).strftime(
            "%Y-%m-%d %H:%M:%S BRT"
        ),
        datetime.fromtimestamp(nao_antes, TZ_BRT).strftime(
            "%Y-%m-%d %H:%M:%S BRT"
        ),
    )
    return nao_antes


async def obter_cooldown(conn: Any, game_id: str) -> dict[str, Any] | None:
    """Cooldown gravado do ID, ou None (sem entrega / tabela ausente)."""
    try:
        async with conn.execute(
            "SELECT * FROM autolike2220_cooldown WHERE game_id = ?",
            (str(game_id),),
        ) as cursor:
            return _linha_para_dict(await cursor.fetchone())
    except sqlite3.OperationalError:
        return None


async def sincronizar_cooldown(conn: Any) -> list[dict[str, Any]]:
    """Boot: semeia o cooldown das entregas já gravadas e segura a fila.

    Última tentativa com etapa 2.000 entregue e dia descontado de cada
    ID vira cooldown (horário real = concluido_em gravado). Assinatura
    ativa do 2220 com next_send_at antes do nao_antes_de é empurrada
    pra ele — é assim que quem recebeu os 2.000 hoje à tarde (reenvio
    20/12) não dispara amanhã 13:01, e sim no mesmo horário + margem.
    Concluída/cancelada/removida nunca é tocada. Devolve os segurados.
    """
    await conn.execute(
        """
        INSERT INTO autolike2220_cooldown
            (game_id, subscription_id, ultima_etapa2000_em,
             nao_antes_de, atualizado_em)
        SELECT a.game_id, a.subscription_id, a.concluido_em,
               a.concluido_em + ?, a.concluido_em
        FROM autolike2220_attempts a
        WHERE a.scarpe_entrou > 0 AND a.dia_descontado = 1
          AND a.concluido_em IS NOT NULL
          AND a.concluido_em = (
              SELECT MAX(b.concluido_em) FROM autolike2220_attempts b
              WHERE b.game_id = a.game_id AND b.scarpe_entrou > 0
                AND b.dia_descontado = 1 AND b.concluido_em IS NOT NULL
          )
        ON CONFLICT(game_id) DO UPDATE SET
            subscription_id = excluded.subscription_id,
            ultima_etapa2000_em = excluded.ultima_etapa2000_em,
            nao_antes_de = excluded.nao_antes_de,
            atualizado_em = excluded.atualizado_em
        WHERE excluded.ultima_etapa2000_em
              > autolike2220_cooldown.ultima_etapa2000_em
        """,
        (COOLDOWN_SEGUNDOS + COOLDOWN_MARGEM_SEGUNDOS,),
    )
    await conn.commit()
    async with conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'ffhub_autolike_subscriptions'"
    ) as cursor:
        if await cursor.fetchone() is None:
            return []
    async with conn.execute(
        """
        SELECT s.id AS subscription_id, s.game_id, s.next_send_at,
               c.ultima_etapa2000_em, c.nao_antes_de
        FROM ffhub_autolike_subscriptions s
        JOIN autolike2220_cooldown c ON c.game_id = s.game_id
        WHERE s.provider = ? AND s.status = 'active'
          AND s.sends_done < s.days_total AND s.next_send_at > 0
          AND c.nao_antes_de > s.next_send_at
        ORDER BY c.nao_antes_de ASC, s.id ASC
        """,
        (PROVIDER,),
    ) as cursor:
        candidatos = [
            _linha_para_dict(row) for row in await cursor.fetchall()
        ]
    # Só empurra quem já está agendado pra um dia DEPOIS da entrega.
    # next_send_at ainda no dia da entrega = aplicar_dia falhou e o
    # watcher precisa reconciliar o dia de hoje primeiro (o finish da
    # reconciliação já agenda respeitando o cooldown).
    segurados = [
        c for c in candidatos
        if datetime.fromtimestamp(int(c["next_send_at"]), TZ_BRT).date()
        > datetime.fromtimestamp(
            int(c["ultima_etapa2000_em"]), TZ_BRT
        ).date()
    ]
    for segurado in segurados:
        await conn.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET next_send_at = ? WHERE id = ? AND status = 'active' "
            "AND next_send_at < ?",
            (
                int(segurado["nao_antes_de"]),
                int(segurado["subscription_id"]),
                int(segurado["nao_antes_de"]),
            ),
        )
        logger.info(
            "COOLDOWN2220_SEGURADO sub=%s game=%s etapa2000_em=%s "
            "nao_antes_de=%s (era next_send_at=%s)",
            segurado["subscription_id"], segurado["game_id"],
            datetime.fromtimestamp(
                int(segurado["ultima_etapa2000_em"]), TZ_BRT
            ).strftime("%Y-%m-%d %H:%M:%S BRT"),
            datetime.fromtimestamp(
                int(segurado["nao_antes_de"]), TZ_BRT
            ).strftime("%Y-%m-%d %H:%M:%S BRT"),
            datetime.fromtimestamp(
                int(segurado["next_send_at"]), TZ_BRT
            ).strftime("%Y-%m-%d %H:%M:%S BRT"),
        )
    if segurados:
        await conn.commit()
    return segurados


async def ensure_schema(conn: Any) -> list[dict[str, Any]]:
    """Cria as tabelas do 2220 e sincroniza o cooldown. Chamar no connect.

    Devolve as assinaturas seguradas pelo cooldown neste boot.
    """
    await conn.executescript(SCHEMA_2220)
    await conn.commit()
    return await sincronizar_cooldown(conn)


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
    """Reserva o dia (status processando). None = dia já tinha tentativa.

    O UNIQUE(subscription_id, data_brt) é a trava: toque duplo, scheduler
    duplicado e restart nunca criam uma segunda tentativa no mesmo dia.
    """
    dia = data_brt.isoformat() if isinstance(data_brt, date) else str(data_brt)
    cursor = await conn.execute(
        """
        INSERT OR IGNORE INTO autolike2220_attempts
            (subscription_id, data_brt, game_id, user_id, status, etapa,
             chave_idempotencia, criado_em, atualizado_em)
        VALUES (?, ?, ?, ?, 'processando', 'reserva', ?, ?, ?)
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
        "SELECT * FROM autolike2220_attempts "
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
        f"UPDATE autolike2220_attempts SET {sets}, atualizado_em = ? "
        "WHERE id = ?",
        (*itens.values(), int(agora_ts), int(tentativa_id)),
    )
    await conn.commit()


async def listar_tentativas(
    conn: Any, subscription_id: int, *, limite: int = 90
) -> list[dict[str, Any]]:
    """Histórico da assinatura, dia mais recente primeiro."""
    async with conn.execute(
        "SELECT * FROM autolike2220_attempts WHERE subscription_id = ? "
        "ORDER BY data_brt DESC LIMIT ?",
        (int(subscription_id), max(1, int(limite))),
    ) as cursor:
        return [_linha_para_dict(row) for row in await cursor.fetchall()]


async def recuperar_processando(
    conn: Any, *, agora_ts: int
) -> list[dict[str, Any]]:
    """Boot: tentativa interrompida vira analise, nunca re-dispara.

    Devolve as tentativas afetadas para o coordenador alertar o dono.
    O dia não foi descontado nelas; resolver é manual (conferir o perfil e
    decidir), porque a etapa interrompida pode ter entregue.
    """
    async with conn.execute(
        "SELECT * FROM autolike2220_attempts WHERE status = 'processando'"
    ) as cursor:
        afetadas = [_linha_para_dict(row) for row in await cursor.fetchall()]
    if afetadas:
        await conn.execute(
            """
            UPDATE autolike2220_attempts
            SET status = 'analise',
                motivo = 'interrompido_restart',
                atualizado_em = ?
            WHERE status = 'processando'
            """,
            (int(agora_ts),),
        )
        await conn.commit()
        logger.warning(
            "Auto Like 2220: %s tentativa(s) interrompida(s) -> analise",
            len(afetadas),
        )
    return afetadas


# ── resultado estruturado do dia ──────────────────────────────────────


@dataclass
class Resultado2220:
    status: str
    subscription_id: int
    data_brt: str
    game_id: str
    nick: str | None = None
    antes: int | None = None
    reserva_entrou: int | None = None
    scarpe_entrou: int | None = None
    total: int | None = None
    depois: int | None = None
    dias_restantes: int | None = None
    dia_descontado: bool = False
    motivo: str | None = None
    tentativa_id: int | None = None
    ja_existia: bool = False
    contratado_em: int | None = None
    dias_contratados: int | None = None
    dias_descontados: int | None = None
    reenviado: bool = False
    comprovante_enviado: bool = False
    etapa2000_entregue_em: int | None = None
    cooldown_ate: int | None = None
    proximo_envio_em: int | None = None

    @property
    def userbot_entrou(self) -> int | None:
        """Segunda etapa (userbot 2.000); coluna histórica scarpe_entrou."""
        return self.scarpe_entrou

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "subscription_id": self.subscription_id,
            "data_brt": self.data_brt,
            "game_id": self.game_id,
            "nick": self.nick,
            "antes": self.antes,
            "reserva_entrou": self.reserva_entrou,
            "scarpe_entrou": self.scarpe_entrou,
            "userbot_entrou": self.scarpe_entrou,
            "segunda_etapa": self.scarpe_entrou,
            "total": self.total,
            "depois": self.depois,
            "dias_restantes": self.dias_restantes,
            "dia_descontado": self.dia_descontado,
            "motivo": self.motivo,
            "tentativa_id": self.tentativa_id,
            "ja_existia": self.ja_existia,
            "reenviado": self.reenviado,
            "comprovante_enviado": self.comprovante_enviado,
            "etapa2000_entregue_em": self.etapa2000_entregue_em,
            "cooldown_ate": self.cooldown_ate,
            "proximo_envio_em": self.proximo_envio_em,
        }


def _fmt(valor: int | None) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _linhas_numeros(resultado: Resultado2220) -> list[str]:
    linhas = []
    linhas.append(f"ID: <code>{html.escape(str(resultado.game_id))}</code>")
    if resultado.antes is not None:
        linhas.append(f"Likes antes: <b>{_fmt(resultado.antes)}</b>")
    if resultado.total is not None:
        linhas.append(f"Total de hoje: <b>+{_fmt(resultado.total)}</b>")
    if resultado.depois is not None:
        linhas.append(f"Likes depois: <b>{_fmt(resultado.depois)}</b>")
    return linhas


def _texto_proximo_envio(resultado: Resultado2220) -> str:
    """'amanhã às HH:MM' com a hora real (cooldown pode passar das 13:01)."""
    if not resultado.proximo_envio_em:
        return "amanhã às 13:01"
    proximo = datetime.fromtimestamp(
        int(resultado.proximo_envio_em), TZ_BRT
    )
    try:
        amanha = date.fromisoformat(resultado.data_brt) + timedelta(days=1)
    except ValueError:
        amanha = None
    if amanha is not None and proximo.date() == amanha:
        return f"amanhã às {proximo.strftime('%H:%M')}"
    return (
        f"em {proximo.strftime('%d/%m')} às {proximo.strftime('%H:%M')}"
    )


def texto_aviso_cliente(resultado: Resultado2220) -> str:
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

    if resultado.reenviado and resultado.status in (
        STATUS_ENTREGUE, STATUS_PARCIAL
    ):
        from app.premium import emoji_premium as e
        from app.premium import titulo_letras

        nick = str(resultado.nick or "").strip()
        linhas = [f"{e('autolike')} <b>Auto Like 2220 — reenviado hoje</b>"]
        linhas.append(
            "Seu envio de hoje foi <b>reenviado e completado</b>."
        )
        if nick and nick.lower() != "jogador":
            linhas.append(f"{e('conta')} Nick: <b>{html.escape(nick)}</b>")
        linhas.append(
            f"{e('conta')} ID: <code>{html.escape(str(resultado.game_id))}</code>"
        )
        linhas.append(f"{e('presente')} Plano: <b>2.220 likes/dia</b>")
        if resultado.antes is not None:
            linhas.append(f"{e('likes')} Antes: <b>{_fmt(resultado.antes)}</b>")
        if resultado.depois is not None:
            linhas.append(
                f"{e('likes')} Depois: <b>{_fmt(resultado.depois)}</b>"
            )
        linhas.append(
            f"{e('presente')} Total recebido hoje: "
            f"<b>+{_fmt(resultado.total or 0)}</b>"
        )
        linhas.append(
            f"{e('historico')} <b>1 dia descontado</b> do seu plano."
        )
        if resultado.dias_restantes is not None:
            linhas.append(
                f"{e('historico')} Dias restantes: "
                f"<b>{resultado.dias_restantes}</b>"
            )
        if resultado.dias_restantes:
            linhas += [
                "",
                "<blockquote expandable>"
                f"{e('historico')} Próximo envio automático "
                f"{_texto_proximo_envio(resultado)}"
                "</blockquote>",
            ]
        linhas.append(titulo_letras("AURORA"))
        return "\n".join(linhas)
    if resultado.reenviado and resultado.status in (
        STATUS_FALHA, STATUS_GATE_FALHOU, STATUS_NAO_CONFIGURADO
    ):
        return monta(
            "AUTO LIKE 2220 — REENVIO DE HOJE NÃO COMPLETOU",
            "Tentamos completar o envio de hoje, mas ele não foi "
            "entregue por completo. Nossa equipe já foi avisada.",
            "Seu dia <b>não foi descontado</b>.",
        )
    if resultado.status == STATUS_ENTREGUE:
        from app.premium import emoji_premium as e
        from app.premium import titulo_letras

        nick = str(resultado.nick or "").strip()
        total_hoje = resultado.total or 0
        linhas = [f"{e('autolike')} <b>Auto Like ativo</b>"]
        if nick and nick.lower() != "jogador":
            linhas.append(f"{e('conta')} Nick: <b>{html.escape(nick)}</b>")
        linhas.append(
            f"{e('conta')} ID: <code>{html.escape(str(resultado.game_id))}</code>"
        )
        linhas.append(f"{e('presente')} Plano: <b>2.220 likes/dia</b>")
        if resultado.antes is not None:
            linhas.append(f"{e('likes')} Antes: <b>{_fmt(resultado.antes)}</b>")
        if resultado.depois is not None:
            linhas.append(
                f"{e('likes')} Depois: <b>{_fmt(resultado.depois)}</b>"
            )
        linhas.append(
            f"{e('presente')} Total recebido hoje: <b>+{_fmt(total_hoje)}</b>"
        )
        if resultado.dias_restantes is not None:
            linhas.append(
                f"{e('historico')} Dias restantes: "
                f"<b>{resultado.dias_restantes}</b>"
            )
        linhas += [
            "",
            "<blockquote expandable>"
            f"{e('historico')} Próximo envio automático "
                f"{_texto_proximo_envio(resultado)}"
            "</blockquote>",
            titulo_letras("AURORA"),
        ]
        return "\n".join(linhas)
    if resultado.status == STATUS_PARCIAL:
        return monta(
            "AUTO LIKE 2220 — ENVIO DO DIA PARCIAL",
            "O envio de hoje entregou menos que os 2.220 likes. "
            "O dia foi descontado pela entrega confirmada acima.",
            f"Próximo envio automático {_texto_proximo_envio(resultado)}."
            if resultado.dias_restantes else None,
        )
    if resultado.status == STATUS_GATE_FALHOU:
        return monta(
            "AUTO LIKE 2220 — ENVIO DE HOJE NÃO COMPLETOU",
            "O envio de hoje não completou os 2.220 likes.",
            "Seu dia <b>não foi descontado</b>. A próxima tentativa é "
            "amanhã às 13:01 (horário de Brasília).",
        )
    if resultado.status == STATUS_ANALISE:
        return monta(
            "AUTO LIKE 2220 — ENVIO DE HOJE EM ANÁLISE",
            "O envio de hoje não foi confirmado por completo e ficou em "
            "análise para conferência.",
            "Seu dia <b>não foi descontado</b> enquanto a análise não "
            "termina. Você será avisado aqui.",
        )
    if resultado.status == STATUS_SEM_DIAS:
        return monta(
            "AUTO LIKE 2220 — PLANO CONCLUÍDO",
            "Todos os dias do seu plano já foram entregues.",
        )
    # falha / nao_configurado / qualquer outro: genérico, sem detalhe interno.
    if resultado.reserva_entrou:
        detalhe = (
            "O envio de hoje não foi entregue por completo. "
            "Nossa equipe já foi avisada."
        )
    else:
        detalhe = "Não foi possível fazer o envio de hoje."
    return monta(
        "AUTO LIKE 2220 — ENVIO DE HOJE NÃO FEITO",
        detalhe,
        "Seu dia <b>não foi descontado</b>. A próxima tentativa é amanhã "
        "às 13:01 (horário de Brasília).",
    )


def _motivo_claro(motivo: str | None) -> str | None:
    """Motivo técnico vira português claro no aviso do dono (Yosh 19/12)."""
    if not motivo:
        return None
    texto = str(motivo)
    parcial = re.fullmatch(r"parcial_(\d+)_de_(\d+)", texto)
    if parcial:
        return (
            f"Entrega parcial: entraram {_fmt(int(parcial.group(1)))} "
            f"de {_fmt(int(parcial.group(2)))} na segunda parte"
        )
    gate = re.fullmatch(r"(?:gate|reserva)_(\d+)_menor_que_(\d+)", texto)
    if gate:
        return (
            f"Primeira parte entregou {_fmt(int(gate.group(1)))}, "
            f"abaixo dos {_fmt(int(gate.group(2)))} (sem gate: etapa 2.000 saiu mesmo assim)"
        )
    conhecidos = {
        "sem_dias_restantes": "Plano sem dias restantes",
        "sem_contador_confiavel": "Sem contador de likes confiável pra medir",
        "reserva_nao_configurada": "Primeira parte não configurada",
        "reserva_incerta": "Primeira parte sem confirmação (incerto)",
        "reserva_falhou": "Primeira parte falhou",
        "segunda_etapa_nao_configurada": "Segunda parte não configurada",
        "segunda_etapa_incerta": "Segunda parte sem confirmação (incerto)",
        "segunda_etapa_zero": "Segunda parte entregou zero",
        "interrompido_restart": "Envio interrompido por reinício do bot",
        "aplicar_dia_falhou": "Falha ao aplicar o desconto do dia",
    }
    if texto in conhecidos:
        return conhecidos[texto]
    return texto.replace("_", " ")


def texto_aviso_dono(resultado: Resultado2220) -> str:
    """Aviso interno: um item por linha, com contratado/dias (Yosh 19/12)."""
    linhas = [
        "<b>Auto Like 2220 — reenvio de hoje (gate 200)</b>"
        if resultado.reenviado
        else "<b>Auto Like 2220 precisa de atenção</b>",
        f"Status: <b>{html.escape(_ROTULO_STATUS.get(resultado.status, resultado.status))}</b>",
        f"Assinatura: <code>{resultado.subscription_id}</code>",
        f"Dia do envio: <b>{html.escape(resultado.data_brt)}</b>",
        f"ID: <code>{html.escape(str(resultado.game_id))}</code>",
    ]
    if resultado.nick:
        linhas.append(f"Nick: <b>{html.escape(str(resultado.nick))}</b>")
    if resultado.antes is not None:
        linhas.append(f"Antes: <b>{_fmt(resultado.antes)}</b>")
    if resultado.reserva_entrou is not None:
        linhas.append(f"Reserva: <b>+{_fmt(resultado.reserva_entrou)}</b>")
    if resultado.scarpe_entrou is not None:
        linhas.append(f"Userbot 2.000: <b>+{_fmt(resultado.scarpe_entrou)}</b>")
    if resultado.total is not None:
        linhas.append(f"Total: <b>+{_fmt(resultado.total)}</b>")
    if resultado.depois is not None:
        linhas.append(f"Depois: <b>{_fmt(resultado.depois)}</b>")
    linhas.append(
        "Dia descontado hoje: <b>sim</b>" if resultado.dia_descontado
        else "Dia descontado hoje: <b>não</b>"
    )
    if resultado.contratado_em:
        contratado = datetime.fromtimestamp(
            int(resultado.contratado_em), TZ_BRT
        )
        linhas.append(
            f"Contratado em: <b>{contratado.strftime('%d/%m/%Y')}</b>"
        )
    if resultado.dias_contratados is not None:
        linhas.append(
            f"Dias contratados: <b>{resultado.dias_contratados}</b>"
        )
    if resultado.dias_descontados is not None:
        linhas.append(
            f"Dias já descontados: <b>{resultado.dias_descontados}</b>"
        )
    if resultado.dias_restantes is not None:
        linhas.append(f"Dias restantes: <b>{resultado.dias_restantes}</b>")
        try:
            vencimento = date.fromisoformat(
                resultado.data_brt
            ) + timedelta(days=int(resultado.dias_restantes))
            linhas.append(
                "Vencimento estimado: "
                f"<b>{vencimento.strftime('%d/%m/%Y')}</b>"
            )
        except ValueError:
            pass
    motivo = _motivo_claro(resultado.motivo)
    if motivo:
        linhas.append(f"Motivo: <b>{html.escape(motivo)}</b>")
    return "\n".join(linhas)


# ── orquestrador ──────────────────────────────────────────────────────
# Dependências injetadas (testável com mock, sem rede):
#   reserva_fn(game_id, chave_idempotencia) -> ReservaResult | dict
#   userbot_fn(game_id, chave)             -> EtapaResult | dict (kasane userbot2000)
#   perfil_fn(game_id)                      -> dict|None (nick/likes) [opcional]
#   notify_client(assinatura, texto, resultado)
#   notify_owner(texto, resultado)
#   aplicar_dia(assinatura, resultado) -> dias_restantes|None [opcional]
#   clock() -> datetime

ReservaFn = Callable[[str, str], Awaitable[Any]]
UserbotFn = Callable[[str, str], Awaitable[Any]]
ScarpeFn = UserbotFn  # nome histórico
PerfilFn = Callable[[str], Awaitable[Any]]
NotifyClient = Callable[[dict, str, Resultado2220], Awaitable[None]]
NotifyOwner = Callable[[str, Resultado2220], Awaitable[None]]
AplicarDia = Callable[[dict, Resultado2220], Awaitable["int | None"]]


def _campo(obj: Any, nome: str, padrao: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(nome, padrao)
    return getattr(obj, nome, padrao)


def _inteiro(valor: Any) -> int | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


@dataclass
class _Etapa:
    ok: bool = False
    incerto: bool = False
    nao_configurado: bool = False
    antes: int | None = None
    depois: int | None = None
    entrou: int | None = None
    nick: str | None = None
    erro: str | None = None


def _normaliza_reserva(bruto: Any) -> _Etapa:
    return _Etapa(
        ok=bool(_campo(bruto, "ok", False)),
        incerto=bool(_campo(bruto, "incerto", False)),
        nao_configurado=bool(_campo(bruto, "nao_configurado", False)),
        antes=_inteiro(_campo(bruto, "antes")),
        depois=_inteiro(_campo(bruto, "depois")),
        entrou=_inteiro(_campo(bruto, "entrou")),
        nick=_campo(bruto, "nick") or None,
        erro=_campo(bruto, "erro") or None,
    )


def _normaliza_segunda_etapa(bruto: Any) -> _Etapa:
    """Userbot 2.000 via kasane {ok,antes,depois,entrou,nick,erro,incerto,
    nao_configurado}; aceita também o formato legado do painel local
    {ok,error,data:{likes_sent,likes_before,likes_after,player_nickname}}
    para mocks/legado não quebrarem."""
    data = _campo(bruto, "data") or {}
    if not isinstance(data, dict):
        data = {}
    entrou = _inteiro(_campo(bruto, "entrou"))
    if entrou is None:
        entrou = _inteiro(data.get("likes_sent"))
    antes = _inteiro(_campo(bruto, "antes"))
    if antes is None:
        antes = _inteiro(data.get("likes_before"))
    depois = _inteiro(_campo(bruto, "depois"))
    if depois is None:
        depois = _inteiro(data.get("likes_after"))
    return _Etapa(
        ok=bool(_campo(bruto, "ok", False)),
        incerto=bool(_campo(bruto, "incerto", False)),
        nao_configurado=bool(_campo(bruto, "nao_configurado", False)),
        antes=antes,
        depois=depois,
        entrou=entrou,
        nick=_campo(bruto, "nick") or data.get("player_nickname") or None,
        erro=_campo(bruto, "erro") or _campo(bruto, "error") or None,
    )


async def _chama_scarpe(
    fn: Any, game_id: str, qtd: int, chave: str, region: str | None = None
):
    """scarpe_fn novo recebe chave de idempotência e região detectada;
    mock antigo (2 args, sem region) continua válido."""
    import inspect

    try:
        sig = inspect.signature(fn)
        params = [
            p for p in sig.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        aceita_chave = len(params) >= 3 or any(
            p.kind == p.VAR_POSITIONAL for p in sig.parameters.values()
        )
        aceita_region = "region" in sig.parameters or any(
            p.kind == p.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        aceita_chave = True
        aceita_region = True
    kwargs = {"region": region} if aceita_region and region else {}
    if aceita_chave:
        return await fn(game_id, qtd, chave, **kwargs)
    return await fn(game_id, qtd, **kwargs)


def _aceita_region(fn: Any) -> bool:
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return "region" in params or any(
        p.kind == p.VAR_KEYWORD for p in params.values()
    )


async def _chama_reserva(fn: Any, game_id: str, chave: str, region=None):
    """reserva_fn(game_id, chave, region=...); mock sem region segue."""
    if region and _aceita_region(fn):
        return await fn(game_id, chave, region=region)
    return await fn(game_id, chave)


async def _chama_userbot(fn: Any, game_id: str, chave: str, region=None):
    """userbot_fn(game_id, chave, region=...); mock legado
    (game_id, quantidade) continua válido recebendo 2000 como segundo
    argumento posicional apenas quando a assinatura pede quantidade
    explicitamente."""
    import inspect

    try:
        params = [
            p for p in inspect.signature(fn).parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        nomes = [p.name for p in params]
    except (TypeError, ValueError):
        nomes = []
    kwargs = {"region": region} if region and _aceita_region(fn) else {}
    if any(nome in {"quantidade", "qtd", "amount"} for nome in nomes):
        return await fn(game_id, META_SEGUNDA_ETAPA, **kwargs)
    return await fn(game_id, chave, **kwargs)


def _medido_gate(reserva: _Etapa) -> int | None:
    """Likes medidos da primeira etapa, ou None sem contador confiável.

    Vale o menor entre ``entrou`` informado e o delta antes->depois:
    divergência entre os dois nunca libera a segunda etapa.
    """
    candidatos = []
    if reserva.entrou is not None:
        candidatos.append(max(0, reserva.entrou))
    if reserva.antes is not None and reserva.depois is not None:
        candidatos.append(max(0, reserva.depois - reserva.antes))
    if not candidatos:
        return None
    return min(candidatos)


class Orquestrador2220:
    """Executa o dia de uma assinatura 2220, serial, sem gate da Reserva."""

    def __init__(
        self,
        conn: Any,
        *,
        reserva_fn: ReservaFn,
        userbot_fn: UserbotFn | None = None,
        scarpe_fn: UserbotFn | None = None,
        notify_client: NotifyClient | None = None,
        notify_owner: NotifyOwner | None = None,
        aplicar_dia: AplicarDia | None = None,
        perfil_fn: PerfilFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._conn = conn
        self._reserva_fn = reserva_fn
        # scarpe_fn é o nome histórico do parâmetro; a segunda etapa do
        # 2220 é o userbot2000 da kasane, nunca Scarpe.
        self._userbot_fn = userbot_fn or scarpe_fn
        if self._userbot_fn is None:
            raise TypeError("Orquestrador2220 exige userbot_fn")
        self._notify_client = notify_client
        self._notify_owner = notify_owner
        self._aplicar_dia = aplicar_dia
        self._perfil_fn = perfil_fn
        self._clock = clock or (lambda: datetime.now(TZ_BRT))
        # Rodada serial: um ID por vez, mesmo se o coordenador disparar
        # várias assinaturas com gather.
        self._fila = asyncio.Lock()

    # ── entrada pública ───────────────────────────────────────────────
    async def executar_dia(
        self,
        assinatura: dict[str, Any],
        data_brt: date | str | None = None,
    ) -> Resultado2220:
        """Executa (ou devolve o já executado) o dia da assinatura.

        ``assinatura`` é a linha de ffhub_autolike_subscriptions com
        provider='reserva2220'. Segunda chamada no mesmo dia devolve o
        resultado gravado sem chamar nenhuma etapa e sem avisar de novo.
        """
        async with self._fila:
            return await self._executar_dia(assinatura, data_brt)

    async def executar_rodada(
        self,
        assinaturas: list[dict[str, Any]],
        data_brt: date | str | None = None,
    ) -> list[Resultado2220]:
        """Rodada serial: uma assinatura por vez, erro de uma não para as outras."""
        resultados = []
        for assinatura in assinaturas:
            try:
                resultados.append(
                    await self.executar_dia(assinatura, data_brt)
                )
            except Exception:  # noqa: BLE001 - rodada segue para o próximo ID
                logger.exception(
                    "Auto Like 2220: erro inesperado na assinatura %s",
                    assinatura.get("id"),
                )
        return resultados

    # ── núcleo ────────────────────────────────────────────────────────
    async def _executar_dia(
        self, assinatura: dict[str, Any], data_brt: date | str | None
    ) -> Resultado2220:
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
                existente, dias_restantes=dias_restantes,
                assinatura=assinatura,
            )

        # Conferência na hora de disparar: removida/cancelada/concluída
        # não recebe nem é cobrada, mesmo se entrou na fila antes.
        if str(assinatura.get("status") or "active") != "active":
            logger.info(
                "COOLDOWN2220_INATIVA sub=%s game=%s status=%s; "
                "nada enviado, nada descontado",
                sub_id, game_id, assinatura.get("status"),
            )
            return Resultado2220(
                status=STATUS_INATIVA,
                subscription_id=sub_id,
                data_brt=dia_str,
                game_id=game_id,
                dias_restantes=dias_restantes,
                motivo="assinatura_inativa",
            )

        # Cooldown 24h+2min da última etapa 2.000 entregue pro ID:
        # segurado não cria tentativa, não desconta e não avisa; o
        # watcher segue pros outros IDs e volta neste no horário.
        cooldown = await obter_cooldown(self._conn, game_id)
        if cooldown and int(cooldown["nao_antes_de"]) > int(
            agora.timestamp()
        ):
            nao_antes = int(cooldown["nao_antes_de"])
            logger.info(
                "COOLDOWN2220_SEGURADO_NA_RODADA sub=%s game=%s "
                "nao_antes_de=%s",
                sub_id, game_id,
                datetime.fromtimestamp(nao_antes, TZ_BRT).strftime(
                    "%Y-%m-%d %H:%M:%S BRT"
                ),
            )
            return Resultado2220(
                status=STATUS_COOLDOWN,
                subscription_id=sub_id,
                data_brt=dia_str,
                game_id=game_id,
                dias_restantes=dias_restantes,
                motivo="cooldown_24h_etapa2000",
                etapa2000_entregue_em=int(
                    cooldown["ultima_etapa2000_em"]
                ),
                cooldown_ate=nao_antes,
                proximo_envio_em=nao_antes,
            )

        if days_total <= 0 or sends_done >= days_total:
            resultado = Resultado2220(
                status=STATUS_SEM_DIAS,
                subscription_id=sub_id,
                data_brt=dia_str,
                game_id=game_id,
                dias_restantes=0,
                motivo="sem_dias_restantes",
                contratado_em=_inteiro(assinatura.get("created_at")),
                dias_contratados=days_total,
                dias_descontados=sends_done,
            )
            await self._avisa_cliente(assinatura, resultado)
            return resultado

        chave = chave_idempotencia_2220(sub_id, dia)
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
                    existente, dias_restantes=dias_restantes,
                    assinatura=assinatura,
                )
            raise RuntimeError("tentativa 2220 sumiu após conflito de UNIQUE")
        tentativa_id = int(tentativa["id"])

        resultado = Resultado2220(
            status=STATUS_PROCESSANDO,
            subscription_id=sub_id,
            data_brt=dia_str,
            game_id=game_id,
            dias_restantes=dias_restantes,
            tentativa_id=tentativa_id,
            contratado_em=_inteiro(assinatura.get("created_at")),
            dias_contratados=days_total,
            dias_descontados=sends_done,
        )

        perfil_antes = await self._perfil(game_id)
        if perfil_antes:
            resultado.antes = _inteiro(perfil_antes.get("likes"))
            resultado.nick = perfil_antes.get("nick") or None

        # ── primeira etapa: Reserva (gate >= 200) ───────────────────────────────
        try:
            bruto = await _chama_reserva(
                self._reserva_fn, game_id, chave,
                region=str(assinatura.get("region") or "BR").upper(),
            )
            reserva = _normaliza_reserva(bruto)
        except Exception as exc:  # noqa: BLE001 - exceção = incerto
            logger.exception("Auto Like 2220: reserva_fn levantou exceção")
            reserva = _Etapa(
                incerto=True, erro=f"exceção na reserva: {type(exc).__name__}"
            )

        medido = _medido_gate(reserva)
        if reserva.antes is not None:
            resultado.antes = reserva.antes
        resultado.nick = reserva.nick or resultado.nick
        resultado.reserva_entrou = medido
        if reserva.depois is not None:
            resultado.depois = reserva.depois
        elif resultado.antes is not None and medido is not None:
            resultado.depois = resultado.antes + medido
        resultado.total = medido
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            nick=resultado.nick,
            reserva_antes=reserva.antes,
            reserva_depois=reserva.depois,
            reserva_entrou=medido,
            reserva_status=(
                "nao_configurado" if reserva.nao_configurado
                else "incerto" if reserva.incerto
                else "ok" if reserva.ok
                else "falha"
            ),
            reserva_erro=reserva.erro,
        )

        # SEM gate (Yosh, 2026-12-26): falha/<200/+0/erro/incerto/sem
        # contador na Reserva NÃO segura a etapa 2.000 — continua no
        # mesmo envio. A falha só é registrada pro dono/logs.
        reserva_falha: str | None = None
        if reserva.nao_configurado:
            reserva_falha = reserva.erro or "reserva_nao_configurada"
        elif reserva.incerto:
            reserva_falha = reserva.erro or "reserva_incerta"
        elif medido is None:
            reserva_falha = "sem_contador_confiavel"
        elif not reserva.ok and medido == 0:
            reserva_falha = reserva.erro or "reserva_falhou"
        elif medido < GATE_PRIMEIRA_ETAPA:
            reserva_falha = f"reserva_{medido}_menor_que_{GATE_PRIMEIRA_ETAPA}"
        if reserva_falha:
            logger.warning(
                "Auto Like 2220 sem gate: Reserva falhou (%s) sub=%s "
                "game=%s; continuando pra etapa 2.000 no mesmo envio",
                reserva_falha, sub_id, game_id,
            )

        # ── segunda etapa: sempre, em série depois da primeira ───────
        scarpe_antes = resultado.depois
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            etapa="userbot",
            scarpe_antes=scarpe_antes,
        )
        try:
            bruto = await _chama_userbot(
                self._userbot_fn, game_id, f"{chave}:userbot2000",
                region=str(assinatura.get("region") or "BR").upper(),
            )
            scarpe = _normaliza_segunda_etapa(bruto)
        except Exception as exc:  # noqa: BLE001 - exceção = incerto
            logger.exception("Auto Like 2220: userbot_fn levantou exceção")
            scarpe = _Etapa(
                incerto=True, erro=f"exceção na segunda etapa: {type(exc).__name__}"
            )

        resultado.nick = scarpe.nick or resultado.nick
        # Medido da segunda etapa: menor número confiável entre entrou e
        # delta antes->depois (kasane), igual ao gate da primeira.
        medido_scarpe = _medido_gate(scarpe)
        if medido_scarpe is not None:
            resultado.scarpe_entrou = medido_scarpe
            resultado.total = (medido or 0) + resultado.scarpe_entrou
            if medido_scarpe > 0:
                # Horário real da conclusão da etapa 2.000 (cooldown).
                resultado.etapa2000_entregue_em = int(
                    _em_brt(self._clock()).timestamp()
                )
        if scarpe.depois is not None:
            resultado.depois = scarpe.depois
        elif scarpe_antes is not None and resultado.scarpe_entrou is not None:
            resultado.depois = scarpe_antes + resultado.scarpe_entrou
        await atualizar_tentativa(
            self._conn,
            tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            nick=resultado.nick,
            scarpe_depois=scarpe.depois,
            scarpe_entrou=resultado.scarpe_entrou,
            scarpe_status=(
                "nao_configurado" if scarpe.nao_configurado
                else "incerto" if scarpe.incerto
                else "ok" if scarpe.ok
                else "falha"
            ),
            scarpe_erro=scarpe.erro,
        )

        def _motivo_com_reserva(motivo: str) -> str:
            # Dono/logs veem as duas etapas; cliente nunca vê isto.
            return f"{reserva_falha}; {motivo}" if reserva_falha else motivo

        if scarpe.nao_configurado:
            resultado.status = STATUS_NAO_CONFIGURADO
            resultado.motivo = _motivo_com_reserva(
                scarpe.erro or "segunda_etapa_nao_configurada"
            )
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if scarpe.incerto or (scarpe.ok and medido_scarpe is None):
            # Incerto (ou sucesso sem número confirmado): não desconta
            # até resolver, mesmo com parcial já confirmado.
            resultado.status = STATUS_ANALISE
            resultado.motivo = _motivo_com_reserva(
                scarpe.erro or "segunda_etapa_incerta"
            )
            return await self._fecha(assinatura, resultado, avisar_dono=True)
        if not resultado.scarpe_entrou:
            # Os dois falharam (ou primeira sozinha): dia NÃO desconta.
            resultado.status = STATUS_FALHA
            resultado.motivo = _motivo_com_reserva(
                scarpe.erro or "segunda_etapa_zero"
            )
            return await self._fecha(assinatura, resultado, avisar_dono=True)

        # Etapa 2.000 entregou (qualquer quantidade): dia desconta,
        # com ou sem a Reserva.
        resultado.dia_descontado = True
        if (
            resultado.scarpe_entrou >= META_SEGUNDA_ETAPA
            and not reserva_falha
        ):
            resultado.status = STATUS_ENTREGUE
        else:
            resultado.status = STATUS_PARCIAL
            resultado.motivo = _motivo_com_reserva(
                f"parcial_{resultado.scarpe_entrou}_de_{META_SEGUNDA_ETAPA}"
                if resultado.scarpe_entrou < META_SEGUNDA_ETAPA
                else "total_abaixo_de_2220"
            )
        return await self._fecha(
            assinatura,
            resultado,
            avisar_dono=(
                resultado.status == STATUS_PARCIAL or bool(reserva_falha)
            ),
        )

    async def completar_gate_falhou(
        self,
        assinatura: dict[str, Any],
        data_brt: date | str | None = None,
        *,
        reserva_esperada: int | None = None,
    ) -> Resultado2220:
        """Completa SÓ a etapa 2.000 de um dia barrado no gate antigo.

        Reenvio autorizado (Yosh 2026-12-20, gate baixou pra 200): a
        Reserva já entregue hoje (200-219) NUNCA é chamada de novo; sai
        só o userbot2000, um por vez (mesma fila serial da rodada).
        Claim atômico gate_falhou->processando: restart/duplo toque não
        duplica envio nem desconto (processando vira analise no boot).
        Dia desconta exatamente 1x, só com etapa 2.000 medida > 0
        (parcial conta, total real registrado). Zero/falha provada:
        tentativa volta a gate_falhou com motivo reenviogate200_falhou
        (não repica sozinho; resolver depois é manual) e nada desconta.
        """
        async with self._fila:
            return await self._completar_gate_falhou(
                assinatura, data_brt, reserva_esperada=reserva_esperada
            )

    async def _completar_gate_falhou(
        self,
        assinatura: dict[str, Any],
        data_brt: date | str | None,
        *,
        reserva_esperada: int | None,
    ) -> Resultado2220:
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

        def pula(motivo: str, tentativa: dict[str, Any] | None = None):
            base = (
                self._resultado_da_tentativa(
                    tentativa, dias_restantes=dias_restantes,
                    assinatura=assinatura,
                )
                if tentativa is not None
                else Resultado2220(
                    status=STATUS_JA_EXECUTADO, subscription_id=sub_id,
                    data_brt=dia_str, game_id=game_id,
                    dias_restantes=dias_restantes, ja_existia=True,
                )
            )
            base.reenviado = True
            base.motivo = motivo
            logger.info(
                "REENVIO_GATE200_PULADO sub=%s game=%s motivo=%s",
                sub_id, game_id, motivo,
            )
            return base

        if str(assinatura.get("provider") or "") != PROVIDER:
            return pula("provider_diferente")
        if str(assinatura.get("status") or "") != "active" or dias_restantes <= 0:
            return pula("assinatura_sem_dias_ou_inativa")
        tentativa = await obter_tentativa(self._conn, sub_id, dia_str)
        if tentativa is None:
            return pula("sem_tentativa_hoje")
        if str(tentativa.get("game_id") or "") != game_id:
            return pula("game_id_diverge", tentativa)
        if tentativa.get("dia_descontado"):
            return pula("dia_ja_descontado", tentativa)
        if str(tentativa.get("status") or "") != STATUS_GATE_FALHOU:
            return pula(
                f"status_{tentativa.get('status')}_nao_e_gate_falhou",
                tentativa,
            )
        if str(tentativa.get("motivo") or "").startswith(
            "reenviogate200_falhou"
        ):
            return pula("reenvio_ja_tentado_e_falhou", tentativa)
        reserva_entrou = _inteiro(tentativa.get("reserva_entrou"))
        if reserva_entrou is None or not (200 <= reserva_entrou <= 219):
            return pula(f"reserva_{reserva_entrou}_fora_de_200_219", tentativa)
        if reserva_esperada is not None and reserva_entrou != int(
            reserva_esperada
        ):
            return pula(
                f"reserva_{reserva_entrou}_diverge_esperada_{reserva_esperada}",
                tentativa,
            )
        scarpe_previo = _inteiro(tentativa.get("scarpe_entrou"))
        if scarpe_previo:
            return pula("etapa_2000_ja_entregou", tentativa)

        # Claim atômico: só quem virar processando envia.
        cursor = await self._conn.execute(
            "UPDATE autolike2220_attempts SET status = 'processando', "
            "etapa = 'userbot_reenvio', motivo = 'reenviando_gate200', "
            "atualizado_em = ? WHERE id = ? AND status = 'gate_falhou' "
            "AND dia_descontado = 0 "
            "AND (scarpe_entrou IS NULL OR scarpe_entrou = 0)",
            (int(agora.timestamp()), int(tentativa["id"])),
        )
        await self._conn.commit()
        if not cursor.rowcount:
            return pula("claim_perdido", tentativa)

        resultado = Resultado2220(
            status=STATUS_PROCESSANDO,
            subscription_id=sub_id,
            data_brt=dia_str,
            game_id=game_id,
            nick=tentativa.get("nick"),
            antes=_inteiro(tentativa.get("reserva_antes")),
            reserva_entrou=reserva_entrou,
            total=reserva_entrou,
            depois=_inteiro(tentativa.get("reserva_depois")),
            dias_restantes=dias_restantes,
            tentativa_id=int(tentativa["id"]),
            contratado_em=_inteiro(assinatura.get("created_at")),
            dias_contratados=days_total,
            dias_descontados=sends_done,
            reenviado=True,
        )
        scarpe_antes = resultado.depois
        perfil = await self._perfil(game_id)
        if perfil and perfil.get("likes") is not None:
            scarpe_antes = perfil["likes"]
            resultado.nick = perfil.get("nick") or resultado.nick
        await atualizar_tentativa(
            self._conn, resultado.tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            scarpe_antes=scarpe_antes,
        )
        chave = str(
            tentativa.get("chave_idempotencia")
            or chave_idempotencia_2220(sub_id, dia)
        )
        try:
            bruto = await _chama_userbot(
                self._userbot_fn, game_id, f"{chave}:userbot2000",
                region=str(assinatura.get("region") or "BR").upper(),
            )
            scarpe = _normaliza_segunda_etapa(bruto)
        except Exception as exc:  # noqa: BLE001 - exceção = incerto
            logger.exception("Reenvio gate200: userbot_fn levantou exceção")
            scarpe = _Etapa(
                incerto=True,
                erro=f"exceção na segunda etapa: {type(exc).__name__}",
            )
        resultado.nick = scarpe.nick or resultado.nick
        medido = _medido_gate(scarpe)
        if medido is not None:
            resultado.scarpe_entrou = medido
            if medido > 0:
                resultado.etapa2000_entregue_em = int(
                    _em_brt(self._clock()).timestamp()
                )
        await atualizar_tentativa(
            self._conn, resultado.tentativa_id,
            agora_ts=int(_em_brt(self._clock()).timestamp()),
            nick=resultado.nick,
            scarpe_antes=(
                scarpe.antes if scarpe.antes is not None else scarpe_antes
            ),
            scarpe_depois=scarpe.depois,
            scarpe_entrou=resultado.scarpe_entrou,
            scarpe_status=(
                "nao_configurado" if scarpe.nao_configurado
                else "incerto" if scarpe.incerto
                else "ok" if scarpe.ok
                else "falha"
            ),
            scarpe_erro=scarpe.erro,
        )
        if scarpe.nao_configurado:
            resultado.status = STATUS_NAO_CONFIGURADO
            resultado.motivo = (
                "reenviogate200_falhou:"
                + (scarpe.erro or "segunda_etapa_nao_configurada")
            )
            return await self._fecha(
                assinatura, resultado, avisar_dono=True,
                restaurar_gate=True,
            )
        if scarpe.incerto or (scarpe.ok and medido is None):
            resultado.status = STATUS_ANALISE
            resultado.motivo = scarpe.erro or "segunda_etapa_incerta"
            if medido:
                resultado.total = reserva_entrou + medido
            return await self._fecha(
                assinatura, resultado, avisar_dono=True
            )
        if not medido:
            resultado.status = STATUS_FALHA
            resultado.motivo = (
                "reenviogate200_falhou:"
                + (scarpe.erro or "segunda_etapa_zero")
            )
            return await self._fecha(
                assinatura, resultado, avisar_dono=True,
                restaurar_gate=True,
            )
        resultado.total = reserva_entrou + medido
        if scarpe.depois is not None:
            resultado.depois = scarpe.depois
        elif scarpe_antes is not None:
            resultado.depois = scarpe_antes + medido
        resultado.dia_descontado = True
        if medido >= META_SEGUNDA_ETAPA:
            resultado.status = STATUS_ENTREGUE
            resultado.motivo = "reenviado_gate200_completado"
        else:
            resultado.status = STATUS_PARCIAL
            resultado.motivo = (
                f"reenviado_gate200_parcial_{medido}_de_"
                f"{META_SEGUNDA_ETAPA}"
            )
        return await self._fecha(assinatura, resultado, avisar_dono=True)


    async def _fecha(
        self,
        assinatura: dict[str, Any],
        resultado: Resultado2220,
        *,
        avisar_dono: bool,
        restaurar_gate: bool = False,
    ) -> Resultado2220:
        """Grava o fechamento, aplica o desconto e avisa cliente/dono."""
        agora_ts = int(_em_brt(self._clock()).timestamp())
        if resultado.dia_descontado:
            # Livro-razão primeiro: a tentativa registra o desconto antes
            # de mexer na assinatura.
            resultado.dias_restantes = max(
                0, (resultado.dias_restantes or 0) - 1
            )
            if resultado.dias_descontados is not None:
                resultado.dias_descontados += 1
        if resultado.tentativa_id is not None:
            await atualizar_tentativa(
                self._conn,
                resultado.tentativa_id,
                agora_ts=agora_ts,
                status=(
                    STATUS_GATE_FALHOU if restaurar_gate else resultado.status
                ),
                etapa="concluida",
                nick=resultado.nick,
                total_entrou=resultado.total,
                dia_descontado=1 if resultado.dia_descontado else 0,
                motivo=resultado.motivo,
                concluido_em=agora_ts,
            )
        if resultado.scarpe_entrou and resultado.scarpe_entrou > 0:
            # Etapa 2.000 entregue (medida): grava o cooldown do ID
            # ANTES de aplicar o dia, pra agenda já nascer segurada.
            entregue_em = resultado.etapa2000_entregue_em or agora_ts
            resultado.etapa2000_entregue_em = int(entregue_em)
            try:
                resultado.cooldown_ate = await registrar_cooldown(
                    self._conn,
                    game_id=resultado.game_id,
                    subscription_id=resultado.subscription_id,
                    etapa2000_entregue_em=int(entregue_em),
                )
            except Exception:  # noqa: BLE001 - boot ressemeia da tentativa
                logger.exception(
                    "Auto Like 2220: registrar cooldown falhou sub=%s "
                    "game=%s; sincronizar_cooldown no boot recupera",
                    resultado.subscription_id, resultado.game_id,
                )
                resultado.cooldown_ate = nao_antes_de_ts(int(entregue_em))
            if resultado.dia_descontado and resultado.dias_restantes:
                try:
                    base = rodada_do_dia(
                        date.fromisoformat(resultado.data_brt)
                        + timedelta(days=1)
                    )
                    resultado.proximo_envio_em = max(
                        int(base.timestamp()), int(resultado.cooldown_ate)
                    )
                except ValueError:
                    resultado.proximo_envio_em = int(
                        resultado.cooldown_ate
                    )
        if resultado.dia_descontado and self._aplicar_dia is not None:
            try:
                restantes = await self._aplicar_dia(assinatura, resultado)
                if restantes is not None:
                    resultado.dias_restantes = int(restantes)
            except Exception:  # noqa: BLE001 - desconto já está no razão
                logger.exception(
                    "Auto Like 2220: aplicar_dia falhou sub=%s data=%s; "
                    "coordenador reconcilia por autolike2220_attempts",
                    resultado.subscription_id,
                    resultado.data_brt,
                )
                avisar_dono = True
                resultado.motivo = (
                    (resultado.motivo + "; " if resultado.motivo else "")
                    + "aplicar_dia_falhou"
                )
        logger.info(
            "Auto Like 2220 | sub=%s data=%s status=%s reserva=%s "
            "userbot=%s total=%s dia_descontado=%s",
            resultado.subscription_id, resultado.data_brt, resultado.status,
            resultado.reserva_entrou, resultado.scarpe_entrou,
            resultado.total, resultado.dia_descontado,
        )
        resultado.comprovante_enviado = await self._avisa_cliente(
            assinatura, resultado
        )
        if avisar_dono:
            await self._avisa_dono(resultado)
        return resultado

    def _resultado_da_tentativa(
        self, tentativa: dict[str, Any], *, dias_restantes: int,
        assinatura: dict[str, Any] | None = None,
    ) -> Resultado2220:
        status = str(tentativa.get("status") or STATUS_ANALISE)
        if status == STATUS_PROCESSANDO:
            # Em andamento neste processo ou interrompido: nunca re-dispara.
            status = STATUS_ANALISE
        return Resultado2220(
            status=status,
            subscription_id=int(tentativa["subscription_id"]),
            data_brt=str(tentativa["data_brt"]),
            game_id=str(tentativa["game_id"]),
            nick=tentativa.get("nick"),
            antes=tentativa.get("reserva_antes"),
            reserva_entrou=tentativa.get("reserva_entrou"),
            scarpe_entrou=tentativa.get("scarpe_entrou"),
            total=tentativa.get("total_entrou"),
            depois=(
                tentativa.get("scarpe_depois")
                if tentativa.get("scarpe_depois") is not None
                else tentativa.get("reserva_depois")
            ),
            dias_restantes=dias_restantes,
            dia_descontado=bool(tentativa.get("dia_descontado")),
            motivo=tentativa.get("motivo") or STATUS_JA_EXECUTADO,
            tentativa_id=int(tentativa["id"]),
            ja_existia=True,
            contratado_em=_inteiro((assinatura or {}).get("created_at")),
            dias_contratados=_inteiro((assinatura or {}).get("days_total")),
            dias_descontados=_inteiro((assinatura or {}).get("sends_done")),
        )

    async def _perfil(self, game_id: str) -> dict[str, Any] | None:
        if self._perfil_fn is None:
            return None
        try:
            bruto = await self._perfil_fn(game_id)
        except Exception:  # noqa: BLE001 - perfil é só medição extra
            logger.exception("Auto Like 2220: perfil_fn falhou")
            return None
        if not isinstance(bruto, dict):
            return None
        return {
            "nick": bruto.get("nick") or bruto.get("nickname"),
            "likes": _inteiro(
                bruto.get("likes", bruto.get("liked"))
            ),
        }

    async def _avisa_cliente(
        self, assinatura: dict[str, Any], resultado: Resultado2220
    ) -> bool:
        if self._notify_client is None:
            return False
        try:
            await self._notify_client(
                assinatura, texto_aviso_cliente(resultado), resultado
            )
            return True
        except Exception:  # noqa: BLE001 - aviso nunca muda o resultado
            logger.exception(
                "Auto Like 2220: falha ao avisar cliente sub=%s",
                resultado.subscription_id,
            )
            return False

    async def _avisa_dono(self, resultado: Resultado2220) -> None:
        if self._notify_owner is None:
            return
        try:
            await self._notify_owner(texto_aviso_dono(resultado), resultado)
        except Exception:  # noqa: BLE001
            logger.exception("Auto Like 2220: falha ao avisar o dono")


# ── estatísticas / histórico ──────────────────────────────────────────

_ROTULO_STATUS = {
    STATUS_ENTREGUE: "entregue",
    STATUS_PARCIAL: "parcial",
    STATUS_GATE_FALHOU: "não completou",
    STATUS_FALHA: "não entregue",
    STATUS_ANALISE: "em análise",
    STATUS_NAO_CONFIGURADO: "indisponível",
    STATUS_PROCESSANDO: "processando",
    STATUS_COOLDOWN: "segurado pelo cooldown de 24h",
    STATUS_INATIVA: "assinatura inativa",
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
            "antes": t.get("reserva_antes"),
            "reserva_entrou": t.get("reserva_entrou"),
            "scarpe_entrou": t.get("scarpe_entrou"),
            "total": t.get("total_entrou"),
            "depois": (
                t.get("scarpe_depois")
                if t.get("scarpe_depois") is not None
                else t.get("reserva_depois")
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
            proximo = rodada_do_dia(agora_brt.date() + timedelta(days=1))
        else:
            # Antes das 13:01: hoje. Depois: catch-up de hoje ainda devido.
            proximo = rodada_do_dia(agora_brt.date())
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
    linhas = ["<b>AUTO LIKE 2220 — MEUS ENVIOS</b>", "━━━━━━━━━━━━━━━━━━━━"]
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
        linhas.append("Nenhum envio ainda. O primeiro é às 13:01 "
                      "(horário de Brasília).")
    for item in historico[pagina * por_pagina:(pagina + 1) * por_pagina]:
        dia = date.fromisoformat(item["data_brt"]).strftime("%d/%m/%Y")
        rotulo = _ROTULO_STATUS.get(item["status"], item["status"])
        partes = [f"{dia} — {rotulo}"]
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
