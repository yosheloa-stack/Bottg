"""Auto Like 2220: SEM gate da Reserva (Yosh 26/12), serial, UNIQUE, 04:10.

Tudo mock: nenhum envio real de likes, nenhum pagamento, nenhuma rede.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import aiosqlite
import pytest

from app.services.autolike2220 import (
    STATUS_ANALISE,
    STATUS_ENTREGUE,
    STATUS_FALHA,
    STATUS_GATE_FALHOU,
    STATUS_PARCIAL,
    TZ_BRT,
    Orquestrador2220,
    criar_tentativa,
    devida_hoje,
    disponibilidade_2220,
    ensure_schema,
    montar_resumo,
    obter_tentativa,
    proxima_rodada_2220,
    recuperar_processando,
    texto_aviso_cliente,
    texto_resumo,
)
from app.services.reserva_kasane import ReservaKasaneApi, ReservaResult

AGORA = datetime(2026, 12, 15, 13, 1, tzinfo=TZ_BRT)
DATA = "2026-12-15"


def assinatura(**extra):
    base = {
        "id": 7,
        "order_id": 99,
        "user_id": 4242,
        "game_id": "123456789",
        "days_total": 30,
        "sends_done": 2,
        "status": "active",
        "provider": "reserva2220",
        "next_send_at": int(AGORA.timestamp()),
        "notify_chat_id": 4242,
        "notify_thread_id": None,
    }
    base.update(extra)
    return base


class Cenario:
    """Orquestrador com etapas falsas que registram a ordem das chamadas."""

    def __init__(self, reserva, userbot=None):
        self.eventos: list[str] = []
        self.cliente: list[str] = []
        self.dono: list[str] = []
        self.aplicados: list[tuple[int, str]] = []
        self._reserva = reserva
        self._userbot = userbot

    async def reserva_fn(self, game_id, chave):
        self.eventos.append(f"reserva:{game_id}:{chave}")
        return self._reserva

    async def userbot_fn(self, game_id, chave):
        # Segunda etapa do 2220 é userbot2000, nunca Scarpe.
        self.eventos.append(f"userbot:{game_id}:{chave}")
        await asyncio.sleep(0)  # cede o loop: prova a serialização
        return self._userbot

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        self.aplicados.append((resultado.subscription_id, resultado.data_brt))
        return resultado.dias_restantes


def reserva_ok(entrou=220, antes=1000):
    return ReservaResult(
        ok=True, status=200, antes=antes, depois=antes + entrou,
        entrou=entrou, nick="JogadorX",
    )


def userbot_ok(entrou=2000):
    return {
        "ok": True, "incerto": False, "error": None,
        "data": {"likes_sent": entrou, "player_nickname": "JogadorX"},
    }


async def _roda(cenario, sub=None, data=DATA):
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    try:
        await ensure_schema(conn)
        orquestrador = Orquestrador2220(
            conn,
            reserva_fn=cenario.reserva_fn,
            userbot_fn=cenario.userbot_fn,
            notify_client=cenario.notify_client,
            notify_owner=cenario.notify_owner,
            aplicar_dia=cenario.aplicar_dia,
            clock=lambda: AGORA,
        )
        resultado = await orquestrador.executar_dia(sub or assinatura(), data)
        tentativa = await obter_tentativa(conn, (sub or assinatura())["id"], data)
        return resultado, tentativa, orquestrador, conn
    except Exception:
        await conn.close()
        raise


def roda(cenario, sub=None, data=DATA):
    async def _main():
        resultado, tentativa, _orq, conn = await _roda(cenario, sub, data)
        await conn.close()
        return resultado, tentativa

    return asyncio.run(_main())


# ── gate medido ───────────────────────────────────────────────────────


def test_sem_gate_199_continua_pro_2000_e_desconta():
    # Yosh 26/12: mesmo com falha/<200 no 220, continua pro 2.000.
    cenario = Cenario(reserva_ok(entrou=199), userbot_ok())
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_PARCIAL
    assert resultado.reserva_entrou == 199
    assert resultado.scarpe_entrou == 2000
    assert resultado.total == 2199
    assert resultado.dia_descontado is True
    assert resultado.dias_restantes == 27
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]
    assert cenario.aplicados == [(7, DATA)]
    assert tentativa["dia_descontado"] == 1
    assert len(cenario.dono) == 1  # dono vê a falha da Reserva
    assert "2.199" in cenario.cliente[0]  # cliente: só o total


def test_reserva_220_segunda_etapa_depois_da_primeira():
    cenario = Cenario(reserva_ok(entrou=220), userbot_ok(2000))
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.antes == 1000
    assert resultado.reserva_entrou == 220
    assert resultado.scarpe_entrou == 2000
    assert resultado.total == 2220
    assert resultado.depois == 3220
    assert resultado.dia_descontado is True
    assert resultado.dias_restantes == 27
    # Ordem provada: primeira etapa fecha antes de a segunda começar.
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]
    assert cenario.eventos[0].endswith("bottg2220:7:2026-12-15")
    assert cenario.eventos[1].endswith(":userbot2000")
    assert not any("scarpe" in e for e in cenario.eventos)
    assert cenario.aplicados == [(7, DATA)]
    assert tentativa["status"] == STATUS_ENTREGUE
    assert tentativa["dia_descontado"] == 1
    assert tentativa["total_entrou"] == 2220
    assert cenario.dono == []  # sucesso não alerta o dono


def test_reserva_200_segunda_etapa_entregue():
    # Reserva 200 + 2.000 = entregue, igual a antes.
    cenario = Cenario(reserva_ok(entrou=200), userbot_ok(2000))
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.reserva_entrou == 200
    assert resultado.scarpe_entrou == 2000
    assert resultado.total == 2200
    assert resultado.dia_descontado is True
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]
    assert tentativa["dia_descontado"] == 1


def test_reserva_219_segunda_etapa_entregue():
    cenario = Cenario(reserva_ok(entrou=219), userbot_ok(2000))
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.reserva_entrou == 219
    assert resultado.scarpe_entrou == 2000
    assert resultado.total == 2219
    assert resultado.dia_descontado is True
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]
    assert tentativa["dia_descontado"] == 1


def test_sem_contador_confiavel_continua_pro_2000():
    sem_numero = ReservaResult(ok=True, status=200, nick="JogadorX")
    cenario = Cenario(sem_numero, userbot_ok())
    resultado, _tentativa = roda(cenario)
    assert resultado.scarpe_entrou == 2000
    assert resultado.total == 2000
    assert resultado.dia_descontado is True
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]


def test_entrou_220_mas_delta_199_vale_o_menor_e_continua():
    # Divergência entre entrou e antes->depois: vale o menor medido,
    # mas sem gate a etapa 2.000 sai mesmo assim.
    divergente = ReservaResult(
        ok=True, status=200, antes=1000, depois=1199, entrou=220,
        nick="JogadorX",
    )
    cenario = Cenario(divergente, userbot_ok())
    resultado, _tentativa = roda(cenario)
    assert resultado.reserva_entrou == 199
    assert resultado.scarpe_entrou == 2000
    assert resultado.dia_descontado is True
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]


def test_delta_sem_entrou_tambem_mede_a_reserva():
    so_delta = ReservaResult(
        ok=True, status=200, antes=1000, depois=1220, entrou=None,
        nick="JogadorX",
    )
    cenario = Cenario(so_delta, userbot_ok())
    resultado, _tentativa = roda(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.reserva_entrou == 220


# ── incerto: sem retry no dia, sem desconto ───────────────────────────


def test_incerto_primeira_etapa_continua_pro_2000_e_desconta():
    # Timeout/incerto na Reserva não segura os 2.000 (Yosh 26/12).
    incerto = ReservaResult(
        ok=False, status=0, incerto=True, erro="timeout",
    )
    cenario = Cenario(incerto, userbot_ok())

    async def main():
        resultado, tentativa, orq, conn = await _roda(cenario)
        de_novo = await orq.executar_dia(assinatura(), DATA)
        await conn.close()
        return resultado, tentativa, de_novo

    resultado, tentativa, de_novo = asyncio.run(main())
    assert resultado.scarpe_entrou == 2000
    assert resultado.dia_descontado is True
    assert tentativa["dia_descontado"] == 1
    assert de_novo.ja_existia is True
    # Segunda chamada no dia não re-dispara nenhuma etapa nem avisa de novo.
    assert [e.split(":")[0] for e in cenario.eventos] == ["reserva", "userbot"]
    assert len(cenario.cliente) == 1
    assert cenario.aplicados == [(7, DATA)]


def test_incerto_segunda_etapa_analise_sem_descontar():
    userbot_incerto = {
        "ok": False, "incerto": True, "error": "painel não confirmou",
        "data": {"likes_sent": 1000, "parcial": True},
    }
    cenario = Cenario(reserva_ok(220), userbot_incerto)
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_ANALISE
    assert resultado.reserva_entrou == 220
    assert resultado.scarpe_entrou == 1000  # parcial registrado
    assert resultado.dia_descontado is False  # mas não desconta até resolver
    assert tentativa["status"] == STATUS_ANALISE
    assert tentativa["dia_descontado"] == 0
    assert cenario.aplicados == []
    assert len(cenario.dono) == 1


def test_segunda_etapa_falha_provada_zero_nao_desconta_e_alerta_dono():
    userbot_zero = {
        "ok": False, "incerto": False, "error": "sem saldo",
        "data": {"likes_sent": 0},
    }
    cenario = Cenario(reserva_ok(220), userbot_zero)
    resultado, _tentativa = roda(cenario)
    assert resultado.status == STATUS_FALHA
    assert resultado.dia_descontado is False
    assert resultado.dias_restantes == 28
    assert cenario.aplicados == []
    assert len(cenario.dono) == 1
    assert "não foi descontado" in cenario.cliente[0]


def test_parcial_confirmado_desconta_o_dia():
    # Precedente kasane: 220 + 1.948 = 2.168, dia descontado.
    userbot_parcial = {
        "ok": False, "incerto": False, "error": "parou de confirmar",
        "data": {"likes_sent": 1948, "parcial": True},
    }
    cenario = Cenario(reserva_ok(220), userbot_parcial)
    resultado, tentativa = roda(cenario)
    assert resultado.status == STATUS_PARCIAL
    assert resultado.total == 2168
    assert resultado.depois == 3168
    assert resultado.dia_descontado is True
    assert resultado.dias_restantes == 27
    assert tentativa["dia_descontado"] == 1
    assert cenario.aplicados == [(7, DATA)]


# ── UNIQUE e restart ──────────────────────────────────────────────────


def test_unique_impede_segunda_tentativa_no_dia():
    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        primeira = await criar_tentativa(
            conn, subscription_id=7, data_brt=DATA, game_id="123456789",
            user_id=4242, chave_idempotencia="bottg2220:7:2026-12-15",
            agora_ts=int(AGORA.timestamp()),
        )
        segunda = await criar_tentativa(
            conn, subscription_id=7, data_brt=DATA, game_id="123456789",
            user_id=4242, chave_idempotencia="bottg2220:7:2026-12-15",
            agora_ts=int(AGORA.timestamp()),
        )
        outro_dia = await criar_tentativa(
            conn, subscription_id=7, data_brt="2026-12-16",
            game_id="123456789", user_id=4242,
            chave_idempotencia="bottg2220:7:2026-12-16",
            agora_ts=int(AGORA.timestamp()),
        )
        await conn.close()
        return primeira, segunda, outro_dia

    primeira, segunda, outro_dia = asyncio.run(main())
    assert primeira is not None
    assert segunda is None
    assert outro_dia is not None


def test_restart_processando_vira_analise_e_nao_redispara():
    cenario = Cenario(reserva_ok(220), userbot_ok())

    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await criar_tentativa(
            conn, subscription_id=7, data_brt=DATA, game_id="123456789",
            user_id=4242, chave_idempotencia="bottg2220:7:2026-12-15",
            agora_ts=int(AGORA.timestamp()),
        )
        afetadas = await recuperar_processando(
            conn, agora_ts=int(AGORA.timestamp())
        )
        orq = Orquestrador2220(
            conn, reserva_fn=cenario.reserva_fn, userbot_fn=cenario.userbot_fn,
            clock=lambda: AGORA,
        )
        resultado = await orq.executar_dia(assinatura(), DATA)
        await conn.close()
        return afetadas, resultado

    afetadas, resultado = asyncio.run(main())
    assert len(afetadas) == 1
    assert resultado.status == STATUS_ANALISE
    assert resultado.ja_existia is True
    assert cenario.eventos == []  # nada re-disparou


def test_rodada_serial_um_id_por_vez():
    cenario = Cenario(reserva_ok(220), userbot_ok())

    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        orq = Orquestrador2220(
            conn, reserva_fn=cenario.reserva_fn, userbot_fn=cenario.userbot_fn,
            clock=lambda: AGORA,
        )
        subs = [
            assinatura(id=1, game_id="111111111"),
            assinatura(id=2, game_id="222222222"),
        ]
        resultados = await orq.executar_rodada(subs, DATA)
        await conn.close()
        return resultados

    resultados = asyncio.run(main())
    assert [r.status for r in resultados] == [STATUS_ENTREGUE] * 2
    assert [e.split(":")[0] + ":" + e.split(":")[1] for e in cenario.eventos] == [
        "reserva:111111111", "userbot:111111111",
        "reserva:222222222", "userbot:222222222",
    ]


# ── horário 04:10 e catch-up (funções puras) ──────────────────────────


def test_horario_0410_e_catch_up_mesmo_dia():
    antes = datetime(2026, 12, 15, 4, 0, tzinfo=TZ_BRT)
    na_hora = datetime(2026, 12, 15, 4, 10, tzinfo=TZ_BRT)
    tarde = datetime(2026, 12, 15, 18, 30, tzinfo=TZ_BRT)

    assert proxima_rodada_2220(antes) == na_hora
    assert proxima_rodada_2220(na_hora) == na_hora + timedelta(days=1)
    assert proxima_rodada_2220(tarde).hour == 4  # janela do 2220, nunca 06:10

    assert devida_hoje(antes) is False
    assert devida_hoje(na_hora) is True
    # Função pura: às 18:30 sem ter rodado ainda computa "devido hoje".
    # (No sistema vivo o db.py remarca pro dia seguinte — sem catch-up.)
    assert devida_hoje(tarde) is True
    assert devida_hoje(tarde, ultima_data_executada="2026-12-15") is False
    assert devida_hoje(tarde, ultima_data_executada="2026-12-14") is True
    # Compra depois das 04:10 só entra amanhã.
    assert devida_hoje(
        tarde, nao_antes_de=datetime(2026, 12, 16, 4, 10, tzinfo=TZ_BRT)
    ) is False


# ── texto do cliente ──────────────────────────────────────────────────


def test_texto_aviso_sucesso_com_numeros_sem_provedor():
    cenario = Cenario(reserva_ok(220), userbot_ok(2000))
    resultado, _tentativa = roda(cenario)
    texto = texto_aviso_cliente(resultado)
    assert "JogadorX" in texto
    assert "Auto Like ativo" in texto  # Modelo 3
    assert "1.000" in texto and "<b>3.220</b>" in texto
    assert "Total recebido hoje: <b>+2.220</b>" in texto
    assert "Dias restantes: <b>27</b>" in texto
    assert "etapa" not in texto.lower()  # cliente só total, sem etapa
    for proibido in ("Reserva", "Scarpe", "Userbot", "FFD", "kasane", "Hublike", "Like System"):
        assert proibido not in texto
    assert cenario.cliente == [texto]


# ── disponibilidade ───────────────────────────────────────────────────


def test_disponibilidade_so_depende_da_kasane():
    # Scarpe 2.000 sai pela kasane: sem usuário/senha local no Bottg.
    assert disponibilidade_2220(True, True).disponivel is True
    assert disponibilidade_2220(True).disponivel is True
    sem_kasane = disponibilidade_2220(False, True)
    assert sem_kasane.disponivel is False
    assert "indisponível" in sem_kasane.motivo_cliente
    assert "BOTTG_SERVICE_KEY" in sem_kasane.motivo_dono
    assert "LS_USUARIO" not in sem_kasane.motivo_dono
    assert "LS_SENHA" not in sem_kasane.motivo_dono
    sem_userbot = disponibilidade_2220(True, False)
    assert sem_userbot.disponivel is False
    assert "BOTTG_SERVICE_KEY" in sem_userbot.motivo_dono


# ── cliente da Reserva via kasane ─────────────────────────────────────


def cliente_reserva(resposta):
    chamadas = []

    async def transport(url, headers, body, timeout_s):
        chamadas.append((url, headers, body, timeout_s))
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    api = ReservaKasaneApi(
        "https://kasane.exemplo", "chave-de-teste", transport=transport
    )
    return api, chamadas


def test_cliente_reserva_sucesso_e_contrato():
    api, chamadas = cliente_reserva((200, {
        "ok": True, "antes": 1000, "depois": 1220, "entrou": 220,
        "nick": "JogadorX", "erro": None, "incerto": False,
    }))
    r = asyncio.run(api.enviar220("123456789", "bottg2220:7:2026-12-15"))
    assert r.ok and r.entrou == 220 and not r.incerto
    url, headers, body, timeout_s = chamadas[0]
    assert url == "https://kasane.exemplo/api/bottg/reserva220"
    assert headers["x-service-key"] == "chave-de-teste"
    assert body == {"id": "123456789",
                    "chave_idempotencia": "bottg2220:7:2026-12-15"}
    assert timeout_s >= 120  # generoso: reserva pode demorar


@pytest.mark.parametrize("status", [401, 404])
def test_cliente_reserva_401_404_nao_configurado(status):
    api, _ = cliente_reserva((status, {"ok": False, "erro": "x"}))
    r = asyncio.run(api.enviar220("123456789", "k"))
    assert not r.ok and r.nao_configurado and not r.incerto


@pytest.mark.parametrize("resposta", [
    (500, {"ok": False, "erro": "boom"}),
    (503, None),
    (200, None),  # corpo ilegível
    TimeoutError(),
    ConnectionError(),
])
def test_cliente_reserva_timeout_5xx_rede_incerto(resposta):
    api, _ = cliente_reserva(resposta)
    r = asyncio.run(api.enviar220("123456789", "k"))
    assert not r.ok and r.incerto and not r.nao_configurado
    assert not r.falha_provada


def test_cliente_reserva_falha_provada_e_incerto_do_corpo():
    api, _ = cliente_reserva((400, {
        "ok": False, "incerto": False, "erro": "limite do dia",
        "antes": 1000, "depois": 1000, "entrou": 0,
    }))
    r = asyncio.run(api.enviar220("123456789", "k"))
    assert not r.ok and r.falha_provada and r.entrou == 0

    api, _ = cliente_reserva((200, {
        "ok": False, "incerto": True, "erro": "não confirmou",
    }))
    r = asyncio.run(api.enviar220("123456789", "k"))
    assert not r.ok and r.incerto


def test_cliente_reserva_sem_configuracao_nao_chama_rede():
    api = ReservaKasaneApi("", "")
    assert not api.configured
    r = asyncio.run(api.enviar220("123456789", "k"))
    assert not r.ok and r.nao_configurado and not r.incerto


# ── estatísticas ──────────────────────────────────────────────────────


def test_resumo_e_texto_paginavel():
    tentativas = [
        {
            "data_brt": f"2026-12-{dia:02d}", "status": "entregue",
            "nick": "JogadorX", "reserva_antes": 1000,
            "reserva_depois": 1220, "reserva_entrou": 220,
            "scarpe_depois": 3220, "scarpe_entrou": 2000,
            "total_entrou": 2220, "dia_descontado": 1,
        }
        for dia in range(5, 15)
    ]
    sub = assinatura(sends_done=10, next_send_at=None)
    resumo = montar_resumo(sub, tentativas, agora=AGORA)
    assert resumo["dias_feitos"] == 10
    assert resumo["dias_restantes"] == 20
    assert resumo["total_likes_confirmados"] == 22200
    # AGORA (13:01) já passou da janela fixa 04:10 e não há next_send_at
    # persistido: o fallback aponta a próxima janela futura (amanhã 04:10),
    # sem catch-up do dia perdido.
    assert resumo["proximo_envio"] == datetime(2026, 12, 16, 4, 10, tzinfo=TZ_BRT)
    assert resumo["historico"][0]["data_brt"] == "2026-12-14"

    pagina0 = texto_resumo(resumo, pagina=0, por_pagina=7)
    assert "Dias restantes: <b>20</b>" in pagina0
    assert "14/12/2026 — entregue · +2.220 likes" in pagina0
    assert "Página 1 de 2" in pagina0
    pagina1 = texto_resumo(resumo, pagina=1, por_pagina=7)
    assert "Página 2 de 2" in pagina1
    for proibido in ("Reserva", "Scarpe", "kasane"):
        assert proibido not in pagina0
