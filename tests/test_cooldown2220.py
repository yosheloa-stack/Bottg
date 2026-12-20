"""Cooldown 24h+2min da etapa 2.000 do Bottg 2220 (Yosh, 2026-12-20).

Quem recebeu a etapa 2.000 hoje só recebe de novo 24h depois (+2 min
de margem): segurado às 13:01, dispara no horário dele ainda no mesmo
dia, sem desconto pelo adiamento, sem travar a fila serial, sobrevivendo
restart. Removido não dispara nem é cobrado. Tudo mock, sem rede.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import aiosqlite

from app.database.db import Database
from app.services.autolike2220 import (
    STATUS_COOLDOWN,
    STATUS_INATIVA,
    STATUS_PARCIAL,
    TZ_BRT,
    Orquestrador2220,
    chave_idempotencia_2220,
    criar_tentativa,
    atualizar_tentativa,
    ensure_schema,
    nao_antes_de_ts,
    obter_cooldown,
    obter_tentativa,
    registrar_cooldown,
)

# Reenvio real de 20/12/2026: conclusão da etapa 2.000 (BRT, log
# "Userbot 2000 ok") dos 11 IDs Bottg; #127 encerrou o plano.
REENVIO_20_12 = [
    (115, "181968177", "13:53:39", 6),
    (119, "639569352", "13:54:01", 6),
    (120, "250764137", "13:54:23", 2),
    (122, "522534355", "13:54:45", 1),
    (124, "431975982", "13:55:10", 14),
    (125, "2126099982", "13:55:32", 2),
    (127, "317831392", "13:55:54", 0),
    (129, "2109349736", "13:56:16", 3),
    (131, "64481198", "13:56:38", 8),
    (132, "9978733748", "13:57:00", 3),
    (133, "1910575312", "13:57:25", 1),
]


def ts(texto: str) -> int:
    return int(
        datetime.strptime(texto, "%Y-%m-%d %H:%M:%S")
        .replace(tzinfo=TZ_BRT)
        .timestamp()
    )


def assinatura(**extra):
    base = {
        "id": 115, "order_id": 99, "user_id": 4242,
        "game_id": "181968177", "days_total": 10, "sends_done": 4,
        "status": "active", "provider": "reserva2220",
        "notify_chat_id": 4242, "notify_thread_id": None,
        "region": "BR",
    }
    base.update(extra)
    return base


class Cenario:
    def __init__(self, agora):
        self.agora = agora
        self.eventos = []
        self.cliente = []
        self.dono = []
        self.aplicados = []

    async def reserva_fn(self, game_id, chave):
        self.eventos.append(f"reserva:{game_id}")
        return {"ok": True, "antes": 1000, "depois": 1215,
                "entrou": 215, "nick": "JogadorX", "erro": None}

    async def userbot_fn(self, game_id, chave):
        self.eventos.append(f"userbot:{game_id}")
        return {"ok": True, "antes": 1215, "depois": 3075,
                "entrou": 1860, "nick": "JogadorX", "erro": None}

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        self.aplicados.append((resultado.subscription_id,
                                resultado.data_brt))
        return resultado.dias_restantes

    def orquestrador(self, conn):
        return Orquestrador2220(
            conn, reserva_fn=self.reserva_fn,
            userbot_fn=self.userbot_fn,
            notify_client=self.notify_client,
            notify_owner=self.notify_owner,
            aplicar_dia=self.aplicar_dia,
            clock=lambda: self.agora,
        )


def test_nao_antes_de_24h_mais_2min():
    entregue = ts("2026-12-20 13:53:39")
    assert nao_antes_de_ts(entregue) == ts("2026-12-21 13:55:39")


def test_segurado_1301_dispara_no_horario_sem_descontar_antes():
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        c = Cenario(datetime(2026, 12, 21, 13, 1, tzinfo=TZ_BRT))
        orq = c.orquestrador(conn)
        segurado = await orq.executar_dia(assinatura())
        # 1 segundo antes do nao_antes_de continua segurado
        c.agora = datetime(2026, 12, 21, 13, 55, 38, tzinfo=TZ_BRT)
        quase = await orq.executar_dia(assinatura())
        tentativa = await obter_tentativa(conn, 115, "2026-12-21")
        eventos_antes = list(c.eventos)
        # no horário exato dispara, ainda no mesmo dia
        c.agora = datetime(2026, 12, 21, 13, 55, 39, tzinfo=TZ_BRT)
        disparou = await orq.executar_dia(assinatura())
        cooldown = await obter_cooldown(conn, "181968177")
        await conn.close()
        return segurado, quase, tentativa, eventos_antes, disparou, \
            cooldown, c

    segurado, quase, tentativa, eventos_antes, disparou, cooldown, c = \
        asyncio.run(cenario())
    assert segurado.status == STATUS_COOLDOWN
    assert segurado.cooldown_ate == ts("2026-12-21 13:55:39")
    assert not segurado.dia_descontado
    assert quase.status == STATUS_COOLDOWN
    assert tentativa is None and eventos_antes == []
    assert disparou.status == STATUS_PARCIAL and disparou.dia_descontado
    assert disparou.data_brt == "2026-12-21"
    assert c.eventos == ["reserva:181968177", "userbot:181968177"]
    assert c.aplicados == [(115, "2026-12-21")]  # 1 dia, só na entrega
    # nova entrega grava o próximo cooldown sozinha
    assert cooldown["ultima_etapa2000_em"] == ts("2026-12-21 13:55:39")
    assert cooldown["nao_antes_de"] == ts("2026-12-22 13:57:39")
    assert "amanhã às 13:57" in c.cliente[-1]


def test_fora_do_cooldown_dispara_1301_normal():
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        # recebeu anteontem à tarde: cooldown já venceu ontem
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-19 13:53:39"),
        )
        c = Cenario(datetime(2026, 12, 21, 13, 1, tzinfo=TZ_BRT))
        r = await c.orquestrador(conn).executar_dia(assinatura())
        await conn.close()
        return r, c

    r, c = asyncio.run(cenario())
    assert r.status == STATUS_PARCIAL and r.dia_descontado
    assert c.eventos == ["reserva:181968177", "userbot:181968177"]


def test_segurado_nao_trava_fila_serial():
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        c = Cenario(datetime(2026, 12, 21, 13, 1, tzinfo=TZ_BRT))
        orq = c.orquestrador(conn)
        resultados = await orq.executar_rodada([
            assinatura(),
            assinatura(id=200, game_id="111111111"),
            assinatura(id=201, game_id="222222222"),
        ])
        eventos_1301 = list(c.eventos)
        c.agora = datetime(2026, 12, 21, 13, 55, 39, tzinfo=TZ_BRT)
        depois = await orq.executar_rodada([assinatura()])
        await conn.close()
        return resultados, eventos_1301, depois, c

    resultados, eventos_1301, depois, c = asyncio.run(cenario())
    assert [r.status for r in resultados] == [
        STATUS_COOLDOWN, STATUS_PARCIAL, STATUS_PARCIAL]
    assert eventos_1301 == [
        "reserva:111111111", "userbot:111111111",
        "reserva:222222222", "userbot:222222222",
    ]
    assert depois[0].status == STATUS_PARCIAL
    assert c.eventos[-2:] == ["reserva:181968177", "userbot:181968177"]


def test_restart_no_meio_do_adiamento_nao_perde_nem_duplica(tmp_path):
    path = str(tmp_path / "cooldown.db")

    async def cenario():
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        await conn.close()
        # restart durante o adiamento: cooldown continua gravado
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        c = Cenario(datetime(2026, 12, 21, 13, 1, tzinfo=TZ_BRT))
        orq = c.orquestrador(conn)
        segurado = await orq.executar_dia(assinatura())
        # outro restart depois das 13:55: dispara uma vez só
        await conn.close()
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        c.agora = datetime(2026, 12, 21, 14, 0, tzinfo=TZ_BRT)
        orq = c.orquestrador(conn)
        r1 = await orq.executar_dia(assinatura())
        r2 = await orq.executar_dia(assinatura())
        await conn.close()
        return segurado, r1, r2, c

    segurado, r1, r2, c = asyncio.run(cenario())
    assert segurado.status == STATUS_COOLDOWN
    assert r1.status == STATUS_PARCIAL and r1.dia_descontado
    assert r2.ja_existia
    assert c.eventos == ["reserva:181968177", "userbot:181968177"]
    assert c.aplicados == [(115, "2026-12-21")]


def test_removido_nao_dispara_nem_e_cobrado():
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        c = Cenario(datetime(2026, 12, 21, 14, 0, tzinfo=TZ_BRT))
        r = await c.orquestrador(conn).executar_dia(
            assinatura(status="cancelled"))
        tentativa = await obter_tentativa(conn, 115, "2026-12-21")
        await conn.close()
        return r, tentativa, c

    r, tentativa, c = asyncio.run(cenario())
    assert r.status == STATUS_INATIVA and not r.dia_descontado
    assert tentativa is None and c.eventos == [] and c.aplicados == []
    assert c.cliente == []


def test_backfill_boot_segura_os_10_ativos_e_ignora_encerrado(tmp_path):
    """Estado real pós-reenvio 20/12: 10 ativos com next 21/12 13:01 e
    1 encerrado; restart semeia o cooldown das tentativas e empurra
    cada ativo pro mesmo horário de hoje + 2 min, ainda amanhã."""
    path = str(tmp_path / "bot.db")
    amanha_1301 = ts("2026-12-21 13:01:00")

    async def monta():
        db = Database(path)
        await db.connect()
        for sub_id, game_id, hora, restam in REENVIO_20_12:
            await db.db.execute(
                "INSERT INTO ffhub_autolike_subscriptions "
                "(id, order_id, user_id, game_id, days_total, sends_done, "
                "next_send_at, status, provider, created_at, updated_at) "
                "VALUES (?, ?, 4242, ?, ?, ?, ?, ?, 'reserva2220', ?, ?)",
                (sub_id, 1000 + sub_id, game_id, restam + 4, 4,
                 amanha_1301 if restam else 0,
                 "active" if restam else "completed",
                 ts("2026-12-15 10:00:00"), ts("2026-12-20 13:57:30")),
            )
            tent = await criar_tentativa(
                db.db, subscription_id=sub_id, data_brt="2026-12-20",
                game_id=game_id, user_id=4242,
                chave_idempotencia=chave_idempotencia_2220(
                    sub_id, "2026-12-20"),
                agora_ts=ts("2026-12-20 13:01:00"),
            )
            await atualizar_tentativa(
                db.db, tent["id"], agora_ts=ts(f"2026-12-20 {hora}"),
                status=STATUS_PARCIAL, etapa="concluida",
                reserva_entrou=210, scarpe_entrou=1860,
                total_entrou=2070, dia_descontado=1,
                concluido_em=ts(f"2026-12-20 {hora}"),
            )
        # removidos do reenvio: sem tentativa entregue, nada segurado
        for sub_id, game_id in ((134, "18719979"), (135, "207546813"),
                                (136, "2202177540")):
            await db.db.execute(
                "INSERT INTO ffhub_autolike_subscriptions "
                "(id, order_id, user_id, game_id, days_total, sends_done, "
                "next_send_at, status, provider, created_at, updated_at) "
                "VALUES (?, ?, 4242, ?, 5, 4, 0, 'cancelled', "
                "'reserva2220', ?, ?)",
                (sub_id, 1000 + sub_id, game_id, ts("2026-12-15 10:00:00"),
                 ts("2026-12-20 13:30:00")),
            )
        # aplicar_dia falhou: entregue hoje, next ainda devido hoje;
        # boot NÃO empurra (watcher reconcilia o dia primeiro)
        await db.db.execute(
            "INSERT INTO ffhub_autolike_subscriptions "
            "(id, order_id, user_id, game_id, days_total, sends_done, "
            "next_send_at, status, provider, created_at, updated_at) "
            "VALUES (140, 1140, 4242, '555000111', 10, 4, ?, 'active', "
            "'reserva2220', ?, ?)",
            (ts("2026-12-20 13:01:00"), ts("2026-12-15 10:00:00"),
             ts("2026-12-20 13:53:39")),
        )
        tent = await criar_tentativa(
            db.db, subscription_id=140, data_brt="2026-12-20",
            game_id="555000111", user_id=4242,
            chave_idempotencia=chave_idempotencia_2220(140, "2026-12-20"),
            agora_ts=ts("2026-12-20 13:01:00"),
        )
        await atualizar_tentativa(
            db.db, tent["id"], agora_ts=ts("2026-12-20 13:53:39"),
            status=STATUS_PARCIAL, etapa="concluida", reserva_entrou=215,
            scarpe_entrou=1869, total_entrou=2084, dia_descontado=1,
            concluido_em=ts("2026-12-20 13:53:39"),
        )
        await db.db.commit()
        await db.close()

    async def restart():
        db = Database(path)
        await db.connect()
        segurados = db.cooldown_2220_segurados
        subs = {}
        for sub_id, *_ in REENVIO_20_12:
            subs[sub_id] = await db.get_autolike_subscription(sub_id)
        cooldowns = {}
        for _sub, game_id, _hora, _r in REENVIO_20_12:
            cooldowns[game_id] = await obter_cooldown(db.db, game_id)
        removidos = [
            await obter_cooldown(db.db, g)
            for g in ("18719979", "207546813", "2202177540")
        ]
        reconciliar = await db.get_autolike_subscription(140)
        await db.close()
        return segurados, subs, cooldowns, removidos, reconciliar

    asyncio.run(monta())
    segurados, subs, cooldowns, removidos, reconciliar = \
        asyncio.run(restart())
    assert reconciliar["next_send_at"] == ts("2026-12-20 13:01:00")

    assert len(segurados) == 10
    for sub_id, game_id, hora, restam in REENVIO_20_12:
        esperado = ts(f"2026-12-20 {hora}") + 24 * 3600 + 120
        assert cooldowns[game_id]["nao_antes_de"] == esperado
        if restam:
            assert subs[sub_id]["next_send_at"] == esperado
            assert subs[sub_id]["status"] == "active"
        else:
            # plano encerrado: fora de amanhã, agenda intocada
            assert subs[sub_id]["next_send_at"] == 0
            assert subs[sub_id]["status"] == "completed"
    assert removidos == [None, None, None]
    # ordem serial de amanhã = ordem do reenvio de hoje
    assert [s["subscription_id"] for s in segurados] == [
        115, 119, 120, 122, 124, 125, 129, 131, 132, 133]


def test_finish_2220_agenda_no_cooldown_e_720_nao(tmp_path):
    path = str(tmp_path / "bot.db")

    async def cenario():
        db = Database(path)
        await db.connect()
        sub2220, _ = await db.create_autolike2220_subscription(
            401, 7, "181968177", 10)
        sub720, _ = await db.create_autolike720_subscription(
            402, 7, "181968177", 10)
        nao_antes = await registrar_cooldown(
            db.db, game_id="181968177", subscription_id=sub2220,
            etapa2000_entregue_em=int(
                (datetime.now(TZ_BRT) - timedelta(hours=1)).timestamp()),
        )
        fim2220 = await db.finish_autolike2220_day(
            sub2220, dia_descontado=True, likes_sent=2075)
        fim720 = await db.finish_autolike720_day(
            sub720, dia_descontado=True, likes_sent=720)
        await db.close()
        return nao_antes, fim2220, fim720

    nao_antes, fim2220, fim720 = asyncio.run(cenario())
    assert fim2220["next_send_at"] == nao_antes
    assert fim720["next_send_at"] < nao_antes
    hora720 = datetime.fromtimestamp(fim720["next_send_at"], TZ_BRT)
    assert (hora720.hour, hora720.minute) == (13, 1)
