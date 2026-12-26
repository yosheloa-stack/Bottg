"""Bottg 2220 SEM gate da Reserva (Yosh, 2026-12-26 02:57 BRT).

"Mesmo se der falha lá no duzentos e vinte continua pro de dois mil,
e pronto." Tudo mock: nenhum envio real, nenhum saldo gasto.
(a) Reserva falhou -> 2.000 chamado; (b) 2.000 entregou -> desconta dia;
(c) os dois falharam -> não desconta; (d) Reserva ok -> igual a antes.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import aiosqlite

from app.services.autolike2220 import (
    STATUS_ENTREGUE,
    STATUS_FALHA,
    STATUS_PARCIAL,
    TZ_BRT,
    Orquestrador2220,
    ensure_schema,
    obter_tentativa,
)
from app.services.reserva_kasane import ReservaResult

AGORA = datetime(2026, 12, 26, 13, 1, tzinfo=TZ_BRT)
DATA = "2026-12-26"


def assinatura():
    return {
        "id": 7, "order_id": 99, "user_id": 4242, "game_id": "123456789",
        "days_total": 30, "sends_done": 2, "status": "active",
        "provider": "reserva2220", "region": "BR",
    }


class Cenario:
    def __init__(self, reserva, userbot):
        self.eventos, self.cliente, self.dono, self.aplicados = [], [], [], []
        self._reserva, self._userbot = reserva, userbot

    async def reserva_fn(self, game_id, chave):
        self.eventos.append("reserva")
        if isinstance(self._reserva, Exception):
            raise self._reserva
        return self._reserva

    async def userbot_fn(self, game_id, chave):
        self.eventos.append("userbot")
        return self._userbot

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        self.aplicados.append((resultado.subscription_id, resultado.data_brt))
        return resultado.dias_restantes


def userbot(entrou):
    return {"ok": entrou > 0, "incerto": False,
            "data": {"likes_sent": entrou, "player_nickname": "JogadorX"}}


def roda(cenario):
    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        orq = Orquestrador2220(
            conn, reserva_fn=cenario.reserva_fn, userbot_fn=cenario.userbot_fn,
            notify_client=cenario.notify_client,
            notify_owner=cenario.notify_owner,
            aplicar_dia=cenario.aplicar_dia, clock=lambda: AGORA,
        )
        resultado = await orq.executar_dia(assinatura(), DATA)
        tentativa = await obter_tentativa(conn, 7, DATA)
        await conn.close()
        return resultado, tentativa

    return asyncio.run(main())


def test_a_reserva_falhou_2000_chamado_mesmo_envio():
    for reserva in (
        ReservaResult(ok=False, status=500, antes=1000, depois=1000,
                      entrou=0, erro="reserva_falhou"),
        ReservaResult(ok=True, status=200, antes=1000, depois=1050,
                      entrou=50, nick="JogadorX"),
        ReservaResult(ok=False, status=0, incerto=True, erro="timeout"),
        ReservaResult(ok=False, status=200, nao_configurado=True,
                      erro="reserva_nao_configurada"),
        RuntimeError("boom"),
    ):
        cenario = Cenario(reserva, userbot(2000))
        resultado, _ = roda(cenario)
        assert cenario.eventos == ["reserva", "userbot"], reserva
        assert resultado.scarpe_entrou == 2000


def test_b_2000_entregou_desconta_dia_sem_reserva():
    cenario = Cenario(
        ReservaResult(ok=False, status=500, antes=1000, depois=1000,
                      entrou=0, erro="reserva_falhou"),
        userbot(2000),
    )
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_PARCIAL  # total 2.000 < 2.220
    assert resultado.total == 2000
    assert resultado.dia_descontado is True
    assert resultado.dias_restantes == 27
    assert cenario.aplicados == [(7, DATA)]
    assert tentativa["dia_descontado"] == 1
    # Cliente: total só, sem provedor/etapa; dono: detalhe da falha.
    assert "+2.000" in cenario.cliente[0]
    assert "Reserva" not in cenario.cliente[0]
    assert len(cenario.dono) == 1 and "Reserva" in cenario.dono[0]


def test_b2_2000_parcial_qualquer_quantidade_desconta():
    cenario = Cenario(
        ReservaResult(ok=False, status=500, entrou=0, erro="x"),
        userbot(137),
    )
    resultado, _ = roda(cenario)
    assert resultado.total == 137
    assert resultado.dia_descontado is True


def test_c_os_dois_falharam_nao_desconta():
    cenario = Cenario(
        ReservaResult(ok=False, status=500, antes=1000, depois=1000,
                      entrou=0, erro="reserva_falhou"),
        userbot(0),
    )
    resultado, tentativa = roda(cenario)
    assert cenario.eventos == ["reserva", "userbot"]
    assert resultado.status == STATUS_FALHA
    assert resultado.dia_descontado is False
    assert resultado.dias_restantes == 28
    assert cenario.aplicados == []
    assert tentativa["dia_descontado"] == 0
    assert "não foi descontado" in cenario.cliente[0]


def test_d_reserva_ok_igual_a_antes():
    cenario = Cenario(
        ReservaResult(ok=True, status=200, antes=1000, depois=1220,
                      entrou=220, nick="JogadorX"),
        userbot(2000),
    )
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.total == 2220
    assert resultado.dia_descontado is True
    assert cenario.aplicados == [(7, DATA)]
    assert tentativa["total_entrou"] == 2220
    assert cenario.dono == []
