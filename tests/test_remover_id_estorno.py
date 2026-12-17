"""Remover ID (cliente/dono) com estorno + corte dos vencidos (mock)."""
from __future__ import annotations

import asyncio
import os
import time

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")

from app.database import Database
from app.handlers import common

USER = 777
GAME = "639569352"


def run(coro):
    return asyncio.run(coro)


async def _db(tmp_path):
    db = Database(str(tmp_path / "bot.db"))
    await db.connect()
    return db


async def _paid_sub(db, *, provider="reserva2220", days=10, amount="100.00",
                    done=0, user=USER, game=GAME, code="autolike2220"):
    order_id = await db.create_order(user, code, game, amount, plan_days=days)
    await db.update_order_status(order_id, "active")
    create = {
        "reserva2220": db.create_autolike2220_subscription,
        "kasane720": db.create_autolike720_subscription,
        "ffhub": db.create_ffhub_autolike_subscription,
        "autosystem": db.create_autosystem_autolike_subscription,
    }[provider]
    result = await create(order_id, user, game, days)
    sub_id = int(result[0]) if isinstance(result, (tuple, list)) else int(result)
    if done:
        await db.db.execute(
            "UPDATE ffhub_autolike_subscriptions SET sends_done = ?, "
            "next_send_at = ? WHERE id = ?",
            (done, int(time.time()) - 10, sub_id),
        )
        await db.db.commit()
    return sub_id, order_id


def test_estorno_exato_normal_dia_enviado_fora(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        # 10 dias a R$10/dia, 3 enviados (inclui hoje) -> estorna 7 x R$10.
        sub_id, _ = await _paid_sub(db, done=3)
        quote = await db.autolike_refund_quote(sub_id)
        assert quote["days_left"] == 7
        assert quote["refund_days"] == 7
        assert quote["refund_cents"] == 7000
        result = await db.remove_autolike_subscription(
            sub_id, removed_by="client", actor_user_id=USER
        )
        assert result["refund_cents"] == 7000
        assert await db.get_balance_cents(USER) == 7000
        sub = await db.get_autolike_subscription(sub_id)
        assert sub["status"] == "cancelled" and sub["next_send_at"] == 0
        assert not await db.is_autolike_active(sub_id)
        txs = await db.wallet_transactions(USER)
        assert txs[0]["kind"] == "autolike_refund"
        assert txs[0]["amount_cents"] == 7000
        await db.close()

    run(cenario())


def test_estorno_revendedor_preco_com_desconto_e_recompra_media(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        # Revendedor: 10 dias 2220 a R$8/dia = R$80; recompra +10 dias a
        # R$10/dia = R$100. Média ponderada R$9/dia. Feitos 5 -> restam 15
        # pagos -> estorno 15 x R$9 = R$135.
        sub_id, _ = await _paid_sub(db, amount="80.00", done=5)
        order2 = await db.create_order(USER, "autolike2220", GAME, "100.00",
                                       plan_days=10)
        await db.update_order_status(order2, "active")
        same_id, merged = await db.create_autolike2220_subscription(
            order2, USER, GAME, 10
        )
        assert merged and same_id == sub_id
        quote = await db.autolike_refund_quote(sub_id)
        assert quote["paid_days"] == 20 and quote["paid_cents"] == 18000
        assert quote["refund_days"] == 15
        assert quote["refund_cents"] == 13500
        await db.close()

    run(cenario())


def test_bonus_do_dono_nao_vira_saldo(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        sub_id, _ = await _paid_sub(db, days=7, amount="70.00", done=7)
        await db.extend_autolike_subscription(sub_id, 3)  # bônus grátis
        quote = await db.autolike_refund_quote(sub_id)
        assert quote["days_left"] == 3
        assert quote["refund_days"] == 0 and quote["refund_cents"] == 0
        result = await db.remove_autolike_subscription(
            sub_id, removed_by="owner", actor_user_id=1
        )
        assert result["refund_cents"] == 0
        assert await db.get_balance_cents(USER) == 0
        await db.close()

    run(cenario())


def test_duplo_toque_sem_estorno_duplo(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        sub_id, _ = await _paid_sub(db, days=5, amount="50.00", done=1)
        first = await db.remove_autolike_subscription(
            sub_id, removed_by="client", actor_user_id=USER
        )
        second = await db.remove_autolike_subscription(
            sub_id, removed_by="client", actor_user_id=USER
        )
        assert first["refund_cents"] == 4000
        assert second["already_removed"] and second["refund_cents"] == 0
        assert await db.get_balance_cents(USER) == 4000
        await db.close()

    run(cenario())


def test_dono_remove_todos_planos_com_estorno(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        await _paid_sub(db, provider="autosystem", days=10, amount="3.00",
                        done=0, code="autolike220")
        await _paid_sub(db, provider="ffhub", days=10, amount="30.00",
                        done=2, code="autolike500")
        removed = await db.cancel_autolike_by_uid(GAME, actor_user_id=1)
        assert len(removed) == 2
        assert sum(r["refund_cents"] for r in removed) == 300 + 2400
        assert await db.get_balance_cents(USER) == 2700
        await db.close()

    run(cenario())


def test_vencido_nao_entra_em_nenhuma_rodada(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        ids = {}
        for provider, code in (
            ("autosystem", "autolike220"), ("ffhub", "autolike500"),
            ("kasane720", "autolike720"), ("reserva2220", "autolike2220"),
        ):
            sub_id, _ = await _paid_sub(
                db, provider=provider, days=2, amount="20.00", done=2, code=code
            )
            ids[provider] = sub_id
            assert not await db.is_autolike_active(sub_id)
        assert await db.due_autosystem_autolikes() == []
        assert await db.due_ffhub_autolikes() == []
        assert await db.due_autolike720() == []
        assert await db.due_autolike2220() == []
        # Restart: sweep do boot encerra vencidas ativas.
        await db.close()
        db2 = Database(str(tmp_path / "bot.db"))
        await db2.connect()
        for sub_id in ids.values():
            sub = await db2.get_autolike_subscription(sub_id)
            assert sub["status"] == "completed" and sub["next_send_at"] == 0
        await db2.close()

    run(cenario())


def test_ultimo_dia_envia_uma_vez_e_encerra(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        sub_id, _ = await _paid_sub(db, provider="ffhub", days=1,
                                    amount="3.00", code="autolike500")
        await db.db.execute(
            "UPDATE ffhub_autolike_subscriptions SET next_send_at = ? WHERE id = ?",
            (int(time.time()) - 10, sub_id),
        )
        await db.db.commit()
        assert [s["id"] for s in await db.due_ffhub_autolikes()] == [sub_id]
        updated = await db.complete_ffhub_autolike_send(
            sub_id, nickname="Joker", likes_before=10, likes_after=510,
            likes_sent=500,
        )
        assert updated["status"] == "completed"
        assert updated["sends_done"] == 1 and updated["next_send_at"] == 0
        assert await db.due_ffhub_autolikes() == []
        await db.close()

    run(cenario())


def test_removido_nao_envia_e_detalhe_tem_botao(tmp_path):
    async def cenario():
        db = await _db(tmp_path)
        sub_id, _ = await _paid_sub(db, days=5, amount="50.00")
        sub = await db.get_autolike_subscription(sub_id)
        _text, markup = common.format_send_detail(sub, [], "pt", 0)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert f"menu:rmask:{sub_id}" in callbacks
        await db.remove_autolike_subscription(
            sub_id, removed_by="client", actor_user_id=USER
        )
        await db.db.execute(
            "UPDATE ffhub_autolike_subscriptions SET next_send_at = ? WHERE id = ?",
            (int(time.time()) - 10, sub_id),
        )
        await db.db.commit()
        assert await db.due_autolike2220() == []
        subs = await db.autolike_subscriptions_for(user_id=USER)
        assert subs[0]["refund_cents"] == 5000
        text, markup = common.format_send_detail(subs[0], [], "es", 0)
        assert "Reembolso" in text and "50,00" in text
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert f"menu:rmask:{sub_id}" not in callbacks
        await db.close()

    run(cenario())
