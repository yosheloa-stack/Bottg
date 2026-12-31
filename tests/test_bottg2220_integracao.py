"""Integração 2220: dedupe de plano, boot remarca pra janela 04:10, preço/config."""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime

import pytest

from app.database.db import (
    BRAZIL_TZ,
    Database,
    autolike2220_due_epoch,
    next_autolike2220_send_epoch,
)


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "bot.db"))
    run(database.connect())
    yield database
    run(database.close())


def test_horario_2220_0410():
    # 2026-12-15 03:00 BRT -> hoje 04:10; 10:00 BRT -> amanhã 04:10
    manha = int(datetime(2026, 12, 15, 3, 0, tzinfo=BRAZIL_TZ).timestamp())
    tarde = int(datetime(2026, 12, 15, 10, 0, tzinfo=BRAZIL_TZ).timestamp())
    assert datetime.fromtimestamp(next_autolike2220_send_epoch(manha), BRAZIL_TZ).hour == 4
    assert datetime.fromtimestamp(next_autolike2220_send_epoch(manha), BRAZIL_TZ).minute == 10
    assert datetime.fromtimestamp(next_autolike2220_send_epoch(manha), BRAZIL_TZ).day == 15
    assert datetime.fromtimestamp(next_autolike2220_send_epoch(tarde), BRAZIL_TZ).day == 16
    assert datetime.fromtimestamp(autolike2220_due_epoch(tarde), BRAZIL_TZ).day == 15


def test_recompra_mesmo_id_soma_dias_sem_duplicar(db):
    async def cenario():
        sub1, merged1 = await db.create_autolike2220_subscription(101, 7, "123456", 7)
        sub2, merged2 = await db.create_autolike2220_subscription(102, 7, "123456", 3)
        # retry do mesmo pedido não soma de novo
        sub3, merged3 = await db.create_autolike2220_subscription(102, 7, "123456", 3)
        row = await db.get_autolike_subscription(sub1)
        return sub1, merged1, sub2, merged2, sub3, merged3, row

    sub1, merged1, sub2, merged2, sub3, merged3, row = run(cenario())
    assert merged1 is False
    assert sub2 == sub1 and merged2 is True
    assert sub3 == sub1 and merged3 is False
    assert row["days_total"] == 10
    assert row["provider"] == "reserva2220"


def test_boot_remarca_2220_para_janela_0410_idempotente(tmp_path):
    path = str(tmp_path / "bot.db")

    async def cenario():
        database = Database(path)
        await database.connect()
        sub_id, _ = await database.create_autolike2220_subscription(201, 7, "999", 5)
        antes = (await database.get_autolike_subscription(sub_id))["next_send_at"]
        await database.close()
        # restart: connect() remarca assinaturas ativas pra próxima janela
        # fixa (04:10 do 2220). Pra assinatura nova (ainda não vencida) é
        # estável: cai na mesma janela futura, sem duplicar nem catch-up.
        database2 = Database(path)
        await database2.connect()
        depois = (await database2.get_autolike_subscription(sub_id))["next_send_at"]
        await database2.close()
        return antes, depois

    antes, depois = run(cenario())
    assert depois == antes
    hora = datetime.fromtimestamp(depois, BRAZIL_TZ)
    assert (hora.hour, hora.minute) == (4, 10)


def test_boot_remarca_vencida_para_proximo_dia_sem_catch_up(tmp_path):
    # Núcleo do "sem catch-up": assinatura com next_send_at no passado
    # (bot ficou fora na janela) é empurrada pra próxima janela FUTURA no
    # boot — nunca dispara atrasada no mesmo instante do restart.
    path = str(tmp_path / "bot.db")

    async def cenario():
        database = Database(path)
        await database.connect()
        sub_id, _ = await database.create_autolike2220_subscription(202, 7, "888", 5)
        # Simula janela perdida: joga next_send_at pra 2 dias atrás.
        passado = int(time.time()) - 2 * 24 * 3600
        await database.db.execute(
            "UPDATE ffhub_autolike_subscriptions SET next_send_at = ? WHERE id = ?",
            (passado, sub_id),
        )
        await database.db.commit()
        await database.close()
        # restart
        database2 = Database(path)
        await database2.connect()
        depois = (await database2.get_autolike_subscription(sub_id))["next_send_at"]
        await database2.close()
        return passado, depois

    passado, depois = run(cenario())
    agora = int(time.time())
    assert depois > agora          # empurrada pro futuro, não fica vencida
    assert depois > passado
    hora = datetime.fromtimestamp(depois, BRAZIL_TZ)
    assert (hora.hour, hora.minute) == (4, 10)   # janela fixa do 2220


def test_finish_dia_so_desconta_com_entrega(db):
    async def cenario():
        sub_id, _ = await db.create_autolike2220_subscription(301, 7, "555", 2)
        falhou = await db.finish_autolike2220_day(sub_id, dia_descontado=False)
        ok = await db.finish_autolike2220_day(
            sub_id, dia_descontado=True, nickname="Nick",
            likes_before=100, likes_after=2268, likes_sent=2168,
        )
        hist = await db.autolike_history(sub_id)
        return falhou, ok, hist

    falhou, ok, hist = run(cenario())
    assert falhou["sends_done"] == 0
    assert ok["sends_done"] == 1
    assert len(hist) == 1 and hist[0]["likes_sent"] == 2168


def test_config_2220_preco_e_like_220(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "x")
    monkeypatch.setenv("LIKES_API_KEY", "x")
    monkeypatch.delenv("PRICE_AUTOLIKE2220_DAY", raising=False)
    monkeypatch.delenv("WEBHOOK_PUBLIC_URL", raising=False)
    from app.config import load_config

    config = load_config()
    assert config.likes_quantity == 220
    assert str(config.products["autolike2220"].price) == "14.00"
    assert config.products["autolike2220"].delivery == "autolike2220"
    # sem default silencioso de webhook
    assert config.webhook_public_url == ""


def test_payment_id_unico(db):
    async def cenario():
        await db.create_order(user_id=1, product_code="passe", game_id="1", amount="4.00")
        await db.create_order(user_id=2, product_code="passe", game_id="2", amount="4.00")
        await db.set_order_payment(1, "pay-123")
        try:
            await db.set_order_payment(2, "pay-123")
            return "sem-erro"
        except Exception:
            return "duplicado-recusado"

    assert run(cenario()) == "duplicado-recusado"
