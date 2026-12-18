"""Preços e motor de compra dos produtos da loja (kasane).

Dinheiro:
- Débito de saldo UMA vez por pedido (spend_wallet_once, idempotente).
- Falha terminal comprovada devolve o restante UMA vez por finalidade
 (credit_wallet_once, purpose='refund'; parcial anterior não bloqueia
 nem duplica) e marca o pedido como refunded.
- Incerto (ou polling esgotado sem terminal) NÃO devolve nem reexecuta:
 pedido vai para review e os donos são avisados.
- A execução repete sempre a MESMA chave_idempotencia do pedido local.
- Token nunca é logado/guardado: o pedido guarda só o destino mascarado.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import math
import re
from decimal import Decimal

from app.database import Database
from app.services.kasane_products import (
    KasaneNetworkError,
    KasaneProduct,
    KasaneProductsApi,
)
from app.utils import format_price

logger = logging.getLogger(__name__)

PRODUCT_CODE = "kasane_produto"

# Ajustes do dono (owner_settings), sem código:
#   KASANE_PROD_PRICE_<chave> = "12.90"  (preço fixo; vazio = padrão)
#   KASANE_PROD_OFF_<chave>   = "1"      (produto desativado)
#   KASANE_CAT_OFF_<tipo>     = "1"      (categoria desativada)
PRICE_PREFIX = "KASANE_PROD_PRICE_"
OFF_PREFIX = "KASANE_PROD_OFF_"
CAT_OFF_PREFIX = "KASANE_CAT_OFF_"

DEFAULT_PASSE_CENTS = 500   # R$ 5,00
DEFAULT_NINJA_CENTS = 2500  # R$ 25,00

# Status terminais da kasane que comprovam que nada foi entregue: devolve.
REFUND_STATUSES = {
    "cancelado",
    "sem_saldo",
    "destino_invalido",
    "erro",
    "divergencia",
    "nao_achado",
}
# Repete a mesma chave até terminal.
RETRY_HTTP = {202, 429, 503}

_ID_RE = re.compile(r"^\d{5,20}$")


def valid_destino_id(value: str) -> bool:
    return bool(_ID_RE.match((value or "").strip()))


def valid_destino_token(value: str) -> bool:
    token = (value or "").strip()
    return 6 <= len(token) <= 4000 and not any(ch.isspace() for ch in token)


def mask_destino(destino: str, tipo_destino: str) -> str:
    destino = (destino or "").strip()
    if tipo_destino == "id":
        return destino
    if len(destino) <= 8:
        return "••••"
    return f"{destino[:4]}••••{destino[-4:]}"


def round_up_90(cents: float) -> int:
    """Menor valor >= cents terminando em ,90."""
    value = int(math.ceil(cents))
    rest = value % 100
    if rest == 90:
        return value
    if rest < 90:
        return value - rest + 90
    return value - rest + 190


def default_price_cents(product: KasaneProduct) -> int | None:
    """Preço padrão de venda, sem ajuste do dono.

 passe R$ 5,00 · ninja R$ 25,00 · diamantes custo+40% arredondado ,90 ·
 itens/pacotes custo+40% (mínimo custo+R$ 2) arredondado ,90.
 Os preços de diamantes da kasane nasceram inativos/não confirmados,
 então vale a fórmula sobre o custo do catálogo.
 """
    if product.tipo == "passe":
        return DEFAULT_PASSE_CENTS
    if product.tipo == "ninja":
        return DEFAULT_NINJA_CENTS
    custo = product.custo_centavos
    if not custo or custo <= 0:
        return None
    if product.tipo == "dima":
        return round_up_90(custo * 1.4)
    return round_up_90(max(custo * 1.4, custo + 200))


async def product_disabled(db: Database, product: KasaneProduct) -> bool:
    if await db.get_owner_setting(f"{CAT_OFF_PREFIX}{product.tipo}") == "1":
        return True
    return await db.get_owner_setting(f"{OFF_PREFIX}{product.chave}") == "1"


def _cents_from(raw) -> int | None:
    try:
        value = Decimal(str(raw)).quantize(Decimal("0.01"))
    except Exception:  # noqa: BLE001 - ajuste inválido cai no padrão
        return None
    if value <= 0:
        return None
    return int((value * 100).to_integral_value())


async def set_dima_price(db: Database, quantidade: int, value) -> None:
    """Grava o preço dos diamantes nos DOIS lugares (loja nova + menu antigo).

 ``value`` Decimal/str = novo preço; None = reset (volta à fórmula).
 Sem isso, ``/preco dima200 8,50`` mudava só o menu antigo (product_settings
 ``dima_200``) e a Loja de produtos seguia na fórmula custo+40%.
 """
    qty = int(quantidade)
    if value is None:
        await db.set_owner_setting(f"{PRICE_PREFIX}dima:{qty}", "")
        await db.set_price(f"dima_{qty}", "0.00")
        return
    text = f"{Decimal(str(value)).quantize(Decimal('0.01')):.2f}"
    await db.set_owner_setting(f"{PRICE_PREFIX}dima:{qty}", text)
    await db.set_price(f"dima_{qty}", text)


async def price_cents_for(
    db: Database, product: KasaneProduct, user_id: int
) -> int | None:
    """Preço de venda p/ o usuário (ajuste do dono > padrão). Loja não é likes: revendedor paga preço normal, sem desconto (2026-12-17)."""
    if not product.vendavel or await product_disabled(db, product):
        return None
    override = await db.get_owner_setting(f"{PRICE_PREFIX}{product.chave}")
    cents = _cents_from(override) if override else None
    if cents is None and product.tipo == "dima" and product.quantidade:
        # Preço já salvo pelo comando antigo /preco dima<qtd> (menu FFHub):
        # vale na loja também, sem o dono precisar refazer. Padrão antigo é
        # 0.00, então preço > 0 aqui é ajuste explícito do dono.
        legacy = await db.get_product_setting(f"dima_{int(product.quantidade)}")
        if legacy:
            cents = _cents_from(legacy.get("price"))
    if cents is None:
        cents = default_price_cents(product)
    if not cents or cents <= 0:
        return None
    return cents


def order_meta(order: dict) -> dict:
    try:
        data = json.loads(order.get("metadata") or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _brl(cents: int) -> str:
    return format_price(Decimal(int(cents)) / Decimal(100))


async def _send(bot, user_id: int, text: str, markup=None) -> None:
    try:
        await bot.send_message(int(user_id), text, reply_markup=markup)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao avisar cliente %s (produtos)", user_id)


async def _alert_owners(bot, config, text: str) -> None:
    for owner_id in getattr(config, "admin_ids", []) or []:
        try:
            await bot.send_message(int(owner_id), text)
        except Exception:  # noqa: BLE001
            logger.warning("Falha ao avisar dono %s (produtos)", owner_id)


async def refund_order_detailed(
    db: Database, order: dict, reason: str
) -> tuple[int, int, bool]:
    """Devolve só o RESTANTE ao saldo, uma vez por finalidade.

    Retorna (saldo_centavos, centavos_creditados, creditado_agora).
    Estorno parcial anterior não bloqueia o restante nem duplica."""
    remaining = await db.order_refund_remaining_cents(order)
    balance, credited = await db.credit_wallet_once(
        int(order["user_id"]),
        remaining,
        order_id=int(order["id"]),
        description=f"Estorno do pedido #{order['id']}",
        purpose="refund",
    )
    await db.update_order_status(int(order["id"]), "refunded", reason[:500])
    return int(balance), (remaining if credited else 0), credited


async def refund_order(db: Database, order: dict, reason: str) -> int:
    """Devolve o restante ao saldo UMA vez. Retorna o saldo em centavos."""
    balance, _credited_cents, _credited = await refund_order_detailed(
        db, order, reason
    )
    return balance


async def executar_compra(
    *,
    db: Database,
    api: KasaneProductsApi,
    bot,
    config,
    order: dict,
    destino: str,
    tipo_destino: str,
    max_attempts: int = 90,
    poll_delay: float = 10.0,
    sleep=asyncio.sleep,
) -> str:
    """Executa o pedido já debitado até um estado terminal local.

 Retorna: delivered | refunded | review.
 Repete a MESMA chave_idempotencia em 202/429/503 e em erro de rede.
 """
    from app.keyboards.inline import back_home

    order_id = int(order["id"])
    user_id = int(order["user_id"])
    meta = order_meta(order)
    nome = str(meta.get("nome") or "Produto")
    amount = Decimal(str(order.get("amount") or 0)).quantize(Decimal("0.01"))
    chave_idempotencia = f"bottg-{order_id}"

    async def finish_review(detail: str) -> str:
        await db.update_order_status(order_id, "review", detail[:500])
        await _send(
            bot,
            user_id,
            "<b>Pedido em análise</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Produto: <b>{html.escape(nome)}</b>\n"
            f"Pedido: <code>#{order_id}</code>\n\n"
            "A entrega ainda não foi confirmada. Nossa equipe vai verificar "
            "e retornar o mais rápido possível. Não compre de novo antes "
            "do retorno.",
            back_home(),
        )
        await _alert_owners(
            bot,
            config,
            "<b>Produto da loja em análise (incerto)</b>\n"
            f"Pedido: <code>#{order_id}</code>\n"
            f"Cliente: <code>{user_id}</code>\n"
            f"Produto: {html.escape(nome)}\n"
            f"Valor: R$ {format_price(amount)} (NÃO devolvido)\n"
            f"Detalhe: <code>{html.escape(detail)[:300]}</code>\n\n"
            f"Resolver: <code>/reembolsar {order_id}</code> ou "
            f"<code>/concluir {order_id}</code>",
        )
        return "review"

    last_detail = "sem resposta"
    for attempt in range(1, max_attempts + 1):
        try:
            http_status, payload = await api.executar(
                cliente_ref=f"tg-{user_id}",
                chave_produto=str(meta.get("chave") or ""),
                destino=destino,
                tipo_destino=tipo_destino,
                chave_idempotencia=chave_idempotencia,
                custo_esperado_centavos=int(meta.get("custo_centavos") or 0),
            )
        except KasaneNetworkError as exc:
            last_detail = f"rede: {exc}"
            if attempt < max_attempts:
                await sleep(poll_delay)
                continue
            break

        status = str(payload.get("status") or "").strip().lower()
        last_detail = f"http={http_status} status={status or '-'}"

        if http_status in RETRY_HTTP or status == "processando":
            if attempt < max_attempts:
                await sleep(poll_delay)
                continue
            break

        if status == "concluido":
            codigo = str(payload.get("codigo_entrega") or "").strip()
            destino_txt = html.escape(str(order.get("game_id") or ""))
            balance_cents = await db.get_balance_cents(user_id)
            await db.update_order_status(
                order_id,
                "delivered",
                json.dumps(
                    {
                        "kasane_pedido_id": payload.get("pedido_id"),
                        "produto_nome": payload.get("produto_nome") or nome,
                        "id": payload.get("id"),
                        "codigo_entrega": codigo or None,
                    },
                    ensure_ascii=False,
                )[:1000],
            )
            presente = str(meta.get("tipo") or "") in {"passe", "ninja", "item", "pacote"}
            if presente:
                lines = [
                    f"<b>1x {html.escape(str(payload.get('produto_nome') or nome).upper())} "
                    "entregue com sucesso!</b>",
                    "━━━━━━━━━━━━━━━━━━━━",
                ]
                if meta.get("nick"):
                    lines.append(f"Jogador: <b>{html.escape(str(meta['nick']))}</b>")
            else:
                lines = [
                    "<b>COMPRA CONCLUÍDA</b>",
                    "━━━━━━━━━━━━━━━━━━━━",
                    f"Produto: <b>{html.escape(str(payload.get('produto_nome') or nome))}</b>",
                ]
            if destino_txt:
                label = "ID" if tipo_destino == "id" else "Token"
                lines.append(f"{label}: <code>{destino_txt}</code>")
            if payload.get("id"):
                lines.append(f"Conta: <code>{html.escape(str(payload['id']))}</code>")
            if codigo:
                lines.append(f"Código de entrega: <code>{html.escape(codigo)}</code>")
            if presente and meta.get("regiao"):
                lines.append(f"Região: <b>{html.escape(str(meta['regiao']))}</b>")
            lines += [
                f"Valor: <b>R$ {format_price(amount)}</b>",
                f"Saldo atual: <b>R$ {_brl(balance_cents)}</b>",
                f"Pedido: <code>#{order_id}</code>",
                "",
                "Agora é só <b>coletar no correio</b> do jogo!"
                if presente else "Obrigado pela compra! ",
            ]
            await _send(bot, user_id, "\n".join(lines), back_home())
            try:
                from app.announcements import announce_purchase

                fresh = await db.get_order(order_id) or order
                await announce_purchase(
                    bot, db, fresh, nome, "kasane_produto", config=config
                )
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao anunciar compra %s", order_id)
            return "delivered"

        if status == "incerto":
            return await finish_review(last_detail)

        if status in REFUND_STATUSES or http_status == 409:
            balance_cents, credited_cents, _credited = (
                await refund_order_detailed(db, order, last_detail)
            )
            motivo = {
                "destino_invalido": "O destino informado não foi aceito. "
                "Confira o ID/token e tente de novo.",
                "divergencia": "O produto mudou de preço/disponibilidade "
                "durante a compra.",
                "nao_achado": "Esse produto não está mais disponível.",
                "sem_saldo": "Produto temporariamente indisponível.",
                "cancelado": "A compra foi cancelada antes da entrega.",
            }.get(status, "Não foi possível concluir a entrega agora.")
            await _send(
                bot,
                user_id,
                "<b>Compra não concluída</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Produto: <b>{html.escape(nome)}</b>\n"
                f"Pedido: <code>#{order_id}</code>\n"
                f"{motivo}\n\n"
                f"<b>R$ {_brl(credited_cents)}</b> devolvidos ao seu saldo.\n"
                f"Saldo atual: <b>R$ {_brl(balance_cents)}</b>",
                back_home(),
            )
            return "refunded"

        # Status desconhecido: não devolve no escuro.
        return await finish_review(f"status desconhecido {last_detail}")

    return await finish_review(f"polling esgotado {last_detail}")


# Pedidos que podem ficar presos em 'sending' num restart: loja
# kasane, presente/diamantes/Snickers legados, passe, 2000 legado e
# Auto Like legado (código antigo e envio único). Envio externo pode
# ter acontecido: nunca reenvia nem devolve no escuro.
SWEEP_SENDING_CODES = {
    PRODUCT_CODE,
    "likes2k",
    "passe",
    "gift",
    "snickers",
    "autolike",
    "like2_single",
}
SWEEP_SENDING_PREFIXES = ("dima_", "autolike", "like2_")


def _sweep_sending(order: dict) -> bool:
    code = str(order.get("product_code") or "")
    return code in SWEEP_SENDING_CODES or code.startswith(
        SWEEP_SENDING_PREFIXES
    )


async def sweep_interrupted_orders(db: Database, bot, config) -> int:
    """Boot: pedido em 'sending' foi interrompido por restart.

    Loja (token perdido), presente, diamantes, Snickers, passe,
    2000 e Auto Like legado: o envio externo pode ter acontecido
    antes do restart. Não dá para retomar nem devolver no escuro:
    vai para review e cliente/donos são avisados. Retorna quantos
    foram marcados.
    """
    count = 0
    for order in await db.orders_with_status("sending", limit=100):
        if not _sweep_sending(order):
            continue
        meta = order_meta(order) if order.get("product_code") == PRODUCT_CODE else {}
        # Transição atômica: se outro caminho já resolveu, não mexe.
        if not await db.transition_order_status(
            int(order["id"]), "sending", "review",
            "interrompido por restart",
        ):
            continue
        count += 1
        try:
            await bot.send_message(
                int(order["user_id"]),
                "<b>Seu pedido está em análise</b>\n\n"
                f"Pedido: <code>#{order['id']}</code>\n"
                "O envio foi interrompido por uma reinicialização e está "
                "sendo conferido manualmente. Você não será cobrado duas "
                "vezes; se nada tiver sido entregue, o valor volta pro seu "
                "saldo.",
            )
        except Exception:  # noqa: BLE001
            pass
        produto = (
            str(meta.get("nome") or "")
            or str(order.get("product_code") or "")
        )
        await _alert_owners(
            bot,
            config,
            "<b>Pedido interrompido por restart (análise)</b>\n"
            f"Pedido: <code>#{order['id']}</code>\n"
            f"Cliente: <code>{order['user_id']}</code>\n"
            f"Produto: {html.escape(produto)}\n"
            f"Valor: R$ {format_price(Decimal(str(order.get('amount') or 0)))} "
            "(NÃO devolvido)\n\n"
            f"Resolver: <code>/reembolsar {order['id']}</code> ou "
            f"<code>/concluir {order['id']}</code>",
        )
    return count
