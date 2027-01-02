"""Auto Like 2220: FF Hub como 1a etapa (Yosh 31/12: "Ff hub + reserva + 2220").

FF Hub roda antes da Reserva, best-effort e SEM gate. Mede o "antes" real do
dia e soma ao total; falhar não trava a Reserva nem o 2.000. O dia desconta com qualquer
entrega medida > 0 (Yosh 02/01). Tudo mock: sem rede, sem envio real.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import aiosqlite

from app.services.autolike2220 import (
    STATUS_ENTREGUE,
    STATUS_FALHA,
    TZ_BRT,
    Orquestrador2220,
    Resultado2220,
    ensure_schema,
    montar_resumo,
    obter_tentativa,
    texto_aviso_dono,
)
from app.services.kasane_etapas import EtapaResult

AGORA = datetime(2026, 12, 31, 13, 1, tzinfo=TZ_BRT)
DATA = "2026-12-31"


def assinatura(**extra):
    base = {
        "id": 7,
        "user_id": 4242,
        "game_id": "123456789",
        "days_total": 30,
        "sends_done": 2,
        "status": "active",
        "provider": "reserva2220",
    }
    base.update(extra)
    return base


class Cenario:
    """Orquestrador com FF Hub + Reserva + userbot falsos, ordem registrada."""

    def __init__(self, ffhub, reserva, userbot):
        self.eventos: list[str] = []
        self.cliente: list[str] = []
        self.dono: list[str] = []
        self._ffhub = ffhub
        self._reserva = reserva
        self._userbot = userbot

    async def ffhub_fn(self, game_id, chave, region=None):
        self.eventos.append(f"ffhub:{game_id}:{chave}")
        return self._ffhub

    async def reserva_fn(self, game_id, chave, region=None):
        self.eventos.append(f"reserva:{game_id}:{chave}")
        return self._reserva

    async def userbot_fn(self, game_id, chave, region=None):
        self.eventos.append(f"userbot:{game_id}:{chave}")
        await asyncio.sleep(0)
        return self._userbot

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        return resultado.dias_restantes


def etapa_ok(antes, entrou):
    return EtapaResult(
        ok=True, status=200, antes=antes, depois=antes + entrou,
        entrou=entrou, nick="JogadorX",
    )


def userbot_ok(entrou=2000):
    return {
        "ok": True, "incerto": False, "error": None,
        "data": {"likes_sent": entrou, "player_nickname": "JogadorX"},
    }


def userbot_falha_provada():
    return {"ok": False, "incerto": False, "error": "recusado",
            "data": {"likes_sent": 0}}


async def _roda(cenario, sub=None, data=DATA):
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    try:
        await ensure_schema(conn)
        orq = Orquestrador2220(
            conn,
            ffhub_fn=cenario.ffhub_fn,
            reserva_fn=cenario.reserva_fn,
            userbot_fn=cenario.userbot_fn,
            notify_client=cenario.notify_client,
            notify_owner=cenario.notify_owner,
            aplicar_dia=cenario.aplicar_dia,
            clock=lambda: AGORA,
        )
        sub = sub or assinatura()
        resultado = await orq.executar_dia(sub, data)
        tentativa = await obter_tentativa(conn, sub["id"], data)
        return resultado, tentativa, orq, conn
    except Exception:
        await conn.close()
        raise


def roda(cenario, sub=None, data=DATA):
    async def _main():
        resultado, tentativa, _orq, conn = await _roda(cenario, sub, data)
        await conn.close()
        return resultado, tentativa

    return asyncio.run(_main())


# ── FF Hub soma ao total e fixa o "antes" ──────────────────────────────


def test_ffhub_sucesso_soma_total_e_fixa_antes():
    cen = Cenario(
        ffhub=etapa_ok(antes=1000, entrou=500),
        reserva=etapa_ok(antes=1500, entrou=220),
        userbot=userbot_ok(2000),
    )
    resultado, tentativa = roda(cen)

    # Ordem: FF Hub primeiro, depois Reserva, depois userbot.
    assert [e.split(":")[0] for e in cen.eventos] == [
        "ffhub", "reserva", "userbot"
    ]
    # "antes" do dia = leitura ANTES do FF Hub.
    assert resultado.antes == 1000
    assert resultado.ffhub_entrou == 500
    assert resultado.reserva_entrou == 220
    assert resultado.scarpe_entrou == 2000
    # Total soma as três etapas.
    assert resultado.total == 500 + 220 + 2000
    # depois ao vivo = antes + total (userbot mede por 'likes_sent', o
    # depois é encadeado: 1720 da Reserva + 2000).
    assert resultado.depois == 3720
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.dia_descontado is True
    # Persistido na tentativa.
    assert tentativa["ffhub_antes"] == 1000
    assert tentativa["ffhub_entrou"] == 500
    assert tentativa["ffhub_status"] == "ok"
    assert tentativa["total_entrou"] == 2720
    # Chave de idempotência do FF Hub é a do dia + sufixo.
    assert any(e.startswith("ffhub:123456789:bottg2220:7:2026-12-31:ffhub500")
               or ":ffhub500" in e for e in cen.eventos)


# ── FF Hub falhando NÃO trava Reserva/2.000 ────────────────────────────


def test_ffhub_nao_configurado_nao_trava():
    cen = Cenario(
        ffhub=EtapaResult(ok=False, status=503, nao_configurado=True,
                          erro="FFHub 500 não configurado"),
        reserva=etapa_ok(antes=1000, entrou=220),
        userbot=userbot_ok(2000),
    )
    resultado, tentativa = roda(cen)

    # Rodou tudo mesmo com o FF Hub indisponível.
    assert [e.split(":")[0] for e in cen.eventos] == [
        "ffhub", "reserva", "userbot"
    ]
    # FF Hub sem medida não conta no total nem fixa o "antes".
    assert resultado.ffhub_entrou is None
    assert resultado.antes == 1000  # da Reserva
    assert resultado.total == 220 + 2000
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.dia_descontado is True
    assert tentativa["ffhub_status"] == "nao_configurado"
    # Dia entregue, mas o dono é avisado que o FF Hub não entregou
    # (saúde do FF Hub: saldo/key), e o motivo registra a falha.
    assert len(cen.dono) == 1
    assert resultado.motivo and "configurado" in resultado.motivo


def test_ffhub_incerto_nao_trava():
    cen = Cenario(
        ffhub=EtapaResult(ok=False, status=0, incerto=True,
                          erro="FF Hub não respondeu"),
        reserva=etapa_ok(antes=1000, entrou=220),
        userbot=userbot_ok(2000),
    )
    resultado, _ = roda(cen)
    assert resultado.ffhub_entrou is None
    assert resultado.total == 220 + 2000
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.dia_descontado is True
    assert len(cen.dono) == 1  # dono avisado da falha best-effort do FF Hub


def test_ffhub_excecao_nao_trava():
    class Boom:
        async def ffhub_fn(self, *a, **k):
            raise RuntimeError("estourou")

    cen = Cenario(
        ffhub=None,
        reserva=etapa_ok(antes=1000, entrou=220),
        userbot=userbot_ok(2000),
    )
    cen.ffhub_fn = Boom().ffhub_fn  # type: ignore[assignment]
    resultado, tentativa = roda(cen)
    assert resultado.ffhub_entrou is None
    assert resultado.total == 220 + 2000
    assert resultado.status == STATUS_ENTREGUE
    assert tentativa["ffhub_status"] == "incerto"


# ── dia desconta com qualquer entrega medida (Yosh 02/01) ─────────────


def test_dia_desconta_com_ffhub_e_reserva_mesmo_2000_zero():
    # Caso Yosh 02/01: FF Hub 1.078 + Reserva 180, 2.000 zerou,
    # total 1.258 entregue era pra descontar o dia.
    cen = Cenario(
        ffhub=etapa_ok(antes=92675, entrou=1078),
        reserva=etapa_ok(antes=93753, entrou=180),
        userbot=userbot_falha_provada(),
    )
    resultado, tentativa = roda(cen)
    assert resultado.total == 1258
    assert resultado.dia_descontado is True
    assert tentativa["dia_descontado"] == 1
    assert tentativa["total_entrou"] == 1258


def test_zero_em_tudo_nao_desconta():
    cen = Cenario(
        ffhub=etapa_ok(antes=1000, entrou=0),
        reserva=etapa_ok(antes=1000, entrou=0),
        userbot=userbot_falha_provada(),
    )
    resultado, tentativa = roda(cen)
    assert resultado.status == STATUS_FALHA
    assert resultado.total == 0
    assert resultado.dia_descontado is False
    assert tentativa["dia_descontado"] == 0


def test_reconciliar_entrega_sem_desconto_uma_vez():
    async def _main():
        cen = Cenario(
            ffhub=etapa_ok(antes=92675, entrou=1078),
            reserva=etapa_ok(antes=93753, entrou=180),
            userbot=userbot_falha_provada(),
        )
        aplicadas = []
        async def aplicar(sub, resultado):
            aplicadas.append((sub["id"], resultado.total))
            return 1
        cen.aplicar_dia = aplicar
        _r, _t, orq, conn = await _roda(cen, data="2027-01-02")
        try:
            # Simula regra antiga: entregue sem desconto.
            await conn.execute(
                "UPDATE autolike2220_attempts SET dia_descontado = 0, "
                "status = 'falha'"
            )
            await conn.commit()
            aplicadas.clear()
            assert await orq.reconciliar_entregas_sem_desconto() == 1
            assert aplicadas == [(7, 1258)]
            # Replay/restart: nunca desconta duas vezes.
            assert await orq.reconciliar_entregas_sem_desconto() == 0
            assert aplicadas == [(7, 1258)]
            tentativa = await obter_tentativa(conn, 7, "2027-01-02")
            assert tentativa["dia_descontado"] == 1
        finally:
            await conn.close()
    asyncio.run(_main())


# ── replay: segundo toque no mesmo dia preserva FF Hub ─────────────────


def test_replay_mesmo_dia_preserva_ffhub():
    async def _main():
        cen = Cenario(
            ffhub=etapa_ok(antes=1000, entrou=500),
            reserva=etapa_ok(antes=1500, entrou=220),
            userbot=userbot_ok(2000),
        )
        _r1, _t, orq, conn = await _roda(cen)
        try:
            eventos_1 = list(cen.eventos)
            r2 = await orq.executar_dia(assinatura(), DATA)
            return eventos_1, cen.eventos, r2
        finally:
            await conn.close()

    eventos_1, eventos_2, r2 = asyncio.run(_main())
    # Segundo toque não chama nenhuma etapa de novo.
    assert eventos_1 == eventos_2
    assert r2.ja_existia is True
    assert r2.antes == 1000  # "antes" do FF Hub, reconstruído da tentativa
    assert r2.ffhub_entrou == 500
    assert r2.total == 2720
    # depois reconstruído NÃO regride: bate com o valor ao vivo (1000+2720).
    assert r2.depois == 3720


# ── Meus envios: antes = FF Hub, total inclui FF Hub ───────────────────


def test_resumo_usa_antes_do_ffhub():
    async def _main():
        cen = Cenario(
            ffhub=etapa_ok(antes=1000, entrou=500),
            reserva=etapa_ok(antes=1500, entrou=220),
            userbot=userbot_ok(2000),
        )
        _r, _t, orq, conn = await _roda(cen)
        try:
            from app.services.autolike2220 import listar_tentativas
            tentativas = await listar_tentativas(conn, 7)
            return montar_resumo(assinatura(), tentativas, agora=AGORA)
        finally:
            await conn.close()

    resumo = asyncio.run(_main())
    hoje = resumo["historico"][0]
    assert hoje["antes"] == 1000
    assert hoje["total"] == 2720
    assert hoje["depois"] == 3720  # coerente: antes + total


# ── aviso ao dono mostra a linha FF Hub ────────────────────────────────


def test_aviso_dono_mostra_ffhub():
    resultado = Resultado2220(
        status=STATUS_FALHA, subscription_id=7, data_brt=DATA,
        game_id="123456789", nick="JogadorX", antes=1000,
        ffhub_entrou=500, reserva_entrou=220, scarpe_entrou=0, total=720,
    )
    texto = texto_aviso_dono(resultado)
    assert "FF Hub: <b>+500</b>" in texto
    assert "Reserva: <b>+220</b>" in texto


# ── migração: DB antigo ganha as colunas ffhub_* ───────────────────────

OLD_SCHEMA = """
CREATE TABLE autolike2220_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL,
    data_brt TEXT NOT NULL,
    game_id TEXT NOT NULL,
    user_id INTEGER,
    status TEXT NOT NULL DEFAULT 'processando',
    etapa TEXT NOT NULL DEFAULT 'reserva',
    chave_idempotencia TEXT NOT NULL,
    nick TEXT,
    reserva_antes INTEGER, reserva_depois INTEGER, reserva_entrou INTEGER,
    reserva_status TEXT, reserva_erro TEXT,
    scarpe_antes INTEGER, scarpe_depois INTEGER, scarpe_entrou INTEGER,
    scarpe_status TEXT, scarpe_erro TEXT,
    total_entrou INTEGER, dia_descontado INTEGER NOT NULL DEFAULT 0,
    motivo TEXT, criado_em INTEGER NOT NULL, atualizado_em INTEGER NOT NULL,
    concluido_em INTEGER,
    UNIQUE(subscription_id, data_brt)
);
"""


def test_migracao_adiciona_colunas_ffhub_em_db_antigo():
    async def _main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        try:
            await conn.executescript(OLD_SCHEMA)
            await conn.commit()
            # Antes da migração: sem colunas ffhub_*.
            async with conn.execute(
                "PRAGMA table_info(autolike2220_attempts)"
            ) as cur:
                antes = {row[1] for row in await cur.fetchall()}
            assert "ffhub_antes" not in antes
            # ensure_schema migra (idempotente: roda duas vezes).
            await ensure_schema(conn)
            await ensure_schema(conn)
            async with conn.execute(
                "PRAGMA table_info(autolike2220_attempts)"
            ) as cur:
                depois = {row[1] for row in await cur.fetchall()}
            return depois
        finally:
            await conn.close()

    cols = asyncio.run(_main())
    for nome in ("ffhub_antes", "ffhub_depois", "ffhub_entrou",
                 "ffhub_status", "ffhub_erro"):
        assert nome in cols


# ── sem ffhub_fn: comportamento idêntico ao de antes (Reserva + 2.000) ──


def test_sem_ffhub_fn_dia_e_reserva_mais_2000():
    async def _main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        try:
            await ensure_schema(conn)

            async def reserva_fn(game_id, chave, region=None):
                return etapa_ok(antes=1000, entrou=220)

            async def userbot_fn(game_id, chave, region=None):
                return userbot_ok(2000)

            orq = Orquestrador2220(
                conn, reserva_fn=reserva_fn, userbot_fn=userbot_fn,
                clock=lambda: AGORA,
            )
            return await orq.executar_dia(assinatura(), DATA)
        finally:
            await conn.close()

    resultado = asyncio.run(_main())
    assert resultado.ffhub_entrou is None
    assert resultado.antes == 1000
    assert resultado.total == 220 + 2000
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.dia_descontado is True
