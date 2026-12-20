"""Reenvio gate200 (Yosh 2026-12-20): completa só a etapa 2.000 dos
barrados pelo gate antigo, cobra 1 dia com entrega medida, comprovante
de reenviado, sem duplicar em restart/segunda chamada. Tudo mock."""
from __future__ import annotations

import asyncio
from datetime import datetime

import aiosqlite

from app.services.autolike2220 import (
    STATUS_ANALISE,
    STATUS_ENTREGUE,
    STATUS_FALHA,
    STATUS_GATE_FALHOU,
    STATUS_PARCIAL,
    TZ_BRT,
    Orquestrador2220,
    atualizar_tentativa,
    chave_idempotencia_2220,
    criar_tentativa,
    ensure_schema,
    obter_tentativa,
)

AGORA = datetime(2026, 12, 20, 13, 50, tzinfo=TZ_BRT)
DATA = "2026-12-20"


def assinatura(**extra):
    base = {
        "id": 115, "order_id": 99, "user_id": 4242,
        "game_id": "181968177", "days_total": 10, "sends_done": 3,
        "status": "active", "provider": "reserva2220",
        "notify_chat_id": 4242, "notify_thread_id": None,
        "region": "BR",
    }
    base.update(extra)
    return base


class Cenario:
    def __init__(self, userbot):
        self.eventos = []
        self.cliente = []
        self.dono = []
        self.aplicados = []
        self._userbot = userbot

    async def reserva_fn(self, game_id, chave):
        self.eventos.append(f"reserva:{game_id}")
        raise AssertionError("Reserva nunca pode ser chamada no reenvio")

    async def userbot_fn(self, game_id, chave):
        self.eventos.append(f"userbot:{game_id}:{chave}")
        return self._userbot

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        self.aplicados.append((resultado.subscription_id, resultado.data_brt))
        return resultado.dias_restantes


def userbot(entrou=1854, antes=1215):
    return {
        "ok": entrou > 0, "incerto": False, "antes": antes,
        "depois": antes + entrou, "entrou": entrou,
        "nick": "JogadorX", "erro": None,
    }


async def _cenario(cenario, sub=None, reserva=215, status=STATUS_GATE_FALHOU,
                   chamadas=1):
    sub = sub or assinatura()
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    try:
        await ensure_schema(conn)
        tent = await criar_tentativa(
            conn, subscription_id=sub["id"], data_brt=DATA,
            game_id=sub["game_id"], user_id=sub["user_id"],
            chave_idempotencia=chave_idempotencia_2220(sub["id"], DATA),
            agora_ts=int(AGORA.timestamp()),
        )
        await atualizar_tentativa(
            conn, tent["id"], agora_ts=int(AGORA.timestamp()),
            status=status, etapa="concluida", nick="JogadorX",
            reserva_antes=1000, reserva_depois=1000 + reserva,
            reserva_entrou=reserva, reserva_status="ok",
            total_entrou=reserva, dia_descontado=0,
            motivo=f"gate_{reserva}_menor_que_220",
        )
        orq = Orquestrador2220(
            conn, reserva_fn=cenario.reserva_fn,
            userbot_fn=cenario.userbot_fn,
            notify_client=cenario.notify_client,
            notify_owner=cenario.notify_owner,
            aplicar_dia=cenario.aplicar_dia, clock=lambda: AGORA,
        )
        resultados = []
        for _ in range(chamadas):
            resultados.append(await orq.completar_gate_falhou(
                sub, DATA, reserva_esperada=reserva))
        tentativa = await obter_tentativa(conn, sub["id"], DATA)
        return resultados, tentativa
    finally:
        await conn.close()


def roda(cenario, **kw):
    return asyncio.run(_cenario(cenario, **kw))


def test_completa_so_etapa2000_cobra_um_dia_e_comprovante():
    c = Cenario(userbot(entrou=1854))
    (r,), tent = roda(c)
    assert c.eventos == ["userbot:181968177:bottg2220:115:2026-12-20:userbot2000"]
    assert r.status == STATUS_PARCIAL  # 1854 < 2000, parcial medido conta
    assert r.reserva_entrou == 215 and r.scarpe_entrou == 1854
    assert r.total == 2069 and r.antes == 1000 and r.depois == 3069
    assert r.dia_descontado and r.dias_restantes == 6
    assert c.aplicados == [(115, DATA)]
    assert tent["status"] == STATUS_PARCIAL and tent["dia_descontado"] == 1
    assert tent["scarpe_entrou"] == 1854 and tent["total_entrou"] == 2069
    assert r.comprovante_enviado and len(c.cliente) == 1
    texto = c.cliente[0]
    assert "reenviado hoje" in texto and "+2.069" in texto
    assert "1 dia descontado" in texto and "Dias restantes" in texto
    assert len(c.dono) == 1 and "reenvio de hoje" in c.dono[0]


def test_segunda_chamada_nao_duplica_envio_nem_cobranca():
    c = Cenario(userbot(entrou=2000))
    (r1, r2), tent = roda(c, chamadas=2)
    assert r1.status == STATUS_ENTREGUE and r1.total == 2215
    # dia_descontado do r2 é o razão já gravado; aplicar continua 1x
    assert r2.ja_existia and r2.dia_descontado
    assert len(c.eventos) == 1 and c.aplicados == [(115, DATA)]
    assert len(c.cliente) == 1


def test_zero_nao_desconta_e_nao_repica():
    c = Cenario(userbot(entrou=0))
    (r1, r2), tent = roda(c, chamadas=2)
    assert r1.status == STATUS_FALHA and not r1.dia_descontado
    assert c.aplicados == []
    assert tent["status"] == STATUS_GATE_FALHOU
    assert tent["dia_descontado"] == 0
    assert str(tent["motivo"]).startswith("reenviogate200_falhou")
    assert r2.ja_existia and len(c.eventos) == 1


def test_incerto_analise_sem_desconto():
    c = Cenario({"ok": False, "incerto": True, "erro": "timeout"})
    (r,), tent = roda(c)
    assert r.status == STATUS_ANALISE and not r.dia_descontado
    assert c.aplicados == [] and tent["status"] == STATUS_ANALISE


def test_reserva_220_fora_do_reenvio_pula():
    c = Cenario(userbot())
    (r,), _tent = roda(c, reserva=220)
    assert r.ja_existia and c.eventos == [] and c.aplicados == []


def test_ja_entregue_pula_sem_chamar():
    c = Cenario(userbot())
    (r,), _tent = roda(c, status=STATUS_ENTREGUE)
    assert r.ja_existia and c.eventos == [] and c.aplicados == []
