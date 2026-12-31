"""Acesso ao banco de dados (SQLite assíncrono)."""
from __future__ import annotations

import asyncio
import functools
import os
import time
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    product_code  TEXT NOT NULL,
    game_id       TEXT NOT NULL,
    amount        TEXT NOT NULL,
    payment_id    TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending | paid | delivered | failed | expired
    delivery_info TEXT,
    plan_days     INTEGER NOT NULL DEFAULT 0,
    metadata      TEXT NOT NULL DEFAULT '{}',
    paid_with     TEXT NOT NULL DEFAULT 'pix',
    payment_chat_id INTEGER,
    payment_message_id INTEGER,
    purchase_announced INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_payment_id ON orders(payment_id);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);

CREATE TABLE IF NOT EXISTS product_settings (
    code   TEXT PRIMARY KEY,
    price  TEXT,               -- preço em BRL (override do catálogo)
    stock  INTEGER NOT NULL DEFAULT -1  -- -1 = ilimitado; 0 = esgotado
);

CREATE TABLE IF NOT EXISTS like_cooldowns (
    user_id       INTEGER PRIMARY KEY,
    last_sent_at  INTEGER NOT NULL DEFAULT 0,
    lock_until    INTEGER NOT NULL DEFAULT 0
);

-- Histórico dos envios grátis do /like (limite de N por semana).
CREATE TABLE IF NOT EXISTS like_free_sends (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER NOT NULL,
    sent_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_like_free_sends_user ON like_free_sends(user_id, sent_at);

CREATE TABLE IF NOT EXISTS ffhub_autolike_subscriptions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL,
    game_id       TEXT NOT NULL,
    days_total    INTEGER NOT NULL,
    sends_done    INTEGER NOT NULL DEFAULT 0,
    next_send_at  INTEGER NOT NULL,
    last_sent_at  INTEGER,
    status        TEXT NOT NULL DEFAULT 'active',
    last_result   TEXT,
    notify_chat_id INTEGER,
    notify_thread_id INTEGER,
    provider      TEXT NOT NULL DEFAULT 'ffhub',
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ffhub_autolike_due
ON ffhub_autolike_subscriptions(status, next_send_at);

CREATE TABLE IF NOT EXISTS ffhub_autolike_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL,
    game_id         TEXT NOT NULL,
    nickname        TEXT,
    likes_before    INTEGER,
    likes_after     INTEGER,
    likes_sent      INTEGER NOT NULL DEFAULT 0,
    raw_result      TEXT,
    sent_at         INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ffhub_autolike_history_sub
ON ffhub_autolike_history(subscription_id, sent_at);

CREATE INDEX IF NOT EXISTS idx_ffhub_autolike_history_uid
ON ffhub_autolike_history(game_id, sent_at);

CREATE TABLE IF NOT EXISTS wallets (
    user_id       INTEGER PRIMARY KEY,
    balance_cents INTEGER NOT NULL DEFAULT 0,
    updated_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS wallet_transactions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    order_id     INTEGER,
    description  TEXT,
    purpose      TEXT,
    created_at   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wallet_tx_user
ON wallet_transactions(user_id, created_at);

-- Idempotência de crédito é POR FINALIDADE (purpose), não por pedido:
-- recarga (topup), estorno parcial (refund_partial) e estorno do
-- restante (refund) do mesmo pedido coexistem; repetir a mesma
-- finalidade não credita de novo. O índice único
-- idx_wallet_credit_order_purpose é criado em connect(), depois da
-- migração da coluna em bancos antigos.

CREATE TABLE IF NOT EXISTS resellers (
    user_id      INTEGER PRIMARY KEY,
    order_id     INTEGER,
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_rentals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL UNIQUE,
    user_id     INTEGER NOT NULL,
    chat_id     INTEGER,
    status      TEXT NOT NULL DEFAULT 'awaiting_group',
    starts_at   INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bot_rentals_user
ON bot_rentals(user_id, status, expires_at);

CREATE TABLE IF NOT EXISTS gift_cards (
    code          TEXT PRIMARY KEY,
    amount_cents  INTEGER NOT NULL,
    max_uses      INTEGER NOT NULL DEFAULT 1,
    uses_count    INTEGER NOT NULL DEFAULT 0,
    created_by    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL DEFAULT 0,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS gift_card_redemptions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT NOT NULL,
    user_id      INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    redeemed_at  INTEGER NOT NULL,
    UNIQUE(code, user_id)
);

CREATE INDEX IF NOT EXISTS idx_gift_card_redemptions_user
ON gift_card_redemptions(user_id, redeemed_at);

CREATE TABLE IF NOT EXISTS customer_pending_inputs (
    user_id     INTEGER PRIMARY KEY,
    action      TEXT NOT NULL,
    value       TEXT NOT NULL DEFAULT '',
    expires_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS owner_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS vip_users (
    user_id       INTEGER PRIMARY KEY,
    expires_at    INTEGER NOT NULL DEFAULT 0,
    added_by      INTEGER NOT NULL,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vip_expires ON vip_users(expires_at);

CREATE TABLE IF NOT EXISTS vip2_users (
    user_id       INTEGER PRIMARY KEY,
    expires_at    INTEGER NOT NULL DEFAULT 0,
    added_by      INTEGER NOT NULL,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vip2_expires ON vip2_users(expires_at);

CREATE TABLE IF NOT EXISTS vip2_cooldowns (
    user_id       INTEGER PRIMARY KEY,
    last_sent_at  INTEGER NOT NULL DEFAULT 0,
    lock_until    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS like2_credits (
    user_id       INTEGER PRIMARY KEY,
    credits       INTEGER NOT NULL DEFAULT 0,
    added_by      INTEGER NOT NULL DEFAULT 0,
    updated_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_groups (
    chat_id     INTEGER PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    username    TEXT NOT NULL DEFAULT '',
    added_by    INTEGER,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS binance_emails (
    email_key   TEXT PRIMARY KEY,
    order_id    INTEGER,
    result      TEXT NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,              -- vip | vip2 | rental
    user_id       INTEGER NOT NULL,
    username      TEXT,                       -- @ do Telegram no momento do pagamento
    first_name    TEXT,
    amount_cents  INTEGER NOT NULL DEFAULT 0,
    days          INTEGER NOT NULL DEFAULT 0, -- 0 = permanente
    expires_at    INTEGER NOT NULL DEFAULT 0, -- validade após o pagamento
    method        TEXT NOT NULL DEFAULT 'manual',  -- manual | pix | balance
    order_id      INTEGER UNIQUE,
    ref_id        INTEGER,                    -- ex.: id da licença de aluguel
    note          TEXT,
    created_by    INTEGER,
    created_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_payments_kind ON payments(kind, created_at);

-- Pedidos que somaram dias numa assinatura existente (recompra mesmo ID):
-- retry do mesmo pedido nunca soma de novo.
CREATE TABLE IF NOT EXISTS payment_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,
    event      TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payment_events_order
ON payment_events(order_id, created_at);

CREATE TABLE IF NOT EXISTS autolike_merged_orders (
    order_id        INTEGER PRIMARY KEY,
    subscription_id INTEGER NOT NULL,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id, created_at);

-- Remoção de ID do Auto Like (cliente ou dono) com estorno dos dias
-- restantes pagos pro saldo. Histórico preservado; uma linha por remoção.
CREATE TABLE IF NOT EXISTS autolike_removals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    game_id         TEXT NOT NULL,
    provider        TEXT NOT NULL DEFAULT '',
    removed_by      TEXT NOT NULL DEFAULT 'client',  -- client | owner
    actor_user_id   INTEGER,
    days_left       INTEGER NOT NULL DEFAULT 0,
    refund_days     INTEGER NOT NULL DEFAULT 0,
    refund_cents    INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_autolike_removals_sub
ON autolike_removals(subscription_id, created_at);
"""


BRAZIL_TZ = ZoneInfo("America/Sao_Paulo")
# Horário fixo (Brasília) de entrega de cada Auto Like — uma janela única
# por dia, por modalidade. Sem catch-up e sem retry no mesmo dia: se não
# enviar na janela (bot fora, cooldown, falha, 0 likes), fica para a janela
# do dia seguinte. Nunca repete envio no mesmo dia.
AUTOLIKE_WINDOWS: dict[str, tuple[int, int]] = {
    "autosystem": (4, 0),     # Auto Like 220  -> 04:00
    "ffhub": (5, 0),          # Auto Like 500  -> 05:00
    "reserva2220": (4, 10),   # Auto Like 2220 -> 04:10
    "kasane720": (6, 10),     # Auto Like 720  -> 06:10
}
# Provider desconhecido/legado (ex.: 2.000 reservado antigo, relatórios): 04:10.
AUTOLIKE_DEFAULT_WINDOW: tuple[int, int] = (4, 10)


def _autolike_window(provider: str | None) -> tuple[int, int]:
    return AUTOLIKE_WINDOWS.get(str(provider or ""), AUTOLIKE_DEFAULT_WINDOW)


def next_autolike_window_epoch(
    provider: str | None = None, now_ts: int | None = None
) -> int:
    """Próxima janela fixa do provider, estritamente depois de agora.

    Se a janela de hoje ainda não passou, devolve hoje; se já passou (ou é
    agora), devolve o dia seguinte. É isto que garante "sem catch-up": um
    envio perdido nunca dispara atrasado — cai na janela do dia seguinte.
    """
    now = datetime.fromtimestamp(int(now_ts or time.time()), BRAZIL_TZ)
    hour, minute = _autolike_window(provider)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return int(target.timestamp())


def autolike_window_due_epoch(
    provider: str | None = None, now_ts: int | None = None
) -> int:
    """Janela de hoje do provider (compra antes da janela entra hoje)."""
    now = datetime.fromtimestamp(int(now_ts or time.time()), BRAZIL_TZ)
    hour, minute = _autolike_window(provider)
    return int(
        now.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
    )


# Compat: nomes antigos. next_autolike_send_epoch = janela legada 04:10
# (2.000 reservado antigo e telas de relatório). As modalidades 220/500/
# 2220/720 passam o provider explicitamente via next_autolike_window_epoch.
def next_autolike_send_epoch(now_ts: int | None = None) -> int:
    return next_autolike_window_epoch(None, now_ts)


def next_autolike2220_send_epoch(now_ts: int | None = None) -> int:
    return next_autolike_window_epoch("reserva2220", now_ts)


def autolike2220_due_epoch(now_ts: int | None = None) -> int:
    return autolike_window_due_epoch("reserva2220", now_ts)


def _serialized(method):
    """Uma transação por vez: a conexão é única e o SQLite não aceita
    BEGIN dentro de outra transação aberta (dois /like ao mesmo tempo)."""

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        async with self._tx_lock:
            return await method(self, *args, **kwargs)

    return wrapper


class Database:
    def __init__(self, path: str) -> None:
        self._path = path
        self._db: Optional[aiosqlite.Connection] = None
        self._tx_lock = asyncio.Lock()
        self.tentativas_2220_analise: list[dict[str, Any]] = []
        self.tentativas_720_analise: list[dict[str, Any]] = []
        self.cooldown_2220_segurados: list[dict[str, Any]] = []

    async def _begin(self) -> None:
        """BEGIN IMMEDIATE mesmo se outra escrita deixou uma transação implícita aberta."""
        for _ in range(5):
            try:
                await self.db.execute("BEGIN IMMEDIATE")
                return
            except aiosqlite.OperationalError as exc:
                if "within a transaction" not in str(exc):
                    raise
                await self.db.commit()
        await self.db.execute("BEGIN IMMEDIATE")

    async def connect(self) -> None:
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)

        # Carteira: finalidade do crédito (purpose) + índice por
        # finalidade. Banco antigo tinha índice único só por pedido,
        # que bloqueava estorno depois de recarga e o restante depois
        # de estorno parcial: derruba o antigo e classifica o histórico.
        async with self._db.execute(
            "PRAGMA table_info(wallet_transactions)"
        ) as cur:
            wallet_columns = {str(row["name"]) for row in await cur.fetchall()}
        if "purpose" not in wallet_columns:
            await self._db.execute(
                "ALTER TABLE wallet_transactions ADD COLUMN purpose TEXT"
            )
        await self._db.execute(
            """
            UPDATE wallet_transactions
            SET purpose = CASE
                WHEN kind != 'credit' THEN kind
                WHEN description LIKE '%parcial%' THEN 'refund_partial'
                WHEN description LIKE 'Estorno%' THEN 'refund'
                WHEN description LIKE 'Recarga%' THEN 'topup'
                ELSE 'credit'
            END
            WHERE purpose IS NULL OR purpose = ''
            """
        )
        await self._db.execute("DROP INDEX IF EXISTS idx_wallet_credit_order")
        try:
            await self._db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "idx_wallet_credit_order_purpose "
                "ON wallet_transactions(order_id, purpose) "
                "WHERE order_id IS NOT NULL AND kind = 'credit' "
                "AND purpose IS NOT NULL AND purpose != ''"
            )
        except Exception:  # noqa: BLE001 - duplicado legado não trava o boot
            pass

        # Migração leve para bancos já existentes na Square.
        async with self._db.execute(
            "PRAGMA table_info(ffhub_autolike_subscriptions)"
        ) as cur:
            columns = {str(row["name"]) for row in await cur.fetchall()}
        if "notify_chat_id" not in columns:
            await self._db.execute(
                "ALTER TABLE ffhub_autolike_subscriptions "
                "ADD COLUMN notify_chat_id INTEGER"
            )
        if "notify_thread_id" not in columns:
            await self._db.execute(
                "ALTER TABLE ffhub_autolike_subscriptions "
                "ADD COLUMN notify_thread_id INTEGER"
            )
        if "provider" not in columns:
            await self._db.execute(
                "ALTER TABLE ffhub_autolike_subscriptions "
                "ADD COLUMN provider TEXT NOT NULL DEFAULT 'ffhub'"
            )
        if "region" not in columns:
            await self._db.execute(
                "ALTER TABLE ffhub_autolike_subscriptions "
                "ADD COLUMN region TEXT"
            )

        # Sem catch-up: no boot, toda assinatura ativa é remarcada para a
        # PRÓXIMA janela fixa da sua modalidade (hoje se ainda não passou,
        # senão amanhã) — 220=04:00, 500=05:00, 2220=04:10, 720=06:10. Um
        # envio perdido enquanto o bot estava fora nunca dispara atrasado:
        # fica para a janela do dia seguinte. Cooldown desativado: nada é
        # empurrado para além da janela fixa.
        now_ts = int(time.time())
        await self._db.execute(
            """
            UPDATE ffhub_autolike_subscriptions
            SET next_send_at = CASE provider
                    WHEN 'autosystem'  THEN ?
                    WHEN 'ffhub'       THEN ?
                    WHEN 'reserva2220' THEN ?
                    WHEN 'kasane720'   THEN ?
                    ELSE ?
                END,
                updated_at = ?
            WHERE status = 'active' AND next_send_at > 0
            """,
            (
                next_autolike_window_epoch("autosystem", now_ts),
                next_autolike_window_epoch("ffhub", now_ts),
                next_autolike_window_epoch("reserva2220", now_ts),
                next_autolike_window_epoch("kasane720", now_ts),
                next_autolike_window_epoch(None, now_ts),
                now_ts,
            ),
        )

        # payment_id único: um pagamento MP não pode pertencer a dois pedidos.
        # Se o banco vivo já tiver duplicado, não derruba o boot: mantém o
        # índice comum e o tratamento de duplicado no código.
        try:
            await self._db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_payment_id_unique "
                "ON orders(payment_id) "
                "WHERE payment_id IS NOT NULL AND payment_id != ''"
            )
        except Exception:  # noqa: BLE001 - duplicado legado não pode travar o bot
            pass

        async with self._db.execute("PRAGMA table_info(orders)") as cur:
            order_columns = {str(row["name"]) for row in await cur.fetchall()}
        if "plan_days" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN plan_days INTEGER NOT NULL DEFAULT 0"
            )
        if "metadata" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'"
            )
        if "paid_with" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN paid_with TEXT NOT NULL DEFAULT 'pix'"
            )
        if "payment_chat_id" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN payment_chat_id INTEGER"
            )
        if "payment_message_id" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN payment_message_id INTEGER"
            )
        if "purchase_announced" not in order_columns:
            await self._db.execute(
                "ALTER TABLE orders ADD COLUMN purchase_announced INTEGER NOT NULL DEFAULT 0"
            )

        # Envios grátis feitos antes do histórico contam na semana atual.
        async with self._db.execute("SELECT 1 FROM like_free_sends LIMIT 1") as cur:
            has_free_sends = await cur.fetchone() is not None
        if not has_free_sends:
            await self._db.execute(
                """
                INSERT INTO like_free_sends (user_id, sent_at)
                SELECT user_id, last_sent_at FROM like_cooldowns
                WHERE last_sent_at > ?
                """,
                (now_ts - self.LIKE_WINDOW_SECONDS,),
            )

        async with self._db.execute("PRAGMA table_info(users)") as cur:
            user_columns = {str(row["name"]) for row in await cur.fetchall()}
        if "language" not in user_columns:
            await self._db.execute("ALTER TABLE users ADD COLUMN language TEXT")
        if "updated_at" not in user_columns:
            await self._db.execute("ALTER TABLE users ADD COLUMN updated_at INTEGER")
        await self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_username "
            "ON users(username COLLATE NOCASE)"
        )

        # Aluguéis pagos antes do controle de pagamentos entram no histórico
        # (uma única vez; os novos são registrados na entrega).
        async with self._db.execute(
            "SELECT 1 FROM owner_settings WHERE key = 'payments_backfill_v1'"
        ) as cur:
            already_backfilled = await cur.fetchone() is not None
        if not already_backfilled:
            await self._backfill_rental_payments()

        # Auto Like 2220/720: tabela de tentativas + restart no meio do
        # envio vira análise (nunca re-dispara). Afetadas ficam pra
        # alertar o dono.
        try:
            from app.services.autolike2220 import (
                ensure_schema as _ensure_2220,
                recuperar_processando as _recuperar_2220,
            )

            # ensure_schema cria as tabelas do 2220. Cooldown desativado:
            # o boot não segura mais nenhuma assinatura (retorna []).
            self.cooldown_2220_segurados = await _ensure_2220(self._db)
            self.tentativas_2220_analise = await _recuperar_2220(
                self._db, agora_ts=int(time.time())
            )
        except Exception:  # noqa: BLE001 - 2220 não pode travar o boot
            self.tentativas_2220_analise = []
            self.cooldown_2220_segurados = []
        try:
            from app.services.autolike720 import (
                ensure_schema as _ensure_720,
                recuperar_processando as _recuperar_720,
            )

            await _ensure_720(self._db)
            self.tentativas_720_analise = await _recuperar_720(
                self._db, agora_ts=int(time.time())
            )
        except Exception:  # noqa: BLE001 - 720 não pode travar o boot
            self.tentativas_720_analise = []

        # Corte dos vencidos: assinatura ativa que já fez todos os dias
        # encerra no boot e nunca mais entra em rodada (todas modalidades).
        cur = await self._db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET status = 'completed', next_send_at = 0, updated_at = ? "
            "WHERE status = 'active' AND sends_done >= days_total",
            (int(time.time()),),
        )
        self.expired_swept = int(cur.rowcount or 0)
        await self._db.commit()

    async def _backfill_rental_payments(self) -> None:
        assert self._db is not None
        await self._db.execute(
            """
            INSERT OR IGNORE INTO payments
                (kind, user_id, username, first_name, amount_cents, days,
                 expires_at, method, order_id, ref_id, note, created_at)
            SELECT 'rental', r.user_id, u.username, u.first_name,
                   CAST(ROUND(CAST(o.amount AS REAL) * 100) AS INTEGER),
                   CAST((r.expires_at - r.starts_at) / 86400 AS INTEGER),
                   r.expires_at, COALESCE(o.paid_with, 'pix'), r.order_id, r.id,
                   'importado', r.created_at
            FROM bot_rentals r
            JOIN orders o ON o.id = r.order_id
            LEFT JOIN users u ON u.user_id = r.user_id
            """
        )
        # VIPs comprados pela loja antes do controle.
        await self._db.execute(
            """
            INSERT OR IGNORE INTO payments
                (kind, user_id, username, first_name, amount_cents, days,
                 expires_at, method, order_id, note, created_at)
            SELECT 'vip', o.user_id, u.username, u.first_name,
                   CAST(ROUND(CAST(o.amount AS REAL) * 100) AS INTEGER),
                   COALESCE(o.plan_days, 30),
                   o.updated_at + COALESCE(NULLIF(o.plan_days, 0), 30) * 86400,
                   COALESCE(o.paid_with, 'pix'), o.id, 'importado', o.updated_at
            FROM orders o
            LEFT JOIN users u ON u.user_id = o.user_id
            WHERE o.product_code = 'vip_access' AND o.status = 'delivered'
            """
        )
        await self._db.execute(
            "INSERT OR REPLACE INTO owner_settings (key, value, updated_at) "
            "VALUES ('payments_backfill_v1', '1', ?)",
            (int(time.time()),),
        )

    # ----- Grupos onde o bot está -----
    async def upsert_bot_group(
        self,
        chat_id: int,
        title: str,
        username: str = "",
        added_by: int | None = None,
    ) -> None:
        """Registra/reativa um grupo onde o bot está presente."""
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO bot_groups
                (chat_id, title, username, added_by, active, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = CASE WHEN excluded.title != '' THEN excluded.title
                             ELSE bot_groups.title END,
                username = excluded.username,
                added_by = COALESCE(excluded.added_by, bot_groups.added_by),
                active = 1,
                updated_at = excluded.updated_at
            """,
            (int(chat_id), title or "", username or "", added_by, now, now),
        )
        await self.db.commit()

    async def deactivate_bot_group(self, chat_id: int) -> None:
        await self.db.execute(
            "UPDATE bot_groups SET active = 0, updated_at = ? WHERE chat_id = ?",
            (int(time.time()), int(chat_id)),
        )
        await self.db.commit()

    async def list_bot_groups(self, active_only: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM bot_groups"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY created_at ASC"
        async with self.db.execute(query) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def count_bot_groups(self) -> tuple[int, int]:
        async with self.db.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(active), 0) AS ativos FROM bot_groups"
        ) as cur:
            row = await cur.fetchone()
        return (int(row["ativos"]), int(row["total"])) if row else (0, 0)

    async def known_group_chat_ids(self) -> set[int]:
        """IDs de grupos que já apareceram em outras tabelas (aluguel, autolike, pedidos).

        Serve para descobrir grupos onde o bot entrou antes do registro existir.
        """
        queries = (
            "SELECT DISTINCT chat_id AS cid FROM bot_rentals WHERE chat_id < 0",
            "SELECT DISTINCT notify_chat_id AS cid FROM ffhub_autolike_subscriptions "
            "WHERE notify_chat_id < 0",
            "SELECT DISTINCT payment_chat_id AS cid FROM orders WHERE payment_chat_id < 0",
        )
        ids: set[int] = set()
        for query in queries:
            try:
                async with self.db.execute(query) as cur:
                    ids.update(int(r["cid"]) for r in await cur.fetchall())
            except Exception:  # noqa: BLE001
                continue
        return ids

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Database não conectado. Chame connect() primeiro.")
        return self._db

    # ----- Users -----
    async def upsert_user(
        self, user_id: int, username: str | None, first_name: str | None
    ) -> None:
        await self.db.execute(
            """
            INSERT INTO users (user_id, username, first_name, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name
            """,
            (user_id, username, first_name, int(time.time())),
        )
        await self.db.commit()

    async def get_user_id_by_username(self, username: str) -> int | None:
        """ID de quem já falou com o bot usando esse @ (sem diferenciar maiúsculas)."""
        async with self.db.execute(
            "SELECT user_id FROM users WHERE LOWER(username) = LOWER(?) "
            "ORDER BY created_at DESC LIMIT 1",
            (username.lstrip("@"),),
        ) as cur:
            row = await cur.fetchone()
        return int(row["user_id"]) if row else None

    async def get_user(self, user_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def find_user_by_username(self, username: str) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?) LIMIT 1",
            (username.lstrip("@"),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_user_language(self, user_id: int) -> str | None:
        async with self.db.execute(
            "SELECT language FROM users WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        return str(row["language"]) if row and row["language"] else None

    async def set_user_language(self, user_id: int, language: str) -> None:
        await self.db.execute(
            """
            INSERT INTO users (user_id, created_at, language)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET language = excluded.language
            """,
            (int(user_id), int(time.time()), language),
        )
        await self.db.commit()

    async def track_user(
        self, user_id: int, username: str | None, first_name: str | None
    ) -> None:
        """Salva/atualiza @username e nome sem mexer no idioma."""
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO users (user_id, username, first_name, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                updated_at = excluded.updated_at
            """,
            (int(user_id), username, first_name, now, now),
        )
        await self.db.commit()

    async def count_users(self) -> int:
        async with self.db.execute("SELECT COUNT(*) AS c FROM users") as cur:
            row = await cur.fetchone()
        return row["c"] if row else 0

    async def all_user_ids(self) -> list[int]:
        async with self.db.execute("SELECT user_id FROM users") as cur:
            rows = await cur.fetchall()
        return [r["user_id"] for r in rows]

    # ----- VIP -----
    async def set_vip(self, user_id: int, days: int, added_by: int) -> dict[str, Any]:
        """Ativa/renova VIP. days=0 significa permanente."""
        now = int(time.time())
        days = max(0, int(days))
        expires_at = 0 if days == 0 else now + days * 86400

        await self.db.execute(
            """
            INSERT INTO vip_users (user_id, expires_at, added_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                expires_at = excluded.expires_at,
                added_by = excluded.added_by,
                updated_at = excluded.updated_at
            """,
            (int(user_id), expires_at, int(added_by), now, now),
        )
        await self.db.commit()
        return {
            "user_id": int(user_id),
            "expires_at": expires_at,
            "added_by": int(added_by),
        }

    @_serialized
    async def extend_vip(self, user_id: int, days: int, added_by: int) -> dict[str, Any]:
        """Soma dias ao VIP atual (ou ativa um novo). days=0 = permanente.

        Definição única (havia duas; a segunda vencia e transformava
        0 em 1 dia). VIP já permanente continua permanente.
        """
        days = max(0, int(days))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT expires_at FROM vip_users WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()
            current = int(row["expires_at"]) if row else None
            if days == 0 or current == 0:
                expires_at = 0
            else:
                base = current if current and current > now else now
                expires_at = base + days * 86400
            await self.db.execute(
                """
                INSERT INTO vip_users (user_id, expires_at, added_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    added_by = excluded.added_by,
                    updated_at = excluded.updated_at
                """,
                (int(user_id), expires_at, int(added_by), now, now),
            )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        return {
            "user_id": int(user_id),
            "expires_at": expires_at,
            "added_by": int(added_by),
        }

    async def remove_vip(self, user_id: int) -> bool:
        cur = await self.db.execute(
            "DELETE FROM vip_users WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def get_vip(self, user_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM vip_users WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None

        data = dict(row)
        expires_at = int(data.get("expires_at") or 0)
        if expires_at and expires_at <= int(time.time()):
            await self.remove_vip(int(user_id))
            return None
        return data

    async def is_vip(self, user_id: int) -> bool:
        return await self.get_vip(user_id) is not None

    async def active_vips(self) -> list[dict[str, Any]]:
        now = int(time.time())
        await self.db.execute(
            "DELETE FROM vip_users WHERE expires_at > 0 AND expires_at <= ?",
            (now,),
        )
        await self.db.commit()
        async with self.db.execute(
            "SELECT * FROM vip_users ORDER BY expires_at = 0 DESC, expires_at ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def count_active_vips(self) -> int:
        return len(await self.active_vips())

    # ----- VIP2: acesso exclusivo ao /like2 direto -----
    async def set_vip2(self, user_id: int, days: int, added_by: int) -> dict[str, Any]:
        """Ativa/renova VIP2. days=0 significa permanente."""
        now = int(time.time())
        days = max(0, int(days))
        expires_at = 0 if days == 0 else now + days * 86400

        await self.db.execute(
            """
            INSERT INTO vip2_users (user_id, expires_at, added_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                expires_at = excluded.expires_at,
                added_by = excluded.added_by,
                updated_at = excluded.updated_at
            """,
            (int(user_id), expires_at, int(added_by), now, now),
        )
        await self.db.commit()
        return {
            "user_id": int(user_id),
            "expires_at": expires_at,
            "added_by": int(added_by),
        }

    async def remove_vip2(self, user_id: int) -> bool:
        cur = await self.db.execute(
            "DELETE FROM vip2_users WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def get_vip2(self, user_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM vip2_users WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None

        data = dict(row)
        expires_at = int(data.get("expires_at") or 0)
        if expires_at and expires_at <= int(time.time()):
            await self.remove_vip2(int(user_id))
            return None
        return data

    async def is_vip2(self, user_id: int) -> bool:
        return await self.get_vip2(user_id) is not None

    async def active_vip2s(self) -> list[dict[str, Any]]:
        now = int(time.time())
        await self.db.execute(
            "DELETE FROM vip2_users WHERE expires_at > 0 AND expires_at <= ?",
            (now,),
        )
        await self.db.commit()
        async with self.db.execute(
            "SELECT * FROM vip2_users ORDER BY expires_at = 0 DESC, expires_at ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def count_active_vip2s(self) -> int:
        return len(await self.active_vip2s())

    # ----- VIP2: 1 envio /like2 por usuário a cada 24 horas -----
    @_serialized
    async def acquire_vip2_slot(self, user_id: int) -> tuple[bool, int]:
        """Reserva uma tentativa do VIP2 sem consumir as 24h antes do sucesso."""
        now = int(time.time())
        cooldown = 24 * 60 * 60
        lock_seconds = 180

        await self._begin()
        try:
            async with self.db.execute(
                "SELECT last_sent_at, lock_until FROM vip2_cooldowns WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()

            last_sent_at = int(row["last_sent_at"]) if row else 0
            lock_until = int(row["lock_until"]) if row else 0

            remaining = (last_sent_at + cooldown) - now
            if remaining > 0:
                await self.db.commit()
                return False, remaining

            if lock_until > now:
                await self.db.commit()
                return False, max(1, lock_until - now)

            await self.db.execute(
                """
                INSERT INTO vip2_cooldowns (user_id, last_sent_at, lock_until)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    last_sent_at = excluded.last_sent_at,
                    lock_until = excluded.lock_until
                """,
                (int(user_id), last_sent_at, now + lock_seconds),
            )
            await self.db.commit()
            return True, 0
        except Exception:
            await self.db.rollback()
            raise

    @_serialized
    async def complete_vip2_slot(self, user_id: int) -> None:
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO vip2_cooldowns (user_id, last_sent_at, lock_until)
            VALUES (?, ?, 0)
            ON CONFLICT(user_id) DO UPDATE SET
                last_sent_at = excluded.last_sent_at,
                lock_until = 0
            """,
            (int(user_id), now),
        )
        await self.db.commit()

    @_serialized
    async def release_vip2_slot(self, user_id: int) -> None:
        await self.db.execute(
            "UPDATE vip2_cooldowns SET lock_until = 0 WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()

    # ----- LIKE2: envios liberados pelo dono (/liberarlike2) -----
    async def add_like2_credits(self, user_id: int, amount: int, added_by: int) -> int:
        """Soma envios de /like2 ao saldo do usuário e retorna o novo total."""
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO like2_credits (user_id, credits, added_by, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                credits = like2_credits.credits + excluded.credits,
                added_by = excluded.added_by,
                updated_at = excluded.updated_at
            """,
            (int(user_id), int(amount), int(added_by), now),
        )
        await self.db.commit()
        return await self.get_like2_credits(user_id)

    async def get_like2_credits(self, user_id: int) -> int:
        async with self.db.execute(
            "SELECT credits FROM like2_credits WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        return max(0, int(row["credits"])) if row else 0

    async def consume_like2_credit(self, user_id: int) -> bool:
        """Desconta 1 envio de forma atômica. False se não houver saldo."""
        cur = await self.db.execute(
            """
            UPDATE like2_credits
            SET credits = credits - 1, updated_at = ?
            WHERE user_id = ? AND credits > 0
            """,
            (int(time.time()), int(user_id)),
        )
        await self.db.commit()
        return (cur.rowcount or 0) > 0

    async def refund_like2_credit(self, user_id: int) -> None:
        """Devolve o envio quando o /like2 falha."""
        await self.db.execute(
            "UPDATE like2_credits SET credits = credits + 1, updated_at = ? WHERE user_id = ?",
            (int(time.time()), int(user_id)),
        )
        await self.db.commit()

    # ----- Likes grátis (220): limite de 3 envios por usuário a cada 7 dias -----
    LIKE_WINDOW_SECONDS = 7 * 24 * 60 * 60
    LIKE_FREE_PER_WINDOW = 3

    @_serialized
    async def acquire_like_slot(self, user_id: int) -> tuple[bool, int]:
        """Reserva um envio evitando corrida entre comandos simultâneos.

        Retorna (permitido, segundos_restantes); segundos negativos indicam
        um envio ainda em andamento. A reserva temporária não
        conta como envio; só complete_like_slot() registra o envio na semana.
        """
        now = int(time.time())
        lock_seconds = 180

        await self._begin()
        try:
            async with self.db.execute(
                "SELECT last_sent_at, lock_until FROM like_cooldowns WHERE user_id = ?",
                (user_id,),
            ) as cur:
                row = await cur.fetchone()

            last_sent_at = int(row["last_sent_at"]) if row else 0
            lock_until = int(row["lock_until"]) if row else 0

            async with self.db.execute(
                """
                SELECT sent_at FROM like_free_sends
                WHERE user_id = ? AND sent_at > ?
                ORDER BY sent_at
                """,
                (user_id, now - self.LIKE_WINDOW_SECONDS),
            ) as cur:
                recent = [int(r["sent_at"]) for r in await cur.fetchall()]

            if len(recent) >= self.LIKE_FREE_PER_WINDOW:
                # Libera quando o envio mais antigo que ainda conta sair da janela.
                oldest = recent[len(recent) - self.LIKE_FREE_PER_WINDOW]
                await self.db.commit()
                return False, max(1, oldest + self.LIKE_WINDOW_SECONDS - now)

            if lock_until > now:
                # Negativo = ainda há um envio em andamento (não é o limite semanal).
                await self.db.commit()
                return False, -max(1, lock_until - now)

            await self.db.execute(
                """
                INSERT INTO like_cooldowns (user_id, last_sent_at, lock_until)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET lock_until = excluded.lock_until
                """,
                (user_id, last_sent_at, now + lock_seconds),
            )
            await self.db.commit()
            return True, 0
        except Exception:
            await self.db.rollback()
            raise

    async def complete_like_slot(self, user_id: int) -> None:
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO like_cooldowns (user_id, last_sent_at, lock_until)
            VALUES (?, ?, 0)
            ON CONFLICT(user_id) DO UPDATE SET
                last_sent_at = excluded.last_sent_at,
                lock_until = 0
            """,
            (user_id, now),
        )
        await self.db.execute(
            "INSERT INTO like_free_sends (user_id, sent_at) VALUES (?, ?)",
            (user_id, now),
        )
        await self.db.execute(
            "DELETE FROM like_free_sends WHERE sent_at <= ?",
            (now - self.LIKE_WINDOW_SECONDS,),
        )
        await self.db.commit()

    async def release_like_slot(self, user_id: int) -> None:
        await self.db.execute(
            "UPDATE like_cooldowns SET lock_until = 0 WHERE user_id = ?",
            (user_id,),
        )
        await self.db.commit()

    # ----- Orders -----
    async def create_order(
        self,
        user_id: int,
        product_code: str,
        game_id: str,
        amount: str,
        *,
        plan_days: int = 0,
        metadata: str = "{}",
        paid_with: str = "pix",
    ) -> int:
        now = int(time.time())
        cur = await self.db.execute(
            """
            INSERT INTO orders
                (user_id, product_code, game_id, amount, status,
                 plan_days, metadata, paid_with, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                product_code,
                game_id,
                amount,
                max(0, int(plan_days)),
                metadata or "{}",
                paid_with or "pix",
                now,
                now,
            ),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def set_order_payment(self, order_id: int, payment_id: str) -> None:
        await self.db.execute(
            "UPDATE orders SET payment_id = ?, updated_at = ? WHERE id = ?",
            (payment_id, int(time.time()), order_id),
        )
        await self.db.commit()

    async def set_order_payment_message(
        self,
        order_id: int,
        chat_id: int,
        message_id: int,
    ) -> None:
        await self.db.execute(
            """
            UPDATE orders
            SET payment_chat_id = ?, payment_message_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (int(chat_id), int(message_id), int(time.time()), int(order_id)),
        )
        await self.db.commit()

    async def clear_order_payment_message(self, order_id: int) -> None:
        await self.db.execute(
            """
            UPDATE orders
            SET payment_chat_id = NULL,
                payment_message_id = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (int(time.time()), int(order_id)),
        )
        await self.db.commit()

    async def mark_purchase_announced(self, order_id: int) -> bool:
        cur = await self.db.execute(
            """
            UPDATE orders
            SET purchase_announced = 1, updated_at = ?
            WHERE id = ? AND purchase_announced = 0
            """,
            (int(time.time()), int(order_id)),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    async def update_order_status(
        self, order_id: int, status: str, delivery_info: str | None = None
    ) -> None:
        if delivery_info is not None:
            await self.db.execute(
                "UPDATE orders SET status = ?, delivery_info = ?, updated_at = ? WHERE id = ?",
                (status, delivery_info, int(time.time()), order_id),
            )
        else:
            await self.db.execute(
                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                (status, int(time.time()), order_id),
            )
        await self.db.commit()

    async def get_order(self, order_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_order_by_payment(self, payment_id: str) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE payment_id = ?", (payment_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def set_order_game_id(self, order_id: int, game_id: str) -> None:
        await self.db.execute(
            "UPDATE orders SET game_id = ?, updated_at = ? WHERE id = ?",
            (game_id, int(time.time()), order_id),
        )
        await self.db.commit()

    async def set_order_metadata(self, order_id: int, metadata: str) -> None:
        await self.db.execute(
            "UPDATE orders SET metadata = ?, updated_at = ? WHERE id = ?",
            (metadata or "{}", int(time.time()), int(order_id)),
        )
        await self.db.commit()

    async def orders_with_status(
        self, status: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE status = ? ORDER BY id ASC LIMIT ?",
            (status, int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def transition_order_status(
        self, order_id: int, from_status: str, to_status: str,
        delivery_info: str | None = None,
    ) -> bool:
        """Troca o status somente se ainda estiver em from_status (evita entrega dupla)."""
        if delivery_info is None:
            cur = await self.db.execute(
                "UPDATE orders SET status = ?, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (to_status, int(time.time()), int(order_id), from_status),
            )
        else:
            cur = await self.db.execute(
                "UPDATE orders SET status = ?, delivery_info = ?, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (to_status, delivery_info, int(time.time()), int(order_id), from_status),
            )
        await self.db.commit()
        return bool(cur.rowcount)

    async def get_awaiting_id_order(self, user_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders "
            "WHERE user_id = ? AND status = 'awaiting_id' "
            "ORDER BY id ASC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def count_orders(self, status: str | None = None) -> int:
        if status:
            query = "SELECT COUNT(*) AS c FROM orders WHERE status = ?"
            params: tuple = (status,)
        else:
            query = "SELECT COUNT(*) AS c FROM orders"
            params = ()
        async with self.db.execute(query, params) as cur:
            row = await cur.fetchone()
        return row["c"] if row else 0

    async def recent_orders(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def pending_orders(
        self, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders "
            "WHERE status = 'pending' AND payment_id IS NOT NULL "
            "ORDER BY id ASC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def pending_binance_orders(self, limit: int = 200) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders "
            "WHERE status = 'pending' AND paid_with = 'binance' "
            "ORDER BY id ASC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def reserved_likesystem_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders "
            "WHERE product_code = 'likes2k' AND status = 'reserved' "
            "ORDER BY id ASC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def recent_binance_orders(self, since_ts: int) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders "
            "WHERE paid_with = 'binance' AND created_at >= ? "
            "ORDER BY id ASC",
            (int(since_ts),),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def binance_email_seen(self, email_key: str) -> bool:
        async with self.db.execute(
            "SELECT 1 FROM binance_emails WHERE email_key = ?", (email_key,)
        ) as cur:
            return await cur.fetchone() is not None

    async def mark_binance_email(
        self,
        email_key: str,
        order_id: int | None,
        result: str,
    ) -> bool:
        """Registra o e-mail como processado. False se já estava registrado."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO binance_emails "
            "(email_key, order_id, result, created_at) VALUES (?, ?, ?, ?)",
            (email_key, order_id, result, int(time.time())),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    # ----- Consultas do suporte (IA) -----
    async def orders_by_user(self, user_id: int, limit: int = 15) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def orders_by_game_id(self, game_id: str, limit: int = 15) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE game_id = ? ORDER BY id DESC LIMIT ?",
            (str(game_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def failed_orders(self, limit: int = 15) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM orders WHERE status = 'failed' ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def autolike_subscriptions_for(
        self,
        *,
        user_id: int | None = None,
        game_id: str | None = None,
        order_id: int | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        where, params = [], []
        if user_id is not None:
            where.append("user_id = ?")
            params.append(int(user_id))
        if game_id is not None:
            where.append("game_id = ?")
            params.append(str(game_id))
        if order_id is not None:
            where.append("order_id = ?")
            params.append(int(order_id))
        if not where:
            return []
        params.append(int(limit))
        where = [w.replace("user_id", "s.user_id").replace("game_id", "s.game_id")
                 .replace("order_id", "s.order_id") for w in where]
        async with self.db.execute(
            "SELECT s.*, "
            "(SELECT r.refund_cents FROM autolike_removals r "
            " WHERE r.subscription_id = s.id ORDER BY r.id DESC LIMIT 1) "
            "AS refund_cents, "
            "(SELECT r.removed_by FROM autolike_removals r "
            " WHERE r.subscription_id = s.id ORDER BY r.id DESC LIMIT 1) "
            "AS removed_by "
            "FROM ffhub_autolike_subscriptions s WHERE "
            + " AND ".join(where)
            + " ORDER BY s.id DESC LIMIT ?",
            tuple(params),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def autolike_history(
        self, subscription_id: int, limit: int = 10
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_history WHERE subscription_id = ? "
            "ORDER BY sent_at DESC, id DESC LIMIT ?",
            (int(subscription_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def failed_autolike_subscriptions(self, limit: int = 15) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE last_result IS NOT NULL AND last_result != '' "
            "AND (last_result LIKE '%erro%' OR last_result LIKE '%error%' "
            "OR last_result LIKE '%fail%' OR last_result LIKE '%falha%') "
            "ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def wallet_transactions(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM wallet_transactions WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    # ----- Entradas pendentes do cliente -----
    async def set_customer_pending_input(
        self,
        user_id: int,
        action: str,
        value: str = "",
        ttl_seconds: int = 600,
    ) -> None:
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO customer_pending_inputs
                (user_id, action, value, expires_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                action = excluded.action,
                value = excluded.value,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (
                int(user_id),
                str(action),
                str(value or ""),
                now + max(60, int(ttl_seconds)),
                now,
            ),
        )
        await self.db.commit()

    async def get_customer_pending_input(
        self,
        user_id: int,
    ) -> Optional[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            """
            SELECT * FROM customer_pending_inputs
            WHERE user_id = ? AND expires_at > ?
            """,
            (int(user_id), now),
        ) as cur:
            row = await cur.fetchone()
        if row:
            return dict(row)

        await self.db.execute(
            "DELETE FROM customer_pending_inputs WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()
        return None

    async def clear_customer_pending_input(self, user_id: int) -> None:
        await self.db.execute(
            "DELETE FROM customer_pending_inputs WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()

    # ----- Saldo / carteira -----
    async def get_balance_cents(self, user_id: int) -> int:
        async with self.db.execute(
            "SELECT balance_cents FROM wallets WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        return int(row["balance_cents"]) if row else 0

    @staticmethod
    def _credit_purpose(purpose: str | None, description: str) -> str:
        """Finalidade do crédito; chamador antigo sem purpose é classificado
        pela descrição (estorno parcial x estorno x recarga)."""
        purpose = str(purpose or "").strip().lower()
        if purpose:
            return purpose[:60]
        text = str(description or "").lower()
        if "parcial" in text:
            return "refund_partial"
        if text.startswith("estorno") or "reembolso" in text:
            return "refund"
        if text.startswith("recarga"):
            return "topup"
        return "credit"

    @_serialized
    async def credit_wallet_once(
        self,
        user_id: int,
        amount_cents: int,
        *,
        order_id: int | None = None,
        description: str = "",
        purpose: str | None = None,
    ) -> tuple[int, bool]:
        """Crédito idempotente POR FINALIDADE no pedido.

        Retorna (saldo_centavos, creditado_agora). Repetir a mesma
        finalidade (ex.: retry do estorno) não credita de novo;
        finalidade diferente do mesmo pedido credita (recarga depois
        não bloqueia estorno; estorno parcial não bloqueia o restante,
        que usa purpose='refund'). Sem order_id não há idempotência
        (crédito manual/seed). Valor 0 não grava lançamento, para não
        bloquear um crédito real posterior da mesma finalidade.
        """
        amount_cents = max(0, int(amount_cents))
        purpose = self._credit_purpose(purpose, description)
        now = int(time.time())
        await self._begin()
        try:
            if order_id is not None:
                async with self.db.execute(
                    "SELECT user_id FROM wallet_transactions "
                    "WHERE order_id = ? AND kind = 'credit' AND purpose = ? "
                    "LIMIT 1",
                    (int(order_id), purpose),
                ) as cur:
                    already = await cur.fetchone()
                if already:
                    await self.db.commit()
                    return await self.get_balance_cents(user_id), False
            if amount_cents == 0:
                await self.db.commit()
                return await self.get_balance_cents(user_id), False
            await self.db.execute(
                """
                INSERT INTO wallets (user_id, balance_cents, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    balance_cents = wallets.balance_cents + excluded.balance_cents,
                    updated_at = excluded.updated_at
                """,
                (int(user_id), amount_cents, now),
            )
            await self.db.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount_cents, kind, order_id, description,
                     purpose, created_at)
                VALUES (?, ?, 'credit', ?, ?, ?, ?)
                """,
                (
                    int(user_id), amount_cents, order_id, description,
                    purpose, now,
                ),
            )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        return await self.get_balance_cents(user_id), True

    async def credit_wallet(
        self,
        user_id: int,
        amount_cents: int,
        *,
        order_id: int | None = None,
        description: str = "",
        purpose: str | None = None,
    ) -> int:
        """Compatível com chamadores antigos: retorna só o saldo."""
        balance, _credited = await self.credit_wallet_once(
            user_id,
            amount_cents,
            order_id=order_id,
            description=description,
            purpose=purpose,
        )
        return balance

    async def wallet_credit_total_cents(
        self, order_id: int, purposes: tuple[str, ...]
    ) -> int:
        """Total já creditado no pedido nas finalidades dadas."""
        if not purposes:
            return 0
        marks = ",".join("?" for _ in purposes)
        async with self.db.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total "
            "FROM wallet_transactions WHERE order_id = ? "
            f"AND kind = 'credit' AND purpose IN ({marks})",
            (int(order_id), *purposes),
        ) as cur:
            row = await cur.fetchone()
        return int(row["total"] or 0) if row else 0

    @staticmethod
    def order_amount_cents(order: dict[str, Any]) -> int:
        try:
            amount = Decimal(str(order.get("amount") or 0)).quantize(
                Decimal("0.01")
            )
        except (InvalidOperation, ValueError):
            return 0
        return max(0, int((amount * 100).to_integral_value()))

    async def order_refunded_cents(self, order_id: int) -> int:
        """Já estornado ao saldo neste pedido (parcial + restante)."""
        return await self.wallet_credit_total_cents(
            int(order_id), ("refund", "refund_partial")
        )

    async def order_refund_remaining_cents(
        self, order: dict[str, Any]
    ) -> int:
        """Restante estornável: valor do pedido menos o já estornado."""
        refunded = await self.order_refunded_cents(int(order["id"]))
        return max(0, self.order_amount_cents(order) - refunded)

    async def order_payment_proof(
        self, order: dict[str, Any]
    ) -> str | None:
        """Prova de pagamento/débito do pedido, ou None.

        Status sozinho não prova (failed/review podem nascer de saldo
        insuficiente ou erro antes de cobrar). Vale: débito de saldo
        lançado, pagamento registrado (não o marcador pendente),
        e-mail Binance creditado, ou pagamento externo com
        payment_id em status pós-pagamento.
        """
        order_id = int(order["id"])
        async with self.db.execute(
            "SELECT 1 FROM wallet_transactions WHERE order_id = ? "
            "AND kind = 'debit' AND amount_cents < 0 LIMIT 1",
            (order_id,),
        ) as cur:
            if await cur.fetchone():
                return "debito_saldo"
        async with self.db.execute(
            "SELECT 1 FROM payments WHERE order_id = ? "
            "AND method != 'pending' LIMIT 1",
            (order_id,),
        ) as cur:
            if await cur.fetchone():
                return "pagamento_registrado"
        async with self.db.execute(
            "SELECT 1 FROM binance_emails WHERE order_id = ? "
            "AND result = 'credited' LIMIT 1",
            (order_id,),
        ) as cur:
            if await cur.fetchone():
                return "binance"
        paid_with = str(order.get("paid_with") or "pix").lower()
        status = str(order.get("status") or "")
        if (
            paid_with in {"pix", "binance", "manual"}
            and str(order.get("payment_id") or "").strip()
            and status in {
                "paid", "awaiting_id", "processing", "review",
                "failed", "partial", "active", "sending", "delivered",
            }
        ):
            return "pagamento_externo"
        return None

    async def order_refund_block_reason(
        self, order: dict[str, Any]
    ) -> str | None:
        """Motivo para NÃO estornar manualmente, ou None se pode.

        Assinatura ativa/envio em andamento nunca estorna por aqui
        (não cancela assinatura no escuro): remover ID é o caminho
        com estorno dos dias restantes.
        """
        status = str(order.get("status") or "")
        reasons = {
            "refunded": "pedido já estornado",
            "delivered": "pedido já entregue",
            "pending": "pedido ainda não pago (pendente)",
            "expired": "pedido expirado sem pagamento confirmado",
            "cancelled": "pedido cancelado",
            "active": (
                "assinatura ativa: estorno por aqui não cancela a "
                "assinatura; use remover ID (estorna os dias restantes)"
            ),
            "sending": (
                "envio em andamento: aguarde terminar ou cair em "
                "análise antes de estornar"
            ),
            "processing": (
                "pedido aguardando entrega: aguarde concluir ou cair "
                "em análise antes de estornar"
            ),
            "reserved": (
                "envio reservado: aguarde a rodada antes de estornar"
            ),
        }
        if status in reasons:
            return reasons[status]
        if status not in {"paid", "awaiting_id", "review", "failed", "partial"}:
            return f"status {status or '?'} não permite estorno manual"
        async with self.db.execute(
            "SELECT 1 FROM ffhub_autolike_subscriptions "
            "WHERE order_id = ? AND status = 'active' LIMIT 1",
            (int(order["id"]),),
        ) as cur:
            if await cur.fetchone():
                return reasons["active"]
        if await self.order_payment_proof(order) is None:
            return (
                "sem prova de pagamento/débito neste pedido "
                "(nenhum débito de saldo nem pagamento confirmado); "
                "nada foi cobrado, então nada a estornar"
            )
        if str(order.get("product_code") or "") == "balance_topup":
            credited = await self.wallet_credit_total_cents(
                int(order["id"]), ("topup",)
            )
            if credited > 0:
                return (
                    "recarga já creditada no saldo; estornar de novo "
                    "creditaria em dobro"
                )
        return None

    @_serialized
    async def spend_wallet(
        self,
        user_id: int,
        amount_cents: int,
        *,
        order_id: int | None = None,
        description: str = "",
    ) -> tuple[bool, int]:
        amount_cents = max(0, int(amount_cents))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT balance_cents FROM wallets WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()
            balance = int(row["balance_cents"]) if row else 0
            if balance < amount_cents:
                await self.db.commit()
                return False, balance

            new_balance = balance - amount_cents
            await self.db.execute(
                """
                INSERT INTO wallets (user_id, balance_cents, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    balance_cents = excluded.balance_cents,
                    updated_at = excluded.updated_at
                """,
                (int(user_id), new_balance, now),
            )
            await self.db.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount_cents, kind, order_id, description,
                     purpose, created_at)
                VALUES (?, ?, 'debit', ?, ?, 'purchase', ?)
                """,
                (int(user_id), -amount_cents, order_id, description, now),
            )
            await self.db.commit()
            return True, new_balance
        except Exception:
            await self.db.rollback()
            raise

    @_serialized
    async def spend_wallet_once(
        self,
        user_id: int,
        amount_cents: int,
        *,
        order_id: int,
        description: str = "",
    ) -> tuple[bool, int, bool]:
        """Débito idempotente por pedido: toque duplo não cobra duas vezes.

        Retorna (ok, saldo_restante_centavos, ja_debitado).
        """
        amount_cents = max(0, int(amount_cents))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT 1 FROM wallet_transactions "
                "WHERE order_id = ? AND kind = 'debit' LIMIT 1",
                (int(order_id),),
            ) as cur:
                already = await cur.fetchone()
            async with self.db.execute(
                "SELECT balance_cents FROM wallets WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()
            balance = int(row["balance_cents"]) if row else 0
            if already:
                await self.db.commit()
                return True, balance, True
            if balance < amount_cents:
                await self.db.commit()
                return False, balance, False
            new_balance = balance - amount_cents
            await self.db.execute(
                """
                INSERT INTO wallets (user_id, balance_cents, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    balance_cents = excluded.balance_cents,
                    updated_at = excluded.updated_at
                """,
                (int(user_id), new_balance, now),
            )
            await self.db.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount_cents, kind, order_id, description,
                     purpose, created_at)
                VALUES (?, ?, 'debit', ?, ?, 'purchase', ?)
                """,
                (int(user_id), -amount_cents, int(order_id), description, now),
            )
            await self.db.commit()
            return True, new_balance, False
        except Exception:
            await self.db.rollback()
            raise

    # ----- Revendedores -----
    async def is_reseller(self, user_id: int) -> bool:
        async with self.db.execute(
            "SELECT 1 FROM resellers WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
        return row is not None

    async def activate_reseller(self, user_id: int, order_id: int | None = None) -> None:
        now = int(time.time())
        await self.db.execute(
            """
            INSERT INTO resellers (user_id, order_id, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                order_id = COALESCE(excluded.order_id, resellers.order_id),
                updated_at = excluded.updated_at
            """,
            (int(user_id), order_id, now, now),
        )
        await self.db.commit()

    async def remove_reseller(self, user_id: int) -> bool:
        cur = await self.db.execute(
            "DELETE FROM resellers WHERE user_id = ?",
            (int(user_id),),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    async def reseller_count(self) -> int:
        async with self.db.execute("SELECT COUNT(*) AS c FROM resellers") as cur:
            row = await cur.fetchone()
        return int(row["c"]) if row else 0

    # ----- Aluguel do bot -----
    @_serialized
    async def create_bot_rental(
        self,
        order_id: int,
        user_id: int,
        days: int = 30,
    ) -> int:
        """Cria a licença uma vez por pedido, já com o registro do
        pagamento (marcador pendente) na mesma transação: crash entre
        criar e registrar não perde o registro nem cria outra licença;
        record_payment depois só completa o marcador."""
        now = int(time.time())
        days = max(1, int(days))
        expires = now + days * 86400
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT id FROM bot_rentals WHERE order_id = ?",
                (int(order_id),),
            ) as q:
                row = await q.fetchone()
            if row:
                await self.db.commit()
                return int(row["id"])
            cur = await self.db.execute(
                """
                INSERT INTO bot_rentals
                    (order_id, user_id, status, starts_at, expires_at,
                     created_at, updated_at)
                VALUES (?, ?, 'awaiting_group', ?, ?, ?, ?)
                """,
                (int(order_id), int(user_id), now, expires, now, now),
            )
            rental_id = int(cur.lastrowid)
            await self._insert_pending_payment(
                "rental", int(user_id), days=days, expires_at=expires,
                order_id=int(order_id), ref_id=rental_id,
            )
            await self.db.commit()
            return rental_id
        except Exception:
            await self.db.rollback()
            raise

    async def _insert_pending_payment(
        self, kind: str, user_id: int, *, days: int, expires_at: int,
        order_id: int | None = None, ref_id: int | None = None,
        created_by: int | None = None,
    ) -> None:
        """Marcador de registro gravado JUNTO da extensão (mesma
        transação). record_payment completa valor/método depois;
        se cair no meio, o marcador prova que já estendeu e o retry
        não soma de novo. Não conta como prova de pagamento."""
        async with self.db.execute(
            "SELECT username, first_name FROM users WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            user = await cur.fetchone()
        await self.db.execute(
            """
            INSERT OR IGNORE INTO payments
                (kind, user_id, username, first_name, amount_cents, days,
                 expires_at, method, order_id, ref_id, note, created_by,
                 created_at)
            VALUES (?, ?, ?, ?, 0, ?, ?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                kind, int(user_id),
                user["username"] if user else None,
                user["first_name"] if user else None,
                max(0, int(days)), int(expires_at), order_id, ref_id,
                "registro pendente", created_by, int(time.time()),
            ),
        )

    async def get_bot_rental(self, rental_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM bot_rentals WHERE id = ?",
            (int(rental_id),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def bind_bot_rental(
        self,
        rental_id: int,
        user_id: int,
        chat_id: int,
    ) -> bool:
        now = int(time.time())
        cur = await self.db.execute(
            """
            UPDATE bot_rentals
            SET chat_id = ?, status = 'active', updated_at = ?
            WHERE id = ? AND user_id = ?
              AND status IN ('awaiting_group', 'active')
              AND expires_at > ?
            """,
            (int(chat_id), now, int(rental_id), int(user_id), now),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    @_serialized
    async def extend_bot_rental(self, rental_id: int, days: int) -> Optional[int]:
        """Renova somando dias, com marcador de registro na mesma
        transação. Retry depois de crash (marcador pendente da mesma
        licença/dias) devolve a validade já estendida, sem somar de
        novo; record_payment completa o marcador."""
        days = max(1, int(days))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT * FROM bot_rentals WHERE id = ?", (int(rental_id),)
            ) as cur:
                rental = await cur.fetchone()
            if not rental:
                await self.db.rollback()
                return None
            async with self.db.execute(
                "SELECT expires_at FROM payments WHERE kind = 'rental' "
                "AND ref_id = ? AND days = ? AND method = 'pending' "
                "AND order_id IS NULL ORDER BY id DESC LIMIT 1",
                (int(rental_id), days),
            ) as cur:
                pending = await cur.fetchone()
            if pending:
                await self.db.commit()
                return int(pending["expires_at"])
            base = max(now, int(rental["expires_at"]))
            expires_at = base + days * 86400
            await self.db.execute(
                "UPDATE bot_rentals SET expires_at = ?, updated_at = ? "
                "WHERE id = ?",
                (expires_at, now, int(rental_id)),
            )
            await self._insert_pending_payment(
                "rental", int(rental["user_id"]), days=days,
                expires_at=expires_at, ref_id=int(rental_id),
            )
            await self.db.commit()
            return expires_at
        except Exception:
            await self.db.rollback()
            raise

    async def active_rental_for_chat(self, chat_id: int) -> Optional[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            """
            SELECT * FROM bot_rentals
            WHERE chat_id = ? AND status = 'active' AND expires_at > ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(chat_id), now),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    # ----- Controle de pagamentos (VIP, VIP2 e aluguel) -----
    @_serialized
    async def extend_vip_access(
        self, kind: str, user_id: int, days: int, added_by: int
    ) -> int:
        """Ativa ou renova VIP/VIP2 somando os dias à validade atual.

        days=0 deixa permanente. Retorna o novo expires_at
        (0 = permanente). O marcador de registro nasce na mesma
        transação da extensão: crash antes do record_payment não
        faz o retry somar os dias de novo.
        """
        table = {"vip": "vip_users", "vip2": "vip2_users"}[kind]
        now = int(time.time())
        days = max(0, int(days))
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT expires_at FROM payments WHERE kind = ? "
                "AND user_id = ? AND days = ? AND method = 'pending' "
                "AND order_id IS NULL ORDER BY id DESC LIMIT 1",
                (kind, int(user_id), days),
            ) as cur:
                pending = await cur.fetchone()
            if pending:
                await self.db.commit()
                return int(pending["expires_at"])
            async with self.db.execute(
                f"SELECT expires_at FROM {table} WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()
            current = int(row["expires_at"]) if row else None
            if days == 0 or current == 0:
                expires_at = 0
            else:
                base = current if current and current > now else now
                expires_at = base + days * 86400
            await self.db.execute(
                f"""
                INSERT INTO {table}
                    (user_id, expires_at, added_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    added_by = excluded.added_by,
                    updated_at = excluded.updated_at
                """,
                (int(user_id), expires_at, int(added_by), now, now),
            )
            await self._insert_pending_payment(
                kind, int(user_id), days=days, expires_at=expires_at,
                created_by=int(added_by),
            )
            await self.db.commit()
            return expires_at
        except Exception:
            await self.db.rollback()
            raise

    @_serialized
    async def activate_vip_for_order(
        self, order_id: int, user_id: int, days: int, amount_cents: int,
        *, method: str = "pix", added_by: int | None = None,
    ) -> dict[str, Any]:
        """VIP de pedido pago: extensão + registro + pedido entregue
        numa transação só. Retry/crash nunca soma os dias de novo.
        Retorna {expires_at, already}."""
        days = max(0, int(days))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT status FROM orders WHERE id = ?", (int(order_id),)
            ) as cur:
                order = await cur.fetchone()
            if order and str(order["status"]) in {"refunded", "cancelled"}:
                await self.db.rollback()
                raise ValueError("pedido estornado/cancelado não ativa VIP")
            async with self.db.execute(
                "SELECT * FROM payments WHERE order_id = ? "
                "ORDER BY id ASC LIMIT 1",
                (int(order_id),),
            ) as cur:
                payment = await cur.fetchone()
            if payment and str(payment["method"]) != "pending":
                await self.db.execute(
                    "UPDATE orders SET status = 'delivered', "
                    "updated_at = ? WHERE id = ? AND status != 'refunded'",
                    (now, int(order_id)),
                )
                await self.db.commit()
                return {
                    "expires_at": int(payment["expires_at"] or 0),
                    "already": True,
                }
            async with self.db.execute(
                "SELECT expires_at FROM vip_users WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                row = await cur.fetchone()
            current = int(row["expires_at"]) if row else None
            if days == 0 or current == 0:
                expires_at = 0
            else:
                base = current if current and current > now else now
                expires_at = base + days * 86400
            await self.db.execute(
                """
                INSERT INTO vip_users
                    (user_id, expires_at, added_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    added_by = excluded.added_by,
                    updated_at = excluded.updated_at
                """,
                (
                    int(user_id), expires_at,
                    int(added_by if added_by is not None else user_id),
                    now, now,
                ),
            )
            async with self.db.execute(
                "SELECT username, first_name FROM users WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                user = await cur.fetchone()
            if payment:  # marcador pendente: completa, sem duplicar
                await self.db.execute(
                    "UPDATE payments SET amount_cents = ?, days = ?, "
                    "expires_at = ?, method = ?, note = NULL "
                    "WHERE id = ?",
                    (
                        int(amount_cents), days, expires_at, method,
                        int(payment["id"]),
                    ),
                )
            else:
                await self.db.execute(
                    """
                    INSERT INTO payments
                        (kind, user_id, username, first_name, amount_cents,
                         days, expires_at, method, order_id, created_at)
                    VALUES ('vip', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(user_id),
                        user["username"] if user else None,
                        user["first_name"] if user else None,
                        int(amount_cents), days, expires_at, method,
                        int(order_id), now,
                    ),
                )
            await self.db.execute(
                "UPDATE orders SET status = 'delivered', updated_at = ? "
                "WHERE id = ?",
                (now, int(order_id)),
            )
            await self.db.commit()
            return {"expires_at": expires_at, "already": False}
        except Exception:
            await self.db.rollback()
            raise

    @_serialized
    async def activate_rental_for_order(
        self, order_id: int, user_id: int, days: int, amount_cents: int,
        *, method: str = "pix",
    ) -> dict[str, Any]:
        """Aluguel de pedido pago: licença + registro + pedido
        entregue numa transação só. Retry devolve a mesma licença.
        Retorna {rental_id, expires_at, already}."""
        days = max(1, int(days))
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT status FROM orders WHERE id = ?", (int(order_id),)
            ) as cur:
                order = await cur.fetchone()
            if order and str(order["status"]) in {"refunded", "cancelled"}:
                await self.db.rollback()
                raise ValueError("pedido estornado/cancelado não cria aluguel")
            async with self.db.execute(
                "SELECT * FROM bot_rentals WHERE order_id = ?",
                (int(order_id),),
            ) as cur:
                rental = await cur.fetchone()
            async with self.db.execute(
                "SELECT * FROM payments WHERE order_id = ? "
                "ORDER BY id ASC LIMIT 1",
                (int(order_id),),
            ) as cur:
                payment = await cur.fetchone()
            if rental:
                rental_id = int(rental["id"])
                expires_at = int(rental["expires_at"])
                already = bool(
                    payment and str(payment["method"]) != "pending"
                )
            else:
                expires_at = now + days * 86400
                cur = await self.db.execute(
                    """
                    INSERT INTO bot_rentals
                        (order_id, user_id, status, starts_at, expires_at,
                         created_at, updated_at)
                    VALUES (?, ?, 'awaiting_group', ?, ?, ?, ?)
                    """,
                    (int(order_id), int(user_id), now, expires_at, now, now),
                )
                rental_id = int(cur.lastrowid)
                already = False
            if payment and str(payment["method"]) == "pending":
                await self.db.execute(
                    "UPDATE payments SET amount_cents = ?, days = ?, "
                    "expires_at = ?, method = ?, ref_id = ?, note = NULL "
                    "WHERE id = ?",
                    (
                        int(amount_cents), days, expires_at, method,
                        rental_id, int(payment["id"]),
                    ),
                )
            elif not payment:
                async with self.db.execute(
                    "SELECT username, first_name FROM users "
                    "WHERE user_id = ?",
                    (int(user_id),),
                ) as cur:
                    user = await cur.fetchone()
                await self.db.execute(
                    """
                    INSERT INTO payments
                        (kind, user_id, username, first_name, amount_cents,
                         days, expires_at, method, order_id, ref_id,
                         created_at)
                    VALUES ('rental', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(user_id),
                        user["username"] if user else None,
                        user["first_name"] if user else None,
                        int(amount_cents), days, expires_at, method,
                        int(order_id), rental_id, now,
                    ),
                )
            await self.db.execute(
                "UPDATE orders SET status = 'delivered', updated_at = ? "
                "WHERE id = ?",
                (now, int(order_id)),
            )
            await self.db.commit()
            return {
                "rental_id": rental_id,
                "expires_at": expires_at,
                "already": already,
            }
        except Exception:
            await self.db.rollback()
            raise

    @_serialized
    async def record_payment(
        self,
        kind: str,
        user_id: int,
        amount_cents: int,
        *,
        days: int = 0,
        expires_at: int = 0,
        method: str = "manual",
        order_id: int | None = None,
        ref_id: int | None = None,
        note: str | None = None,
        created_by: int | None = None,
    ) -> int:
        """Registra o pagamento completando o marcador pendente que
        nasceu junto da extensão (mesma transação), quando existe;
        senão insere. Pedido já registrado devolve o id existente."""
        await self._begin()
        try:
            pending = None
            if order_id is not None:
                async with self.db.execute(
                    "SELECT * FROM payments WHERE order_id = ? "
                    "ORDER BY id ASC LIMIT 1",
                    (int(order_id),),
                ) as cur:
                    row = await cur.fetchone()
                if row and str(row["method"]) != "pending":
                    await self.db.commit()
                    return int(row["id"])
                pending = row
            if pending is None:
                # Marcador da extensão manual: mesma finalidade/dias e
                # a validade que a extensão retornou.
                async with self.db.execute(
                    "SELECT * FROM payments WHERE kind = ? AND user_id = ? "
                    "AND days = ? AND expires_at = ? "
                    "AND method = 'pending' AND order_id IS NULL "
                    "AND (? IS NULL OR ref_id = ?) "
                    "ORDER BY id DESC LIMIT 1",
                    (
                        kind, int(user_id), max(0, int(days)),
                        int(expires_at), ref_id, ref_id,
                    ),
                ) as cur:
                    pending = await cur.fetchone()
            if pending is not None:
                await self.db.execute(
                    "UPDATE payments SET amount_cents = ?, method = ?, "
                    "ref_id = COALESCE(?, ref_id), note = ?, "
                    "created_by = COALESCE(?, created_by) WHERE id = ?",
                    (
                        int(amount_cents), method, ref_id, note,
                        created_by, int(pending["id"]),
                    ),
                )
                await self.db.commit()
                return int(pending["id"])
            async with self.db.execute(
                "SELECT username, first_name FROM users WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                user = await cur.fetchone()
            cur = await self.db.execute(
                """
                INSERT OR IGNORE INTO payments
                    (kind, user_id, username, first_name, amount_cents,
                     days, expires_at, method, order_id, ref_id, note,
                     created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind, int(user_id),
                    user["username"] if user else None,
                    user["first_name"] if user else None,
                    int(amount_cents), max(0, int(days)),
                    int(expires_at), method, order_id, ref_id, note,
                    created_by, int(time.time()),
                ),
            )
            await self.db.commit()
            return int(cur.lastrowid or 0)
        except Exception:
            await self.db.rollback()
            raise

    async def record_payment_event(
        self, order_id: int, event: str, detail: str = ""
    ) -> None:
        await self.db.execute(
            "INSERT INTO payment_events (order_id, event, detail, created_at) "
            "VALUES (?, ?, ?, ?)",
            (int(order_id), str(event)[:60], str(detail)[:500], int(time.time())),
        )
        await self.db.commit()

    async def find_manual_payment(
        self, *, kind: str, user_id: int, amount_cents: int, days: int,
        note: str | None,
    ) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM payments WHERE kind = ? AND user_id = ? "
            "AND amount_cents = ? AND days = ? AND note = ? "
            "AND method != 'pending' "
            "ORDER BY id DESC LIMIT 1",
            (str(kind), int(user_id), int(amount_cents), int(days), note),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def payment_for_order(self, order_id: int) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM payments WHERE order_id = ? ORDER BY id ASC LIMIT 1",
            (int(order_id),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def delete_payment(self, payment_id: int) -> bool:
        cur = await self.db.execute(
            "DELETE FROM payments WHERE id = ?", (int(payment_id),)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def list_payments(
        self,
        *,
        kind: str | None = None,
        user_id: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        where, params = [], []
        if kind:
            where.append("p.kind = ?")
            params.append(kind)
        if user_id is not None:
            where.append("p.user_id = ?")
            params.append(int(user_id))
        sql = (
            "SELECT p.*, COALESCE(u.username, p.username) AS cur_username, "
            "COALESCE(u.first_name, p.first_name) AS cur_first_name "
            "FROM payments p LEFT JOIN users u ON u.user_id = p.user_id"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY p.created_at DESC, p.id DESC LIMIT ?"
        params.append(int(limit))
        async with self.db.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def payment_totals(self, since_ts: int = 0) -> dict[str, dict[str, int]]:
        async with self.db.execute(
            "SELECT kind, COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS total "
            "FROM payments WHERE created_at >= ? AND method != 'pending' "
            "GROUP BY kind",
            (int(since_ts),),
        ) as cur:
            rows = await cur.fetchall()
        return {r["kind"]: {"count": int(r["n"]), "cents": int(r["total"])} for r in rows}

    async def payment_clients(self, limit: int = 30) -> list[dict[str, Any]]:
        async with self.db.execute(
            """
            SELECT p.user_id,
                   COALESCE(u.username, MAX(p.username)) AS username,
                   COALESCE(u.first_name, MAX(p.first_name)) AS first_name,
                   COUNT(*) AS payments,
                   SUM(p.amount_cents) AS total_cents,
                   MAX(p.created_at) AS last_at,
                   GROUP_CONCAT(DISTINCT p.kind) AS kinds
            FROM payments p
            LEFT JOIN users u ON u.user_id = p.user_id
            WHERE p.method != 'pending'
            GROUP BY p.user_id
            ORDER BY last_at DESC
            LIMIT ?
            """,
            (int(limit),),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def expiring_access(self, within_days: int = 7) -> list[dict[str, Any]]:
        """VIP, VIP2 e aluguéis que vencem nos próximos N dias."""
        now = int(time.time())
        limit_ts = now + max(0, int(within_days)) * 86400
        async with self.db.execute(
            """
            SELECT 'vip' AS kind, v.user_id, v.expires_at, NULL AS ref_id,
                   NULL AS chat_id, u.username, u.first_name
            FROM vip_users v LEFT JOIN users u ON u.user_id = v.user_id
            WHERE v.expires_at > ? AND v.expires_at <= ?
            UNION ALL
            SELECT 'vip2', v.user_id, v.expires_at, NULL, NULL,
                   u.username, u.first_name
            FROM vip2_users v LEFT JOIN users u ON u.user_id = v.user_id
            WHERE v.expires_at > ? AND v.expires_at <= ?
            UNION ALL
            SELECT 'rental', r.user_id, r.expires_at, r.id, r.chat_id,
                   u.username, u.first_name
            FROM bot_rentals r LEFT JOIN users u ON u.user_id = r.user_id
            WHERE r.status IN ('active', 'awaiting_group')
              AND r.expires_at > ? AND r.expires_at <= ?
            ORDER BY expires_at ASC
            """,
            (now, limit_ts, now, limit_ts, now, limit_ts),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def active_rentals(self, limit: int = 50) -> list[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            """
            SELECT r.*, u.username, u.first_name, g.title AS chat_title
            FROM bot_rentals r
            LEFT JOIN users u ON u.user_id = r.user_id
            LEFT JOIN bot_groups g ON g.chat_id = r.chat_id
            WHERE r.status IN ('active', 'awaiting_group') AND r.expires_at > ?
            ORDER BY r.expires_at ASC
            LIMIT ?
            """,
            (now, int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    # ----- Auto-Like Premium FFHub -----

    async def _create_autolike_subscription(
        self,
        *,
        provider: str,
        order_id: int,
        user_id: int,
        game_id: str,
        days_total: int,
        next_send_at: int,
    ) -> tuple[int, bool]:
        """Cria assinatura ou soma dias na ativa do mesmo usuário+ID+plano.

        Retorna (subscription_id, merged). Recomprar o mesmo plano pro mesmo
        ID nunca duplica envio nem custo diário: os dias somam na assinatura
        existente. Mesmo order_id repetido (retry) não soma de novo.
        """
        now = int(time.time())
        days_total = max(1, int(days_total))
        async with self.db.execute(
            "SELECT id FROM ffhub_autolike_subscriptions WHERE order_id = ?",
            (int(order_id),),
        ) as cur:
            same_order = await cur.fetchone()
        if same_order:
            return int(same_order["id"]), False
        async with self.db.execute(
            "SELECT subscription_id FROM autolike_merged_orders WHERE order_id = ?",
            (int(order_id),),
        ) as cur:
            merged_order = await cur.fetchone()
        if merged_order:
            return int(merged_order["subscription_id"]), False
        async with self.db.execute(
            "SELECT id FROM ffhub_autolike_subscriptions "
            "WHERE user_id = ? AND game_id = ? AND provider = ? "
            "AND status = 'active' ORDER BY id DESC LIMIT 1",
            (int(user_id), str(game_id), provider),
        ) as cur:
            existing = await cur.fetchone()
        if existing:
            sub_id = int(existing["id"])
            await self.db.execute(
                "UPDATE ffhub_autolike_subscriptions "
                "SET days_total = days_total + ?, updated_at = ? WHERE id = ?",
                (days_total, now, sub_id),
            )
            await self.db.execute(
                "INSERT OR IGNORE INTO autolike_merged_orders "
                "(order_id, subscription_id, created_at) VALUES (?, ?, ?)",
                (int(order_id), sub_id, now),
            )
            await self.db.commit()
            return sub_id, True
        cur = await self.db.execute(
            """
            INSERT INTO ffhub_autolike_subscriptions
                (order_id, user_id, game_id, days_total, sends_done,
                 next_send_at, status, provider, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, 'active', ?, ?, ?)
            """,
            (int(order_id), int(user_id), str(game_id), days_total,
             int(next_send_at), provider, now, now),
        )
        await self.db.commit()
        return int(cur.lastrowid), False

    async def create_autolike2220_subscription(
        self, order_id: int, user_id: int, game_id: str, days_total: int,
    ) -> tuple[int, bool]:
        """Assinatura 2220 (provider reserva2220), janela fixa 04:10 BRT.

        Se a compra foi antes das 04:10, primeiro envio hoje; depois, amanhã.
        Sem catch-up: janela perdida (restart depois das 04:10) vai pro dia
        seguinte, remarcada no boot. A tabela de tentativas
        UNIQUE(assinatura, data) impede qualquer envio duplo no mesmo dia.
        """
        now = int(time.time())
        due_today = autolike2220_due_epoch(now)
        next_send = due_today if now < due_today else next_autolike2220_send_epoch(now)
        sub_id, merged = await self._create_autolike_subscription(
            provider="reserva2220", order_id=order_id, user_id=user_id,
            game_id=game_id, days_total=days_total, next_send_at=next_send,
        )
        # Janela fixa única: sem cooldown. A assinatura dispara só na janela
        # 04:10; envios ficam naturalmente 24h apart, então não há re-like
        # cedo demais a segurar.
        return sub_id, merged

    async def autolike2220_subscriptions_for(
        self, *, user_id: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE user_id = ? AND provider = 'reserva2220' "
            "ORDER BY id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def autolike2220_history(
        self, subscription_id: int, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Histórico por dia do 2220 (tentativas), formato do Meus envios."""
        try:
            async with self.db.execute(
                "SELECT * FROM autolike2220_attempts "
                "WHERE subscription_id = ? ORDER BY data_brt DESC, id DESC LIMIT ?",
                (int(subscription_id), int(limit)),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        except Exception:  # noqa: BLE001 - tabela ainda não criada
            return []
        for row in rows:
            row["nickname"] = row.get("nick")
            row["stage1_sent"] = row.get("reserva_entrou")
            row["stage2_sent"] = row.get("scarpe_entrou")
            row["raw_result"] = (
                '{"primeira_etapa": %s, "segunda_etapa": %s}'
                % (row.get("reserva_entrou") or "null",
                   row.get("scarpe_entrou") or "null")
            )
            row["likes_before"] = row.get("reserva_antes")
            row["likes_after"] = row.get("scarpe_depois") or row.get("reserva_depois")
            row["likes_sent"] = row.get("total_entrou") or 0
            row["sent_at"] = row.get("concluido_em") or row.get("atualizado_em")
        return rows

    async def extend_autolike_subscription(
        self, subscription_id: int, days: int
    ) -> dict[str, Any] | None:
        """Soma dias numa assinatura existente (ativação manual do dono)."""
        now = int(time.time())
        sub = await self.get_autolike_subscription(int(subscription_id))
        if not sub:
            return None
        next_send_at = int(sub.get("next_send_at") or 0)
        if sub.get("status") != "active" or next_send_at <= 0:
            _prov = str(sub.get("provider") or "")
            due_today = autolike_window_due_epoch(_prov, now)
            next_send_at = (
                due_today if now < due_today
                else next_autolike_window_epoch(_prov, now)
            )
        cur = await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET days_total = days_total + ?, status = 'active', "
            "next_send_at = ?, updated_at = ? WHERE id = ?",
            (max(1, int(days)), next_send_at, now, int(subscription_id)),
        )
        await self.db.commit()
        if not cur.rowcount:
            return None
        return await self.get_autolike_subscription(int(subscription_id))

    add_autolike_days = extend_autolike_subscription

    async def cooldown2220_nao_antes_de(
        self, game_id: str
    ) -> int | None:
        """Cooldown 24h+2min da etapa 2.000 do ID (None = sem entrega)."""
        try:
            async with self.db.execute(
                "SELECT nao_antes_de FROM autolike2220_cooldown "
                "WHERE game_id = ?",
                (str(game_id),),
            ) as cur:
                row = await cur.fetchone()
        except Exception:  # noqa: BLE001 - tabela ainda não criada
            return None
        return int(row["nao_antes_de"]) if row else None

    async def due_autolike2220(self, limit: int = 50) -> list[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE status = 'active' AND sends_done < days_total AND provider = 'reserva2220' "
            "AND next_send_at <= ? ORDER BY next_send_at ASC, id ASC LIMIT ?",
            (now, int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def finish_autolike2220_day(
        self, subscription_id: int, *, dia_descontado: bool,
        result_text: str = "", nickname: str | None = None,
        likes_before: int | None = None, likes_after: int | None = None,
        likes_sent: int = 0,
    ) -> dict[str, Any] | None:
        """Fecha o dia do 2220: agenda a próxima janela 04:10 e, só com
        entrega confirmada (dia_descontado), conta 1 dia e grava histórico."""
        now = int(time.time())
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
            (int(subscription_id),),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        sends_done = min(int(row["days_total"]), int(row["sends_done"]) + (1 if dia_descontado else 0))
        days_total = int(row["days_total"])
        if row["status"] == "cancelled":
            status = "cancelled"
        else:
            status = "completed" if sends_done >= days_total else "active"
        next_send_at = (
            0 if status != "active"
            else next_autolike_window_epoch(str(row["provider"] or ""), now)
        )
        await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions SET sends_done = ?, "
            "last_sent_at = ?, next_send_at = ?, status = ?, last_result = ?, "
            "updated_at = ? WHERE id = ?",
            (sends_done, now if dia_descontado else row["last_sent_at"],
             next_send_at, status, result_text, now, int(subscription_id)),
        )
        if dia_descontado:
            await self.db.execute(
                "INSERT INTO ffhub_autolike_history (subscription_id, game_id, "
                "nickname, likes_before, likes_after, likes_sent, raw_result, "
                "sent_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (int(subscription_id), str(row["game_id"]), nickname,
                 likes_before, likes_after, max(0, int(likes_sent)),
                 result_text, now),
            )
        await self.db.commit()
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
            (int(subscription_id),),
        ) as cur:
            updated = await cur.fetchone()
        return dict(updated) if updated else None

    async def create_autolike720_subscription(
        self, order_id: int, user_id: int, game_id: str, days_total: int,
    ) -> tuple[int, bool]:
        """Assinatura 720 (provider kasane720), janela fixa 06:10 BRT.

        Mesma regra do 2220, janela 06:10: compra antes das 06:10 entra hoje;
        depois, amanhã. Sem catch-up (janela perdida vai pro dia seguinte).
        Recompra mesmo usuário+ID+plano soma dias (nunca duplica).
        """
        now = int(time.time())
        due_today = autolike_window_due_epoch("kasane720", now)
        next_send = due_today if now < due_today else next_autolike_window_epoch("kasane720", now)
        return await self._create_autolike_subscription(
            provider="kasane720", order_id=order_id, user_id=user_id,
            game_id=game_id, days_total=days_total, next_send_at=next_send,
        )

    async def autolike720_subscriptions_for(
        self, *, user_id: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE user_id = ? AND provider = 'kasane720' "
            "ORDER BY id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def autolike720_history(
        self, subscription_id: int, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Histórico por dia do 720 (tentativas), formato do Meus envios."""
        try:
            async with self.db.execute(
                "SELECT * FROM autolike720_attempts "
                "WHERE subscription_id = ? ORDER BY data_brt DESC, id DESC LIMIT ?",
                (int(subscription_id), int(limit)),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        except Exception:  # noqa: BLE001 - tabela ainda não criada
            return []
        for row in rows:
            row["nickname"] = row.get("nick")
            row["stage1_sent"] = row.get("scarpe_entrou")
            row["stage2_sent"] = row.get("ffl_entrou")
            row["raw_result"] = (
                '{"primeira_etapa": %s, "segunda_etapa": %s}'
                % (row.get("scarpe_entrou") or "null",
                   row.get("ffl_entrou") or "null")
            )
            row["likes_before"] = row.get("scarpe_antes")
            row["likes_after"] = row.get("ffl_depois") or row.get("scarpe_depois")
            row["likes_sent"] = row.get("total_entrou") or 0
            row["sent_at"] = row.get("concluido_em") or row.get("atualizado_em")
        return rows

    async def due_autolike720(self, limit: int = 50) -> list[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE status = 'active' AND sends_done < days_total AND provider = 'kasane720' "
            "AND next_send_at <= ? ORDER BY next_send_at ASC, id ASC LIMIT ?",
            (now, int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def finish_autolike720_day(
        self, subscription_id: int, *, dia_descontado: bool,
        result_text: str = "", nickname: str | None = None,
        likes_before: int | None = None, likes_after: int | None = None,
        likes_sent: int = 0,
    ) -> dict[str, Any] | None:
        """Fecha o dia do 720: mesma mecânica do 2220, janela 06:10."""
        return await self.finish_autolike2220_day(
            subscription_id,
            dia_descontado=dia_descontado,
            result_text=result_text,
            nickname=nickname,
            likes_before=likes_before,
            likes_after=likes_after,
            likes_sent=likes_sent,
        )

    async def create_ffhub_autolike_subscription(
        self,
        order_id: int,
        user_id: int,
        game_id: str,
        days_total: int,
    ) -> int:
        sub_id, _merged = await self._create_autolike_subscription(
            provider="ffhub", order_id=order_id, user_id=user_id,
            game_id=game_id, days_total=days_total,
            next_send_at=next_autolike_window_epoch("ffhub"),
        )
        return sub_id

    async def create_owner_ffhub_autolike_subscription(
        self,
        user_id: int,
        game_id: str,
        days_total: int,
        notify_chat_id: int | None = None,
        notify_thread_id: int | None = None,
    ) -> tuple[int, bool]:
        """Cria Auto-Like FFHub manual do dono sem precisar de pedido/PIX.

        Retorna (subscription_id, created). Se já existir uma assinatura ativa
        para o mesmo ID, não duplica os envios.
        """
        now = int(time.time())
        days_total = max(1, int(days_total))

        async with self.db.execute(
            "SELECT id FROM ffhub_autolike_subscriptions "
            "WHERE game_id = ? AND status = 'active' AND provider = 'ffhub' "
            "ORDER BY id DESC LIMIT 1",
            (str(game_id),),
        ) as cur:
            existing = await cur.fetchone()
        if existing:
            existing_id = int(existing["id"])
            if notify_chat_id is not None:
                await self.db.execute(
                    "UPDATE ffhub_autolike_subscriptions "
                    "SET notify_chat_id = ?, notify_thread_id = ?, updated_at = ? "
                    "WHERE id = ?",
                    (
                        int(notify_chat_id),
                        int(notify_thread_id) if notify_thread_id is not None else None,
                        now,
                        existing_id,
                    ),
                )
                await self.db.commit()
            return existing_id, False

        async with self.db.execute(
            "SELECT MIN(order_id) AS min_id FROM ffhub_autolike_subscriptions "
            "WHERE order_id < 0"
        ) as cur:
            row = await cur.fetchone()
        min_id = int(row["min_id"]) if row and row["min_id"] is not None else 0
        synthetic_order_id = min_id - 1 if min_id < 0 else -1

        cur = await self.db.execute(
            """
            INSERT INTO ffhub_autolike_subscriptions
                (order_id, user_id, game_id, days_total, sends_done,
                 next_send_at, status, notify_chat_id, notify_thread_id,
                 provider, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, 'active', ?, ?, 'ffhub', ?, ?)
            """,
            (
                synthetic_order_id,
                int(user_id),
                str(game_id),
                days_total,
                next_autolike_window_epoch("ffhub", now),
                int(notify_chat_id) if notify_chat_id is not None else None,
                int(notify_thread_id) if notify_thread_id is not None else None,
                now,
                now,
            ),
        )
        await self.db.commit()
        return int(cur.lastrowid), True

    async def active_ffhub_autolikes(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE status = 'active' AND sends_done < days_total AND provider = 'ffhub' "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def cancel_ffhub_autolike_by_uid(self, game_id: str) -> int:
        cur = await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET status = 'cancelled', updated_at = ? "
            "WHERE game_id = ? AND status = 'active' AND provider = 'ffhub'",
            (int(time.time()), str(game_id)),
        )
        await self.db.commit()
        return int(cur.rowcount or 0)

    async def is_autolike_active(self, subscription_id: int) -> bool:
        async with self.db.execute(
            "SELECT 1 FROM ffhub_autolike_subscriptions "
            "WHERE id = ? AND status = 'active' AND sends_done < days_total",
            (int(subscription_id),),
        ) as cur:
            return await cur.fetchone() is not None

    async def active_autolikes_all(self, limit: int = 100) -> list[dict[str, Any]]:
        """Assinaturas ativas do Auto Like 500 (ffhub) e 220 (autosystem)."""
        async with self.db.execute(
            """
            SELECT
                s.*,
                (
                    SELECT h.nickname
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                      AND h.nickname IS NOT NULL
                      AND h.nickname != ''
                    ORDER BY h.sent_at DESC, h.id DESC
                    LIMIT 1
                ) AS nickname
            FROM ffhub_autolike_subscriptions s
            WHERE s.status = 'active' AND s.sends_done < s.days_total
            ORDER BY s.provider, s.created_at DESC
            LIMIT ?
            """,
            (int(limit),),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_autolike_subscription(
        self, subscription_id: int
    ) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
            (int(subscription_id),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def _autolike_paid_totals(self, sub: dict[str, Any]) -> tuple[int, int]:
        """(dias pagos, centavos pagos) dos pedidos ligados à assinatura.

        Pedido inicial + recompras que somaram dias (autolike_merged_orders).
        Ativação manual do dono (order_id negativo, sem pedido) = 0/0: dia
        bônus/grátis nunca vira saldo. Valor do pedido já é o efetivamente
        pago (revendedor pagou com desconto, estorna pelo desconto).
        """
        order_ids: list[int] = []
        if int(sub.get("order_id") or 0) > 0:
            order_ids.append(int(sub["order_id"]))
        async with self.db.execute(
            "SELECT order_id FROM autolike_merged_orders WHERE subscription_id = ?",
            (int(sub["id"]),),
        ) as cur:
            order_ids.extend(int(r["order_id"]) for r in await cur.fetchall())
        if not order_ids:
            return 0, 0
        marks = ",".join("?" for _ in order_ids)
        async with self.db.execute(
            f"SELECT amount, plan_days, status FROM orders WHERE id IN ({marks})",
            tuple(order_ids),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        from decimal import Decimal, ROUND_HALF_UP

        paid_days = 0
        paid_cents = 0
        for row in rows:
            if str(row.get("status") or "") in ("pending", "expired", "failed"):
                continue
            days = int(row.get("plan_days") or 0)
            if days <= 0:
                continue
            cents = int(
                (Decimal(str(row.get("amount") or "0")) * 100).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            if cents <= 0:
                continue
            paid_days += days
            paid_cents += cents
        return paid_days, paid_cents

    async def _autolike_refund_quote_row(self, sub: dict[str, Any]) -> dict[str, Any]:
        """Cotação do estorno (sem gravar): dias restantes pagos x preço/dia.

        Regra: envios feitos consomem primeiro os dias pagos; dia bônus do
        dono não estorna; recompra entra na média ponderada (total pago /
        total de dias pagos); nunca estorna mais que o pago pelos dias que
        restam, nem de novo o que uma remoção anterior já estornou.
        """
        from decimal import Decimal, ROUND_HALF_UP

        done = int(sub.get("sends_done") or 0)
        total = int(sub.get("days_total") or 0)
        days_left = max(0, total - done)
        paid_days, paid_cents = await self._autolike_paid_totals(sub)
        async with self.db.execute(
            "SELECT COALESCE(SUM(refund_days),0) AS d, "
            "COALESCE(SUM(refund_cents),0) AS c FROM autolike_removals "
            "WHERE subscription_id = ?",
            (int(sub["id"]),),
        ) as cur:
            prev = await cur.fetchone()
        prev_days = int(prev["d"] or 0) if prev else 0
        prev_cents = int(prev["c"] or 0) if prev else 0
        refund_days = min(days_left, max(0, paid_days - done - prev_days))
        refund_cents = 0
        if paid_days > 0 and refund_days > 0:
            refund_cents = int(
                (Decimal(paid_cents) * refund_days / Decimal(paid_days)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            refund_cents = max(0, min(refund_cents, paid_cents - prev_cents))
        nickname = sub.get("nickname")
        if not nickname:
            async with self.db.execute(
                "SELECT nickname FROM ffhub_autolike_history "
                "WHERE subscription_id = ? AND nickname IS NOT NULL "
                "AND nickname != '' ORDER BY sent_at DESC, id DESC LIMIT 1",
                (int(sub["id"]),),
            ) as cur:
                row = await cur.fetchone()
            nickname = row["nickname"] if row else None
        return {
            **sub,
            "nickname": nickname,
            "days_left": days_left,
            "paid_days": paid_days,
            "paid_cents": paid_cents,
            "refund_days": refund_days,
            "refund_cents": refund_cents,
        }

    async def autolike_refund_quote(
        self, subscription_id: int
    ) -> dict[str, Any] | None:
        sub = await self.get_autolike_subscription(int(subscription_id))
        if not sub:
            return None
        return await self._autolike_refund_quote_row(sub)

    @_serialized
    async def remove_autolike_subscription(
        self,
        subscription_id: int,
        *,
        removed_by: str = "client",
        actor_user_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Remove o ID e estorna os dias restantes pagos pro saldo.

        Transacional e idempotente: a transição active->cancelled dentro da
        transação é a trava; toque duplo/retry vê 'cancelled' e devolve
        already_removed sem estornar de novo. Para envios na hora
        (next_send_at=0 + status cancelled; rodada confere is_autolike_active
        antes de cada etapa). Histórico preservado em autolike_removals.
        """
        now = int(time.time())
        await self._begin()
        try:
            async with self.db.execute(
                "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
                (int(subscription_id),),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                await self.db.rollback()
                return None
            sub = dict(row)
            if sub.get("status") != "active":
                await self.db.rollback()
                quote = await self._autolike_refund_quote_row(sub)
                quote["already_removed"] = True
                quote["refund_cents"] = 0
                quote["refund_days"] = 0
                return quote
            quote = await self._autolike_refund_quote_row(sub)
            cur = await self.db.execute(
                "UPDATE ffhub_autolike_subscriptions "
                "SET status = 'cancelled', next_send_at = 0, updated_at = ? "
                "WHERE id = ? AND status = 'active'",
                (now, int(subscription_id)),
            )
            if not cur.rowcount:
                await self.db.rollback()
                quote["already_removed"] = True
                quote["refund_cents"] = 0
                quote["refund_days"] = 0
                return quote
            if int(sub.get("order_id") or 0) > 0:
                await self.db.execute(
                    "UPDATE orders SET status = 'cancelled', updated_at = ? "
                    "WHERE id = ? AND status = 'active'",
                    (now, int(sub["order_id"])),
                )
            refund_cents = int(quote["refund_cents"])
            await self.db.execute(
                "INSERT INTO autolike_removals (subscription_id, user_id, "
                "game_id, provider, removed_by, actor_user_id, days_left, "
                "refund_days, refund_cents, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(subscription_id), int(sub["user_id"]),
                    str(sub["game_id"]), str(sub.get("provider") or ""),
                    str(removed_by),
                    int(actor_user_id) if actor_user_id is not None else None,
                    int(quote["days_left"]), int(quote["refund_days"]),
                    refund_cents, now,
                ),
            )
            if refund_cents > 0:
                await self.db.execute(
                    "INSERT INTO wallets (user_id, balance_cents, updated_at) "
                    "VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                    "balance_cents = wallets.balance_cents + excluded.balance_cents, "
                    "updated_at = excluded.updated_at",
                    (int(sub["user_id"]), refund_cents, now),
                )
                await self.db.execute(
                    "INSERT INTO wallet_transactions (user_id, amount_cents, "
                    "kind, order_id, description, purpose, created_at) "
                    "VALUES (?, ?, 'autolike_refund', NULL, ?, "
                    "'autolike_refund', ?)",
                    (
                        int(sub["user_id"]), refund_cents,
                        f"Estorno Auto Like {sub.get('provider') or ''} "
                        f"ID {sub['game_id']} "
                        f"({int(quote['refund_days'])} dias restantes)",
                        now,
                    ),
                )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        quote["status"] = "cancelled"
        quote["already_removed"] = False
        quote["removed_by"] = str(removed_by)
        quote["balance_cents"] = await self.get_balance_cents(int(sub["user_id"]))
        return quote

    async def _cancel_autolikes_where(
        self, where: str, params: tuple[Any, ...], *, removed_by: str = "owner",
        actor_user_id: int | None = None,
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT id FROM ffhub_autolike_subscriptions "
            f"WHERE status = 'active' AND {where}",
            params,
        ) as cur:
            ids = [int(r["id"]) for r in await cur.fetchall()]
        removed = []
        for sub_id in ids:
            result = await self.remove_autolike_subscription(
                sub_id, removed_by=removed_by, actor_user_id=actor_user_id
            )
            if result and not result.get("already_removed"):
                removed.append(result)
        return removed

    async def cancel_autolike_by_uid(
        self, game_id: str, *, actor_user_id: int | None = None
    ) -> list[dict[str, Any]]:
        """Dono remove o ID de todos os planos, com estorno ao cliente."""
        return await self._cancel_autolikes_where(
            "game_id = ?", (str(game_id),), actor_user_id=actor_user_id
        )

    async def cancel_autolike_subscription(
        self, subscription_id: int, *, actor_user_id: int | None = None
    ) -> list[dict[str, Any]]:
        return await self._cancel_autolikes_where(
            "id = ?", (int(subscription_id),), actor_user_id=actor_user_id
        )

    async def get_ffhub_autolike_status(
        self, game_id: str
    ) -> Optional[dict[str, Any]]:
        """Retorna a assinatura mais recente do ID com totais e última entrega."""
        async with self.db.execute(
            """
            SELECT
                s.*,
                COALESCE((
                    SELECT SUM(h.likes_sent)
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                ), 0) AS total_likes_sent,
                (
                    SELECT h.nickname
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                      AND h.nickname IS NOT NULL
                      AND h.nickname != ''
                    ORDER BY h.sent_at DESC, h.id DESC
                    LIMIT 1
                ) AS nickname,
                (
                    SELECT h.likes_sent
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                    ORDER BY h.sent_at DESC, h.id DESC
                    LIMIT 1
                ) AS last_likes_sent,
                (
                    SELECT h.likes_before
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                    ORDER BY h.sent_at DESC, h.id DESC
                    LIMIT 1
                ) AS last_likes_before,
                (
                    SELECT h.likes_after
                    FROM ffhub_autolike_history h
                    WHERE h.subscription_id = s.id
                    ORDER BY h.sent_at DESC, h.id DESC
                    LIMIT 1
                ) AS last_likes_after
            FROM ffhub_autolike_subscriptions s
            WHERE s.game_id = ? AND s.provider = 'ffhub'
            ORDER BY (s.status = 'active') DESC, s.id DESC
            LIMIT 1
            """,
            (str(game_id),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def active_ffhub_autolikes_with_stats(
        self, limit: int = 100
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            """
            SELECT
                s.*,
                COALESCE(SUM(h.likes_sent), 0) AS total_likes_sent,
                (
                    SELECT h2.nickname
                    FROM ffhub_autolike_history h2
                    WHERE h2.subscription_id = s.id
                      AND h2.nickname IS NOT NULL
                      AND h2.nickname != ''
                    ORDER BY h2.sent_at DESC, h2.id DESC
                    LIMIT 1
                ) AS nickname,
                (
                    SELECT h3.likes_sent
                    FROM ffhub_autolike_history h3
                    WHERE h3.subscription_id = s.id
                    ORDER BY h3.sent_at DESC, h3.id DESC
                    LIMIT 1
                ) AS last_likes_sent
            FROM ffhub_autolike_subscriptions s
            LEFT JOIN ffhub_autolike_history h
              ON h.subscription_id = s.id
            WHERE s.status = 'active' AND s.sends_done < s.days_total AND s.provider = 'ffhub'
            GROUP BY s.id
            ORDER BY s.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def due_ffhub_autolikes(self, limit: int = 50) -> list[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions "
            "WHERE status = 'active' AND sends_done < days_total AND provider = 'ffhub' "
            "AND next_send_at <= ? "
            "ORDER BY next_send_at ASC LIMIT ?",
            (now, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def reserve_ffhub_autolike_attempt(self, subscription_id: int) -> None:
        now = int(time.time())
        async with self.db.execute(
            "SELECT provider FROM ffhub_autolike_subscriptions WHERE id = ?",
            (subscription_id,),
        ) as cur:
            row = await cur.fetchone()
        provider = str(row["provider"] or "") if row else ""
        await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET next_send_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'active' AND sends_done < days_total",
            (next_autolike_window_epoch(provider, now), now, subscription_id),
        )
        await self.db.commit()

    async def complete_ffhub_autolike_send(
        self,
        subscription_id: int,
        result_text: str = "",
        *,
        nickname: str | None = None,
        likes_before: int | None = None,
        likes_after: int | None = None,
        likes_sent: int | None = None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
            (subscription_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None

        days_total = int(row["days_total"])
        sends_done = min(days_total, int(row["sends_done"]) + 1)
        if row["status"] == "cancelled":
            # Removido pelo dono durante o envio: registra o que já saiu,
            # mas não reativa a assinatura.
            status = "cancelled"
        else:
            status = "completed" if sends_done >= days_total else "active"

        if status != "active":
            next_send_at = 0
        else:
            next_send_at = next_autolike_window_epoch(str(row["provider"] or ""), now)

        sent_value = max(0, int(likes_sent or 0))
        before_value = int(likes_before) if likes_before is not None else None
        after_value = int(likes_after) if likes_after is not None else None

        await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET sends_done = ?, last_sent_at = ?, next_send_at = ?, "
            "status = ?, last_result = ?, updated_at = ? WHERE id = ?",
            (
                sends_done,
                now,
                next_send_at,
                status,
                result_text,
                now,
                subscription_id,
            ),
        )

        await self.db.execute(
            """
            INSERT INTO ffhub_autolike_history
                (subscription_id, game_id, nickname, likes_before,
                 likes_after, likes_sent, raw_result, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                subscription_id,
                str(row["game_id"]),
                nickname,
                before_value,
                after_value,
                sent_value,
                result_text,
                now,
            ),
        )
        await self.db.commit()

        async with self.db.execute(
            "SELECT * FROM ffhub_autolike_subscriptions WHERE id = ?",
            (subscription_id,),
        ) as cur:
            updated = await cur.fetchone()
        return dict(updated) if updated else None

    async def retry_ffhub_autolike_later(
        self, subscription_id: int, result_text: str = "", delay_seconds: int = 900
    ) -> None:
        # Sem retry no mesmo dia: a próxima tentativa é a janela fixa do dia
        # seguinte da modalidade. A entrega segue pendente no total do plano.
        # (delay_seconds mantido por compatibilidade de assinatura; ignorado.)
        now = int(time.time())
        async with self.db.execute(
            "SELECT provider FROM ffhub_autolike_subscriptions WHERE id = ?",
            (subscription_id,),
        ) as cur:
            row = await cur.fetchone()
        provider = str(row["provider"] or "") if row else ""
        await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET next_send_at = ?, last_result = ?, updated_at = ? "
            "WHERE id = ? AND status = 'active' AND sends_done < days_total",
            (
                next_autolike_window_epoch(provider, now),
                result_text,
                now,
                subscription_id,
            ),
        )
        await self.db.commit()

    async def defer_autolike_no_delivery(
        self,
        subscription_id: int,
        result_text: str = "",
    ) -> int | None:
        """Envio que voltou com 0 likes: não conta como entrega do plano.

        Sem retry no mesmo dia: a próxima tentativa é a janela fixa do dia
        seguinte da modalidade. Devolve o horário da próxima tentativa
        (epoch) ou None se a assinatura não está ativa.
        """
        now = int(time.time())
        async with self.db.execute(
            "SELECT provider FROM ffhub_autolike_subscriptions WHERE id = ?",
            (subscription_id,),
        ) as cur:
            row = await cur.fetchone()
        provider = str(row["provider"] or "") if row else ""
        next_at = next_autolike_window_epoch(provider, now)
        cur = await self.db.execute(
            "UPDATE ffhub_autolike_subscriptions "
            "SET next_send_at = ?, last_result = ?, updated_at = ? "
            "WHERE id = ? AND status = 'active' AND sends_done < days_total",
            (next_at, result_text, now, subscription_id),
        )
        await self.db.commit()
        return next_at if cur.rowcount else None

    async def create_autosystem_autolike_subscription(
        self,
        order_id: int,
        user_id: int,
        game_id: str,
        days_total: int,
    ) -> int:
        sub_id, _merged = await self._create_autolike_subscription(
            provider="autosystem", order_id=order_id, user_id=user_id,
            game_id=game_id, days_total=days_total,
            next_send_at=next_autolike_window_epoch("autosystem"),
        )
        return sub_id

    async def due_autosystem_autolikes(
        self,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        now = int(time.time())
        async with self.db.execute(
            """
            SELECT * FROM ffhub_autolike_subscriptions
            WHERE status = 'active' AND sends_done < days_total
              AND provider = 'autosystem'
              AND next_send_at <= ?
            ORDER BY next_send_at ASC
            LIMIT ?
            """,
            (now, int(limit)),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    # ----- Gift cards -----
    async def create_gift_card(
        self,
        code: str,
        amount_cents: int,
        created_by: int,
        max_uses: int = 1,
        expires_at: int = 0,
    ) -> None:
        await self.db.execute(
            """
            INSERT INTO gift_cards
                (code, amount_cents, max_uses, uses_count, created_by,
                 expires_at, is_active, created_at)
            VALUES (?, ?, ?, 0, ?, ?, 1, ?)
            """,
            (
                str(code).upper(),
                max(1, int(amount_cents)),
                max(1, int(max_uses)),
                int(created_by),
                max(0, int(expires_at)),
                int(time.time()),
            ),
        )
        await self.db.commit()

    async def get_gift_card(self, code: str) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM gift_cards WHERE code = ?",
            (str(code).strip().upper(),),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def revoke_gift_card(self, code: str) -> bool:
        cur = await self.db.execute(
            "UPDATE gift_cards SET is_active = 0 WHERE code = ?",
            (str(code).strip().upper(),),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    @_serialized
    async def redeem_gift_card(
        self,
        code: str,
        user_id: int,
    ) -> tuple[bool, str, int, int]:
        code = str(code).strip().upper()
        user_id = int(user_id)
        now = int(time.time())

        await self._begin()
        try:
            async with self.db.execute(
                "SELECT * FROM gift_cards WHERE code = ?",
                (code,),
            ) as cur:
                card = await cur.fetchone()

            if not card:
                await self.db.rollback()
                return False, "Gift Card não encontrado.", 0, 0

            data = dict(card)
            if not int(data.get("is_active") or 0):
                await self.db.rollback()
                return False, "Este Gift Card está desativado.", 0, 0
            if int(data.get("expires_at") or 0) > 0 and int(data["expires_at"]) <= now:
                await self.db.rollback()
                return False, "Este Gift Card expirou.", 0, 0
            if int(data.get("uses_count") or 0) >= int(data.get("max_uses") or 1):
                await self.db.rollback()
                return False, "Este Gift Card já foi totalmente utilizado.", 0, 0

            async with self.db.execute(
                "SELECT 1 FROM gift_card_redemptions "
                "WHERE code = ? AND user_id = ? LIMIT 1",
                (code, user_id),
            ) as cur:
                already = await cur.fetchone()
            if already:
                await self.db.rollback()
                return False, "Você já resgatou este Gift Card.", 0, 0

            amount_cents = int(data["amount_cents"])

            async with self.db.execute(
                "SELECT balance_cents FROM wallets WHERE user_id = ?",
                (user_id,),
            ) as cur:
                wallet = await cur.fetchone()
            current = int(wallet["balance_cents"]) if wallet else 0
            new_balance = current + amount_cents

            await self.db.execute(
                """
                INSERT INTO wallets (user_id, balance_cents, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    balance_cents = excluded.balance_cents,
                    updated_at = excluded.updated_at
                """,
                (user_id, new_balance, now),
            )
            await self.db.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount_cents, kind, order_id, description,
                     purpose, created_at)
                VALUES (?, ?, 'gift_card', NULL, ?, 'gift_card', ?)
                """,
                (user_id, amount_cents, f"Gift Card {code}", now),
            )
            await self.db.execute(
                """
                INSERT INTO gift_card_redemptions
                    (code, user_id, amount_cents, redeemed_at)
                VALUES (?, ?, ?, ?)
                """,
                (code, user_id, amount_cents, now),
            )
            await self.db.execute(
                "UPDATE gift_cards SET uses_count = uses_count + 1 WHERE code = ?",
                (code,),
            )
            await self.db.commit()
            return True, "Gift Card resgatado.", amount_cents, new_balance
        except Exception:
            await self.db.rollback()
            raise

    async def set_autolike_region(
        self,
        *,
        region: str,
        order_id: int | None = None,
        subscription_id: int | None = None,
    ) -> None:
        """Salva a região (sigla do servidor) escolhida para o Auto Like."""
        if order_id is not None:
            where, value = "order_id = ?", int(order_id)
        elif subscription_id is not None:
            where, value = "id = ?", int(subscription_id)
        else:
            return
        await self.db.execute(
            f"UPDATE ffhub_autolike_subscriptions SET region = ? WHERE {where}",
            (str(region).upper()[:8], value),
        )
        await self.db.commit()

    async def autolike_daily_summary(
        self, start_ts: int, end_ts: int
    ) -> dict[str, dict[str, int]]:
        """Totais de envios de Auto Like no intervalo, separados por provedor.

        provider 'autosystem' = Auto Like 220; 'ffhub' = Auto Like 500/1000.
        """
        async with self.db.execute(
            """
            SELECT COALESCE(s.provider, 'ffhub') AS provider,
                   COUNT(h.id) AS sends,
                   COUNT(DISTINCT h.game_id) AS uids,
                   COALESCE(SUM(h.likes_sent), 0) AS likes
            FROM ffhub_autolike_history h
            LEFT JOIN ffhub_autolike_subscriptions s
                   ON s.id = h.subscription_id
            WHERE h.sent_at >= ? AND h.sent_at < ?
            GROUP BY COALESCE(s.provider, 'ffhub')
            """,
            (int(start_ts), int(end_ts)),
        ) as cur:
            rows = await cur.fetchall()
        return {
            str(r["provider"]): {
                "sends": int(r["sends"] or 0),
                "uids": int(r["uids"] or 0),
                "likes": int(r["likes"] or 0),
            }
            for r in rows
        }

    # ----- Configurações privadas do dono -----
    # Token do Mercado Pago: nunca grava no banco (só env do servidor)
    # e, se existir valor antigo no banco, a env vence na leitura —
    # inclusive no private_setting do boot, que lê all_owner_settings.
    MP_TOKEN_SETTING = "MERCADOPAGO_ACCESS_TOKEN"

    async def get_owner_setting(self, key: str) -> str | None:
        if key == self.MP_TOKEN_SETTING:
            env_value = (os.getenv(self.MP_TOKEN_SETTING) or "").strip()
            if env_value:
                return env_value
        async with self.db.execute(
            "SELECT value FROM owner_settings WHERE key = ?", (key,)
        ) as cur:
            row = await cur.fetchone()
        return str(row["value"]) if row else None

    async def set_owner_setting(self, key: str, value: str) -> None:
        if key == self.MP_TOKEN_SETTING and str(value or "").strip():
            raise ValueError(
                "Token do Mercado Pago não é salvo no banco: defina "
                "MERCADOPAGO_ACCESS_TOKEN nas variáveis de ambiente "
                "do servidor e reinicie."
            )
        await self.db.execute(
            """
            INSERT INTO owner_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, int(time.time())),
        )
        await self.db.commit()

    async def all_owner_settings(self) -> dict[str, str]:
        async with self.db.execute(
            "SELECT key, value FROM owner_settings"
        ) as cur:
            rows = await cur.fetchall()
        settings = {str(r["key"]): str(r["value"]) for r in rows}
        env_token = (os.getenv(self.MP_TOKEN_SETTING) or "").strip()
        if env_token:
            # Env vence o banco (private_setting do boot lê daqui).
            settings[self.MP_TOKEN_SETTING] = env_token
        return settings

    # ----- Product settings (preço / estoque geridos pelo admin) -----
    async def init_product_settings(self, products: dict) -> None:
        """Garante uma linha por produto do catálogo (não sobrescreve valores existentes)."""
        for code, product in products.items():
            await self.db.execute(
                "INSERT OR IGNORE INTO product_settings (code, price, stock) VALUES (?, ?, ?)",
                (code, str(product.price), -1),
            )
        await self.db.commit()

    async def get_product_setting(self, code: str) -> Optional[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM product_settings WHERE code = ?", (code,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def all_product_settings(self) -> dict[str, dict[str, Any]]:
        async with self.db.execute("SELECT * FROM product_settings") as cur:
            rows = await cur.fetchall()
        return {r["code"]: dict(r) for r in rows}

    async def set_price(self, code: str, price: str) -> None:
        await self.db.execute(
            """
            INSERT INTO product_settings (code, price, stock)
            VALUES (?, ?, -1)
            ON CONFLICT(code) DO UPDATE SET price = excluded.price
            """,
            (code, price),
        )
        await self.db.commit()

    async def set_stock(self, code: str, stock: int) -> None:
        await self.db.execute(
            """
            INSERT INTO product_settings (code, price, stock)
            VALUES (?, NULL, ?)
            ON CONFLICT(code) DO UPDATE SET stock = excluded.stock
            """,
            (code, stock),
        )
        await self.db.commit()

    async def decrement_stock(self, code: str) -> None:
        """Baixa 1 do estoque, exceto quando ilimitado (-1). Não deixa negativo."""
        await self.db.execute(
            "UPDATE product_settings SET stock = stock - 1 "
            "WHERE code = ? AND stock > 0",
            (code,),
        )
        await self.db.commit()
