"""Cooldown da etapa 2.000 do Bottg 2220: DESATIVADO (Yosh, 2026-12-30).

Com janela fixa única por dia os envios já ficam 24h apart, então não há
re-like cedo demais a segurar — e um cooldown de 24h+2min cairia logo
depois da janela e faria pular dia sim/dia não. Estes testes provam que o
cooldown ficou INERTE: um ID com registro de cooldown ativo dispara normal
na janela, o finish agenda a próxima janela fixa (sem empurrão), e o boot
não segura ninguém. Tudo mock, sem rede.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import aiosqlite

from app.database.db import Database, next_autolike_window_epoch
from app.services.autolike2220 import (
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
    sincronizar_cooldown,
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


def test_nao_antes_de_ts_formula_inerte():
    # A função pura ainda existe (helper inerte), mas não governa mais o
    # agendamento: nada a chama no caminho de produção.
    entregue = ts("2026-12-20 13:53:39")
    assert nao_antes_de_ts(entregue) == ts("2026-12-21 13:55:39")


def test_sincronizar_cooldown_e_noop():
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        segurados = await sincronizar_cooldown(conn)
        await conn.close()
        return segurados

    assert asyncio.run(cenario()) == []


def test_cooldown_ativo_dispara_na_janela_mesmo_assim():
    # ID com cooldown 24h+2min AINDA ativo (venceria só às 13:55) dispara
    # normal na janela 04:10 — o gate foi removido.
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        # 04:10:05 BRT: cooldown ainda ativo (nao_antes = 13:55:39)
        c = Cenario(datetime(2026, 12, 21, 4, 10, 5, tzinfo=TZ_BRT))
        orq = c.orquestrador(conn)
        r = await orq.executar_dia(assinatura())
        tentativa = await obter_tentativa(conn, 115, "2026-12-21")
        await conn.close()
        return r, tentativa, c

    r, tentativa, c = asyncio.run(cenario())
    assert r.status == STATUS_PARCIAL and r.dia_descontado
    assert r.data_brt == "2026-12-21"
    assert c.eventos == ["reserva:181968177", "userbot:181968177"]
    assert c.aplicados == [(115, "2026-12-21")]  # 1 dia, só na entrega
    assert tentativa is not None


def test_rodada_serial_nenhum_segurado():
    # Nenhum ID é segurado por cooldown: os três disparam, em ordem.
    async def cenario():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        await registrar_cooldown(
            conn, game_id="181968177", subscription_id=115,
            etapa2000_entregue_em=ts("2026-12-20 13:53:39"),
        )
        c = Cenario(datetime(2026, 12, 21, 4, 10, 5, tzinfo=TZ_BRT))
        resultados = await c.orquestrador(conn).executar_rodada([
            assinatura(),
            assinatura(id=200, game_id="111111111"),
            assinatura(id=201, game_id="222222222"),
        ])
        await conn.close()
        return resultados, c

    resultados, c = asyncio.run(cenario())
    assert [r.status for r in resultados] == [
        STATUS_PARCIAL, STATUS_PARCIAL, STATUS_PARCIAL]
    assert c.eventos == [
        "reserva:181968177", "userbot:181968177",
        "reserva:111111111", "userbot:111111111",
        "reserva:222222222", "userbot:222222222",
    ]


def test_restart_dispara_uma_vez_so(tmp_path):
    # Cooldown gravado sobrevive restart, mas não segura: o ID dispara uma
    # única vez na janela (dedup por dia), não repete.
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
        # restart: cooldown continua gravado (inerte)
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        c = Cenario(datetime(2026, 12, 21, 4, 10, 5, tzinfo=TZ_BRT))
        orq = c.orquestrador(conn)
        r1 = await orq.executar_dia(assinatura())
        r2 = await orq.executar_dia(assinatura())
        await conn.close()
        return r1, r2, c

    r1, r2, c = asyncio.run(cenario())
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
        c = Cenario(datetime(2026, 12, 21, 4, 10, 5, tzinfo=TZ_BRT))
        r = await c.orquestrador(conn).executar_dia(
            assinatura(status="cancelled"))
        tentativa = await obter_tentativa(conn, 115, "2026-12-21")
        await conn.close()
        return r, tentativa, c

    r, tentativa, c = asyncio.run(cenario())
    assert r.status == STATUS_INATIVA and not r.dia_descontado
    assert tentativa is None and c.eventos == [] and c.aplicados == []
    assert c.cliente == []


def test_boot_nao_segura_ninguem_com_cooldown_ativo(tmp_path):
    """Boot: mesmo com cooldown 24h+2min ativo em todos os IDs, nenhuma
    assinatura é segurada — cada ativa fica na janela fixa 04:10.
    Encerrado/cancelado intocado. Prova que o boot não empurra nada.
    """
    path = str(tmp_path / "bot.db")
    W = next_autolike_window_epoch("reserva2220")   # próxima janela 04:10
    # Entrega ~24h antes da janela (+5 min): cooldown = entrega+24h2min =
    # W+420s, ATIVO e depois da janela. Sob o desenho antigo isso seguraria.
    base_entrega = W - 24 * 3600 + 300

    async def monta():
        db = Database(path)
        await db.connect()
        for i, (sub_id, game_id, _hora, restam) in enumerate(REENVIO_20_12):
            entrega = base_entrega + i * 22
            await db.db.execute(
                "INSERT INTO ffhub_autolike_subscriptions "
                "(id, order_id, user_id, game_id, days_total, sends_done, "
                "next_send_at, status, provider, created_at, updated_at) "
                "VALUES (?, ?, 4242, ?, ?, ?, ?, ?, 'reserva2220', ?, ?)",
                (sub_id, 1000 + sub_id, game_id, restam + 4, 4,
                 (W if restam else 0),
                 "active" if restam else "completed",
                 base_entrega - 5 * 24 * 3600, entrega),
            )
            await registrar_cooldown(
                db.db, game_id=game_id, subscription_id=sub_id,
                etapa2000_entregue_em=entrega,
            )
        # cancelados: sem cooldown, agenda intocada
        for sub_id, game_id in ((134, "18719979"), (135, "207546813"),
                                (136, "2202177540")):
            await db.db.execute(
                "INSERT INTO ffhub_autolike_subscriptions "
                "(id, order_id, user_id, game_id, days_total, sends_done, "
                "next_send_at, status, provider, created_at, updated_at) "
                "VALUES (?, ?, 4242, ?, 5, 4, 0, 'cancelled', "
                "'reserva2220', ?, ?)",
                (sub_id, 1000 + sub_id, game_id,
                 base_entrega, base_entrega),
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
        cancelados = {
            g: await db.get_autolike_subscription(sid)
            for sid, g in ((134, "18719979"), (135, "207546813"),
                           (136, "2202177540"))
        }
        await db.close()
        return segurados, subs, cancelados

    asyncio.run(monta())
    segurados, subs, cancelados = asyncio.run(restart())

    # Boot é no-op de cooldown: ninguém segurado.
    assert segurados == []
    for sub_id, game_id, _hora, restam in REENVIO_20_12:
        if restam:
            # ativa: fica na janela fixa 04:10, cooldown ativo NÃO empurra
            assert subs[sub_id]["next_send_at"] == W
            assert subs[sub_id]["status"] == "active"
        else:
            assert subs[sub_id]["next_send_at"] == 0
            assert subs[sub_id]["status"] == "completed"
    for cancelado in cancelados.values():
        assert cancelado["next_send_at"] == 0
        assert cancelado["status"] == "cancelled"


def test_finish_nao_empurra_pro_cooldown_nem_2220_nem_720(tmp_path):
    # finish com cooldown ativo gravado pro mesmo ID -> ambos agendam a
    # própria janela fixa (2220 04:10 / 720 06:10), sem empurrão.
    path = str(tmp_path / "bot.db")
    W2220 = next_autolike_window_epoch("reserva2220")
    # cooldown ATIVO que, no desenho antigo, empurraria o 2220 pra W2220+5min
    etapa = W2220 + 300 - (24 * 3600 + 120)

    async def cenario():
        db = Database(path)
        await db.connect()
        sub2220, _ = await db.create_autolike2220_subscription(
            401, 7, "181968177", 10)
        sub720, _ = await db.create_autolike720_subscription(
            402, 7, "181968177", 10)
        await registrar_cooldown(
            db.db, game_id="181968177", subscription_id=sub2220,
            etapa2000_entregue_em=etapa,
        )
        fim2220 = await db.finish_autolike2220_day(
            sub2220, dia_descontado=True, likes_sent=2075)
        fim720 = await db.finish_autolike720_day(
            sub720, dia_descontado=True, likes_sent=720)
        await db.close()
        return fim2220, fim720

    fim2220, fim720 = asyncio.run(cenario())
    # 2220: janela fixa 04:10, cooldown ignorado (não é empurrado).
    assert fim2220["next_send_at"] == next_autolike_window_epoch("reserva2220")
    h2220 = datetime.fromtimestamp(fim2220["next_send_at"], TZ_BRT)
    assert (h2220.hour, h2220.minute) == (4, 10)
    # 720: janela fixa 06:10.
    assert fim720["next_send_at"] == next_autolike_window_epoch("kasane720")
    h720 = datetime.fromtimestamp(fim720["next_send_at"], TZ_BRT)
    assert (h720.hour, h720.minute) == (6, 10)
