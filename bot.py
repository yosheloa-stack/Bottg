"""Ponto de entrada do bot.

Inicializa a configuração, o banco de dados, as APIs, o gateway de
pagamento, os handlers e o servidor de webhook, e então inicia o
long polling do Telegram.
"""
from __future__ import annotations

import asyncio
import html
import inspect
import logging
import os
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from app.autolike_report import (
    announce_autolike220,
    announce_autolike_layout,
    autolike220_text,
    autolike_layout_text,
    send_fancy,
    watch_daily_report,
)
from app.backup import restore_if_needed, watch_backups
from app.config import load_config
from app.database import Database
from app.database.db import BRAZIL_TZ
from app.delivery import DeliveryService
from app.handlers import register_handlers
from app.ob56 import Ob56LikesMiddleware, likes_desligados
from app.outgoing import OutgoingTextMiddleware, UserLanguageMiddleware
from app.premium import validar_premium
from app.services.autolike import AutoLikeApi
from app.services.ffhub_shop import FFHubShopApi, parse_like_delivery
from app.services.likes import LikesApi
from app.handlers.paid_autolike import Like2kFailure, deliver_likesystem_2k
from app.services.hublike import HublikeApi
from app.services.kasane_products import KasaneProductsApi
from app.services.autolike2220 import Orquestrador2220
from app.services.autolike720 import Orquestrador720
from app.services.kasane_etapas import Kasane220Api, Kasane500Api, KasaneEtapasApi
from app.services.likesystem import LikeSystemScarpe
from app.services.scarpe720 import Scarpe720Api
from app.services.reserva_kasane import ReservaKasaneApi
from app.produtos_loja import sweep_interrupted_orders
from app.services.passe import PasseApi
from app.services.support_ai import SquareCloudAI
from app.support_agent import SupportAgent
from app.services.payments import MercadoPagoGateway, PaymentStatus
from app.webhook import PendingPaymentPoller, build_webhook_app, start_webhook_server
from app.binance_pay import watch_binance_payments

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("bottg")


def _aceita_kwarg(fn, nome: str) -> bool:
    """True se fn aceita o kwarg (decidido ANTES de chamar, via inspect).

    Fallback por ``except TypeError`` re-disparava o envio quando o
    TypeError vinha de dentro da chamada já despachada (duplicava likes).
    Assinatura ilegível (mock/builtin) assume que aceita: produção aceita.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return nome in params or any(
        p.kind == p.VAR_KEYWORD for p in params.values()
    )


# Monitor automático de PIX: o webhook é o caminho principal; o polling é só
# reserva. Pedidos novos são consultados com frequência, os antigos bem menos,
# e depois de PENDING_MAX_AGE o pedido é marcado como expirado e sai da fila.
# Um pagamento atrasado ainda é entregue pelo webhook ou pelo botão "Já paguei".
PENDING_POLL_FAST_WINDOW = 30 * 60
PENDING_POLL_FAST_INTERVAL = 20
PENDING_POLL_SLOW_INTERVAL = 5 * 60
PENDING_MAX_AGE = 24 * 60 * 60
PENDING_CALL_SPACING = 0.5


async def watch_pending_payments(
    db: Database,
    gateway: MercadoPagoGateway,
    delivery: DeliveryService,
    config=None,
) -> None:
    """Confirma PIX pendentes: rodízio sem fome, expira em 30 min + carência,
    confere valor/moeda/referência e alerta refund/chargeback."""
    poller = PendingPaymentPoller(db, gateway, delivery, config=config)
    await poller.run()


async def notify_autolike_failure(
    bot: Bot, sub: dict, *, label: str, incerto: bool = False
) -> None:
    """Falha/incerto no envio do dia: avisa o cliente, dia não descontado."""
    done = int(sub.get("sends_done") or 0)
    total = int(sub.get("days_total") or 0)
    if incerto:
        motivo = (
            "O envio de hoje ficou <b>em conferência</b>: ele pode ter sido "
            "entregue, então não repetimos no mesmo dia pra não duplicar."
        )
    else:
        motivo = "O envio de hoje <b>não foi realizado</b> por uma falha temporária."
    text = (
        f"<b>{label}: envio de hoje</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"ID: <code>{html.escape(str(sub['game_id']))}</code>\n\n"
        f"{motivo}\n\n"
        f"Este dia <b>não foi descontado</b> do seu plano "
        f"(<b>{done}/{total}</b> entregas realizadas). "
        "A próxima tentativa é automática na janela seguinte. "
        "Acompanhe em <b>Meus envios</b>."
    )
    try:
        await bot.send_message(int(sub["user_id"]), text)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao avisar falha autolike sub=%s", sub.get("id"))


async def handle_autolike_no_delivery(
    bot: Bot,
    db: Database,
    sub: dict,
    *,
    nickname: str,
    result_text: str,
    label: str,
) -> None:
    """0 likes entregues: não conta no plano e agenda nova tentativa.

 Tentativas no mesmo dia são silenciosas; o cliente só recebe o aviso
 quando a próxima tentativa fica para o dia seguinte.
 """
    sub_id = int(sub["id"])
    next_at = await db.defer_autolike_no_delivery(sub_id, result_text=result_text)
    logger.warning(
        "%s sem likes entregues | sub=%s uid=%s proxima=%s",
        label,
        sub_id,
        sub["game_id"],
        next_at,
    )
    if next_at is None:
        return
    today = datetime.now(BRAZIL_TZ).date()
    if datetime.fromtimestamp(int(next_at), BRAZIL_TZ).date() != today:
        await notify_autolike_no_delivery(
            bot, sub, nickname=nickname, next_at=next_at
        )


async def watch_ffhub_autolikes(
    bot: Bot,
    db: Database,
    ffhub_shop,
) -> None:
    """Auto Like 500 diário via kasane ffhub500 (~500-1.000 medido)."""
    while True:
        if likes_desligados():
            # Trava OB56: rodada não roda, nenhum dia é descontado.
            await asyncio.sleep(30)
            continue
        if not ffhub_shop.configured:
            await asyncio.sleep(10)
            continue

        try:
            due = await db.due_ffhub_autolikes(limit=50)
            for sub in due:
                try:
                    sub_id = int(sub["id"])
                    # O ID pode ter sido removido pelo dono enquanto o lote rodava.
                    if not await db.is_autolike_active(sub_id):
                        continue
                    # Reserva antes da chamada remota. Se o processo cair durante o envio,
                    # evita repetir imediatamente e gastar saldo duas vezes.
                    await db.reserve_ffhub_autolike_attempt(sub_id)

                    _chave500 = (
                        f"bottg500:{sub_id}:"
                        f"{datetime.now(BRAZIL_TZ).date().isoformat()}"
                    )
                    _kwargs500 = {}
                    if _aceita_kwarg(
                        ffhub_shop.send_paid_likes, "chave_idempotencia"
                    ):
                        _kwargs500["chave_idempotencia"] = _chave500
                    result = await ffhub_shop.send_paid_likes(
                        str(sub["game_id"]), **_kwargs500
                    )
                    if not result.ok:
                        logger.warning(
                            "FFHub Auto-Like falhou | sub=%s uid=%s status=%s error=%s",
                            sub_id,
                            sub["game_id"],
                            result.status,
                            result.error,
                        )
                        if result.status == 0:
                            # Timeout/erro de rede é ambíguo: a FFHub pode ter
                            # processado antes de a conexão cair. A reserva já deixou
                            # o próximo envio para o dia seguinte, então não repetimos
                            # agora e evitamos mandar 500–1000 likes duas vezes.
                            logger.warning(
                                "FFHub Auto-Like com resultado ambíguo; "
                                "não será repetido no mesmo dia | sub=%s",
                                sub_id,
                            )
                            await notify_autolike_failure(
                                bot, sub, label="Auto Like 500", incerto=True
                            )
                        else:
                            await db.retry_ffhub_autolike_later(
                                sub_id,
                                result_text=str(result.data or result.error or ""),
                                delay_seconds=900,
                            )
                            await notify_autolike_failure(
                                bot, sub, label="Auto Like 500"
                            )
                        continue

                    data = result.data if isinstance(result.data, dict) else {}
                    parsed_like = parse_like_delivery(data)

                    def _to_int(value):
                        if value is None or isinstance(value, bool):
                            return None
                        try:
                            return int(str(value).strip().replace(".", "").replace(",", ""))
                        except (TypeError, ValueError):
                            return None

                    sent = _to_int(parsed_like["sent"]) or 0
                    before = _to_int(parsed_like["before"])
                    after = _to_int(parsed_like["after"])
                    nickname = str(parsed_like["nickname"] or "Jogador")
                    safe_nickname = html.escape(nickname)

                    if sent <= 0:
                        # ID já no limite diário (ou nada entregue): não é sucesso,
                        # não conta como entrega do plano e tenta de novo depois.
                        await handle_autolike_no_delivery(
                            bot,
                            db,
                            sub,
                            nickname=nickname,
                            result_text=str(data),
                            label="Auto Like 500",
                        )
                        continue

                    updated = await db.complete_ffhub_autolike_send(
                        sub_id,
                        result_text=str(data),
                        nickname=nickname,
                        likes_before=before,
                        likes_after=after,
                        likes_sent=sent,
                    )
                    if not updated:
                        continue

                    stats = await db.get_ffhub_autolike_status(str(updated["game_id"]))
                    total_accumulated = (
                        int(stats.get("total_likes_sent") or 0) if stats else sent
                    )
                    done = int(updated["sends_done"])
                    total = int(updated["days_total"])

                    layout_fields = dict(
                        plan="500/1000+ LIKE",
                        nickname=nickname,
                        uid=str(updated["game_id"]),
                        region=str(updated.get("region") or "BR"),
                        sent=sent,
                        before=before,
                        after=after,
                        done=done,
                        total=total,
                        accumulated=total_accumulated,
                    )
                    delivery_text = autolike_layout_text(**layout_fields)

                    try:
                        await send_fancy(
                            bot,
                            db,
                            int(updated["user_id"]),
                            delivery_text,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Falha ao avisar dono/cliente do Auto Like %s", sub_id
                        )

                    notify_chat_id = updated.get("notify_chat_id")
                    notify_thread_id = updated.get("notify_thread_id")
                    if notify_chat_id is not None:
                        group_kwargs = {}
                        if notify_thread_id is not None:
                            group_kwargs["message_thread_id"] = int(notify_thread_id)
                        try:
                            await send_fancy(
                                bot,
                                db,
                                int(notify_chat_id),
                                delivery_text,
                                **group_kwargs,
                            )
                        except Exception:  # noqa: BLE001
                            logger.exception(
                                "Falha ao avisar grupo do Auto Like %s chat=%s",
                                sub_id,
                                notify_chat_id,
                            )

                    # Auto Like ativado dentro de um grupo não vai para o grupo de anúncios.
                    if notify_chat_id is None:
                        try:
                            await announce_autolike_layout(
                                bot,
                                db,
                                user_id=int(updated["user_id"]),
                                **layout_fields,
                            )
                        except Exception:  # noqa: BLE001
                            logger.exception(
                                "Falha ao anunciar envio Auto Like 500 sub=%s",
                                sub_id,
                            )

                    if updated["status"] == "completed":
                        # Assinaturas manuais do dono usam order_id negativo e não
                        # possuem pedido PIX para atualizar.
                        if int(updated["order_id"]) > 0:
                            await db.update_order_status(
                                int(updated["order_id"]), "delivered"
                            )
                        completed_text = (
                            "<b>Plano Auto-Like Premium concluído!</b>\n\n"
                            f"Nick: <b>{safe_nickname}</b>\n"
                            f"ID: <code>{updated['game_id']}</code>\n"
                            f"Total enviado: <b>+{total_accumulated}</b>\n"
                            f"Foram concluídas <b>{total} entregas diárias</b>."
                        )
                        try:
                            await bot.send_message(
                                int(updated["user_id"]),
                                completed_text,
                            )
                        except Exception:  # noqa: BLE001
                            logger.exception(
                                "Falha ao avisar conclusão FFHub da assinatura %s", sub_id
                            )

                        if notify_chat_id is not None:
                            group_kwargs = {}
                            if notify_thread_id is not None:
                                group_kwargs["message_thread_id"] = int(notify_thread_id)
                            try:
                                await bot.send_message(
                                    int(notify_chat_id),
                                    completed_text,
                                    **group_kwargs,
                                )
                            except Exception:  # noqa: BLE001
                                logger.exception(
                                    "Falha ao avisar conclusão no grupo do Auto Like %s",
                                    sub_id,
                                )
                except Exception:  # noqa: BLE001
                    logger.exception("Auto Like 500: erro na assinatura %s; lote segue", sub.get('id'))
        except Exception:  # noqa: BLE001
            logger.exception("Erro no agendador Auto-Like Premium FFHub")

        await asyncio.sleep(10)


async def watch_autosystem_autolikes(
    bot: Bot,
    db: Database,
    autosystem_likes_api,
) -> None:
    """Auto Like 220 diário (04:00) via kasane freefirelikes220."""
    while True:
        if likes_desligados():
            # Trava OB56: rodada não roda, nenhum dia é descontado.
            await asyncio.sleep(30)
            continue
        if not autosystem_likes_api.enabled:
            await asyncio.sleep(10)
            continue

        try:
            due = await db.due_autosystem_autolikes(limit=50)
            for sub in due:
                try:
                    sub_id = int(sub["id"])
                    # O ID pode ter sido removido pelo dono enquanto o lote rodava.
                    if not await db.is_autolike_active(sub_id):
                        continue
                    await db.reserve_ffhub_autolike_attempt(sub_id)

                    _chave220 = (
                        f"bottg220:{sub_id}:"
                        f"{datetime.now(BRAZIL_TZ).date().isoformat()}"
                    )
                    _kwargs220 = {
                        "quantity": 220,
                        "region": str(sub.get("region") or "BR"),
                    }
                    if _aceita_kwarg(
                        autosystem_likes_api.send_like, "chave_idempotencia"
                    ):
                        _kwargs220["chave_idempotencia"] = _chave220
                    result = await autosystem_likes_api.send_like(
                        str(sub["game_id"]), **_kwargs220
                    )
                    if not result.ok:
                        logger.warning(
                            "AutoSystem Auto Like 220 falhou | sub=%s uid=%s status=%s error=%s",
                            sub_id,
                            sub["game_id"],
                            result.status,
                            result.error,
                        )
                        if result.status != 0:
                            await db.retry_ffhub_autolike_later(
                                sub_id,
                                result_text=str(result.data or result.error or ""),
                                delay_seconds=900,
                            )
                        await notify_autolike_failure(
                            bot, sub, label="Auto Like 220",
                            incerto=result.status == 0,
                        )
                        continue

                    data = result.data if isinstance(result.data, dict) else {}

                    def _to_int(value):
                        if value is None or isinstance(value, bool):
                            return None
                        try:
                            return int(str(value).strip().replace(".", "").replace(",", ""))
                        except (TypeError, ValueError):
                            return None

                    before = _to_int(data.get("likes_before"))
                    after = _to_int(data.get("likes_after"))
                    reported = _to_int(data.get("likes_sent"))
                    confirmed = _to_int(data.get("likes_confirmed"))
                    # Recibo e contagem do dia: SÓ o delta medido antes/depois.
                    # Sem contador, usa o menor entre reportado e confirmado;
                    # nunca o maior (dizia +220 com antes/depois mostrando menos).
                    if before is not None and after is not None:
                        sent = max(0, after - before)
                    elif reported is not None and confirmed is not None:
                        sent = max(0, min(reported, confirmed))
                    elif confirmed is not None:
                        sent = max(0, confirmed)
                    elif reported is not None:
                        sent = max(0, reported)
                    else:
                        sent = 0

                    nickname = str(data.get("nickname") or "Jogador")
                    if sent <= 0:
                        await handle_autolike_no_delivery(
                            bot,
                            db,
                            sub,
                            nickname=nickname,
                            result_text=str(data),
                            label="Auto Like 220",
                        )
                        continue

                    updated = await db.complete_ffhub_autolike_send(
                        sub_id,
                        result_text=str(data),
                        nickname=nickname,
                        likes_before=before,
                        likes_after=after,
                        likes_sent=sent,
                    )
                    if not updated:
                        continue

                    done = int(updated["sends_done"])
                    total = int(updated["days_total"])
                    layout_fields = dict(
                        nickname=nickname,
                        uid=str(updated["game_id"]),
                        region=str(updated.get("region") or "BR"),
                        sent=sent,
                        before=before,
                        after=after,
                        done=done,
                        total=total,
                    )

                    try:
                        await send_fancy(
                            bot,
                            db,
                            int(updated["user_id"]),
                            autolike220_text(**layout_fields),
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Falha ao avisar cliente do Auto Like 220 sub=%s",
                            sub_id,
                        )

                    try:
                        await announce_autolike220(
                            bot,
                            db,
                            user_id=int(updated["user_id"]),
                            **layout_fields,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Falha ao anunciar envio Auto Like 220 sub=%s",
                            sub_id,
                        )

                    if updated["status"] == "completed":
                        if int(updated["order_id"]) > 0:
                            await db.update_order_status(
                                int(updated["order_id"]),
                                "delivered",
                            )
                        try:
                            await bot.send_message(
                                int(updated["user_id"]),
                                "<b>Auto Like 220 concluído!</b>\n\n"
                                f"ID: <code>{updated['game_id']}</code>\n"
                                f"Foram concluídas <b>{total} entregas</b>.",
                            )
                        except Exception:  # noqa: BLE001
                            logger.exception(
                                "Falha ao avisar conclusão Auto Like 220 sub=%s",
                                sub_id,
                            )
                except Exception:  # noqa: BLE001
                    logger.exception("Auto Like 220: erro na assinatura %s; lote segue", sub.get('id'))
        except Exception:  # noqa: BLE001
            logger.exception("Erro no agendador Auto Like 220")

        await asyncio.sleep(10)


async def watch_legado_2000_reserved(
    bot: Bot,
    db: Database,
    kasane_etapas: KasaneEtapasApi,
    config=None,
) -> None:
    """Envia pedidos ANTIGOS reservados de 2000 likes a partir das 04:10 BRT.

    O produto avulso foi removido da venda; isto só entrega pedido já
    pago reservado, via kasane userbot2000.

    Catch-up: se o bot estava fora ou o lote estourou a janela, o restante
    sai na sequência (serial), nunca espera o dia seguinte em silêncio.
    Um pedido reservado depois das 04:10 só vence nas 04:10 do dia seguinte.
    """
    from app.database.db import next_autolike_send_epoch

    while True:
        if likes_desligados():
            # Trava OB56: 2K reservado fica guardado, sem enviar,
            # sem devolver e sem avisar em loop.
            await asyncio.sleep(30)
            continue
        try:
            orders = await db.reserved_likesystem_orders(limit=50)
            now_ts = int(time.time())
            for order in orders:
                reserved_at = int(order.get("updated_at") or order.get("created_at") or 0)
                # Vence na primeira 04:10 depois da reserva. Reserva feita
                # antes das 04:10 de hoje vence hoje; depois, amanhã.
                due = next_autolike_send_epoch(reserved_at - 1) if reserved_at else 0
                if now_ts < due:
                    continue
                try:
                    receipt = await deliver_likesystem_2k(
                        bot, db, kasane_etapas, order, config,
                    )
                    await bot.send_message(int(order["user_id"]), receipt)
                except Like2kFailure as exc:
                    # Devolução ou análise: cliente é avisado na hora.
                    try:
                        await bot.send_message(
                            int(order["user_id"]), exc.client_text
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Falha ao avisar cliente do 2K reservado %s",
                            order["id"],
                        )
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "Falha ao enviar 2K reservado | order=%s uid=%s",
                        order["id"],
                        order.get("game_id"),
                    )
        except Exception:  # noqa: BLE001
            logger.exception("Erro no agendador de 2K reservados")

        await asyncio.sleep(30)


# Nome histórico do watcher do 2K reservado.
watch_likesystem_reserved = watch_legado_2000_reserved


async def watch_autolike1301(bot: Bot, db: Database, orquestrador2220, orquestrador720=None) -> None:
    """Rodada Auto Like 720 (06:10) e 2220 (04:10) BRT, serial, um ID por vez.

    Janela fixa SEM catch-up: cada plano roda só quando next_send_at vence
    (due_*). A tabela de tentativas UNIQUE(assinatura, data) garante que o
    mesmo dia nunca envia duas vezes. Depois da rodada, next_send_at avança
    pra próxima janela do plano (720 06:10 / 2220 04:10), sem desconto. Se a
    janela de hoje passou com o bot fora, o boot remarca pro dia seguinte —
    não dispara atrasado no mesmo dia. Os dois planos dividem a mesma fila
    serial (nunca dois envios ao mesmo tempo).

    Cooldown desativado: janela fixa única por dia, sem gate de 24h. Se
    a assinatura some/é cancelada na hora de disparar, o orquestrador
    devolve status inativa e o dia NÃO é fechado nem descontado; fora
    isso cada ID dispara só na sua janela fixa.
    """
    while True:
        if likes_desligados():
            # Trava OB56: rodada 720/2220 não roda, nenhum dia é
            # descontado e next_send_at não avança.
            await asyncio.sleep(30)
            continue
        try:
            fila = []
            for sub in await db.due_autolike2220(limit=50):
                fila.append((int(sub.get("next_send_at") or 0), int(sub["id"]), "2220", sub))
            if orquestrador720 is not None:
                for sub in await db.due_autolike720(limit=50):
                    fila.append((int(sub.get("next_send_at") or 0), int(sub["id"]), "720", sub))
            fila.sort(key=lambda item: (item[0], item[1]))
            for _due, _sub_id, plano, sub in fila:
                try:
                    if not await db.is_autolike_active(int(sub["id"])):
                        continue
                    orquestrador = (
                        orquestrador720 if plano == "720" else orquestrador2220
                    )
                    finish = (
                        db.finish_autolike720_day if plano == "720"
                        else db.finish_autolike2220_day
                    )
                    resultados = await orquestrador.executar_rodada([sub])
                    resultado = resultados[0] if resultados else None
                    if resultado is None:
                        continue
                    if getattr(resultado, "status", "") == "inativa":
                        # Assinatura removida/cancelada na hora de
                        # disparar: não fecha o dia, não desconta, não
                        # avança next_send_at; próximo poll (30s) confere.
                        continue
                    if not resultado.dia_descontado:
                        # Gate/falha/análise: dia não descontado, próxima
                        # tentativa na janela do plano no dia seguinte
                        # (720 06:10 / 2220 04:10, não repica o dia todo).
                        await finish(
                            int(sub["id"]),
                            dia_descontado=False,
                            result_text=str(resultado.to_dict()),
                        )
                        continue
                    # Dia descontado no razão da tentativa. Normalmente o
                    # aplicar_dia do orquestrador já avançou next_send_at;
                    # se a assinatura continua devida (ja_existia de um
                    # aplicar_dia que falhou/caiu), reconcilia UMA vez —
                    # sem isso o watcher repicava a cada 30s pra sempre.
                    updated = await db.get_autolike_subscription(int(sub["id"]))
                    if updated and int(updated.get("next_send_at") or 0) <= int(
                        time.time()
                    ):
                        last_sent = int(updated.get("last_sent_at") or 0)
                        ja_aplicado = bool(last_sent) and (
                            datetime.fromtimestamp(
                                last_sent, BRAZIL_TZ
                            ).date().isoformat()
                            == str(resultado.data_brt)
                        )
                        # ja_aplicado: só avança a janela (finish sem
                        # desconto não soma dia). Senão aplica o dia
                        # que faltou, com os números medidos gravados.
                        updated = await finish(
                            int(sub["id"]),
                            dia_descontado=not ja_aplicado,
                            result_text=str(resultado.to_dict()),
                            nickname=resultado.nick,
                            likes_before=resultado.antes,
                            likes_after=resultado.depois,
                            likes_sent=int(resultado.total or 0),
                        ) or updated
                    if (
                        updated
                        and updated["status"] == "completed"
                        and int(updated["order_id"]) > 0
                    ):
                        await db.update_order_status(
                            int(updated["order_id"]), "delivered"
                        )
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "Auto Like 720/2220: erro na assinatura %s; lote segue",
                        sub.get("id"),
                    )
        except Exception:  # noqa: BLE001
            logger.exception("Erro no agendador Auto Like 720/2220")
        await asyncio.sleep(30)


async def watch_autolike2220(bot: Bot, db: Database, orquestrador) -> None:
    """Compat: rodada só do 2220 (produção usa watch_autolike1301)."""
    await watch_autolike1301(bot, db, orquestrador, None)


# Reenvio one-off autorizado pelo Yosh em 2026-12-20 13:33-13:34 BRT:
# completar SÓ a etapa 2.000 dos 14 do Bottg barrados hoje pelo gate
# antigo (Reserva 205-215 já entregue, dia não descontado), cobrando
# 1 dia de cada um com entrega medida e mandando o comprovante de
# reenviado. Lista fechada nesta ordem; ID 196753156 fora (Reserva 220,
# etapa grande falhou — não é deste reenvio). Só roda em 2026-12-20 e o
# claim no banco (gate_falhou->processando) impede duplicar em restart.
REENVIO_GATE200_DATA = "2026-12-20"
REENVIO_GATE200_20261220 = [
    # (assinatura, game_id, reserva_entrou_esperada)
    (115, "181968177", 215),
    (119, "639569352", 210),
    (120, "250764137", 210),
    (122, "522534355", 215),
    (124, "431975982", 210),
    (125, "2126099982", 215),
    (127, "317831392", 210),
    (129, "2109349736", 215),
    (131, "64481198", 210),
    (132, "9978733748", 210),
    (133, "1910575312", 210),
    (134, "18719979", 205),
    (135, "207546813", 215),
    (136, "2202177540", 210),
]


async def completar_reenvio_gate200_20261220(db: Database, orquestrador) -> None:
    """Um por vez, sequencial; para se o userbot travar/sem saldo."""
    import json as _json

    hoje = datetime.now(BRAZIL_TZ).date().isoformat()
    if hoje != REENVIO_GATE200_DATA:
        return
    if likes_desligados():
        logger.warning("REENVIO_GATE200 travado pela trava OB56; nada enviado.")
        return
    await asyncio.sleep(5)
    entregues = 0
    processados = 0
    zeros_seguidos = 0
    for sub_id, game_id, reserva_esperada in REENVIO_GATE200_20261220:
        try:
            sub = await db.get_autolike_subscription(sub_id)
            if not sub or str(sub.get("game_id")) != game_id:
                logger.warning(
                    "REENVIO_GATE200 sub=%s game=%s pulado: assinatura "
                    "ausente ou game_id diverge (%s)",
                    sub_id, game_id, (sub or {}).get("game_id"),
                )
                continue
            resultado = await orquestrador.completar_gate_falhou(
                sub, REENVIO_GATE200_DATA,
                reserva_esperada=reserva_esperada,
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "REENVIO_GATE200 erro inesperado sub=%s game=%s; parando",
                sub_id, game_id,
            )
            break
        processados += 1
        logger.info(
            "REENVIO_GATE200 %s",
            _json.dumps(
                {
                    "sub": sub_id, "game_id": game_id,
                    "nick": resultado.nick, "status": resultado.status,
                    "reserva": resultado.reserva_entrou,
                    "etapa2000": resultado.scarpe_entrou,
                    "total_hoje": resultado.total,
                    "antes": resultado.antes, "depois": resultado.depois,
                    "dia_descontado": resultado.dia_descontado,
                    "dias_restantes": resultado.dias_restantes,
                    "comprovante_enviado": resultado.comprovante_enviado,
                    "ja_existia": resultado.ja_existia,
                    "motivo": resultado.motivo,
                },
                ensure_ascii=False,
            ),
        )
        if resultado.ja_existia:
            # Já completado/pulado antes (restart): não conta de novo,
            # não recobra, não reenvia comprovante.
            continue
        if resultado.dia_descontado:
            entregues += 1
            zeros_seguidos = 0
            updated = await db.get_autolike_subscription(sub_id)
            if (
                updated and updated["status"] == "completed"
                and int(updated["order_id"]) > 0
            ):
                await db.update_order_status(
                    int(updated["order_id"]), "delivered"
                )
            continue
        motivo = str(resultado.motivo or "").lower()
        if resultado.status in ("analise", "nao_configurado") or any(
            termo in motivo
            for termo in ("saldo", "insuficiente", "sem saldo")
        ):
            logger.warning(
                "REENVIO_GATE200 parando em sub=%s status=%s motivo=%s "
                "(restantes ficam sem desconto)",
                sub_id, resultado.status, resultado.motivo,
            )
            break
        # Falha provada/zero num ID: não insiste nele; dois zeros
        # seguidos = userbot/saldo travado, para o lote.
        zeros_seguidos += 1
        if zeros_seguidos >= 2:
            logger.warning(
                "REENVIO_GATE200 parando: 2 falhas seguidas sem entrega "
                "(última sub=%s motivo=%s); restantes sem desconto",
                sub_id, resultado.motivo,
            )
            break
    logger.info(
        "REENVIO_GATE200_FIM processados=%s entregues_cobrados=%s de %s",
        processados, entregues, len(REENVIO_GATE200_20261220),
    )


async def main() -> None:
    config = load_config()
    logger.info("AURORA_BUILD=BOTTG_OB56_LIKES_OFF_2026_12_16")
    logger.info("BOTTG_PRODUTOS=kasane-loja-v1")
    if likes_desligados():
        logger.warning(
            "TRAVA OB56 ATIVA: likes pausados desde 2026-12-16 00:00 BRT "
            "(comando/botão de like responde aviso, sem débito; rodada "
            "diária parada). Religar: API_RELIGADA=1 + restart."
        )
    else:
        logger.info(
            "Likes ligados (trava OB56 inativa%s).",
            "; API_RELIGADA=1" if os.getenv("API_RELIGADA") == "1" else "",
        )

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            # Responde mesmo se o comando original já tiver sido apagado.
            allow_sending_without_reply=True,
        ),
    )

    # O deploy da Square Cloud apaga o data/bot.db; recupera o último backup
    # fixado no privado do dono antes de abrir o banco.
    try:
        await restore_if_needed(bot, config.db_path, config.admin_ids)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao verificar/restaurar backup do banco")

    # Infraestrutura
    db = Database(config.db_path)
    await db.connect()
    logger.info(
        "Auto Like: %s assinatura(s) vencida(s) encerrada(s) no boot "
        "(dias acabados nao enviam mais).",
        getattr(db, "expired_swept", 0),
    )
    await db.init_product_settings(config.products)

    # Migração suave: se o novo Auto Like 500 ainda não tiver preço/dia,
    # aproveita o valor do antigo plano de 7 dias dividido por 7.
    try:
        new_500 = await db.get_product_setting("autolike500")
        old_7d = await db.get_product_setting("like2_7d")
        new_price = Decimal(str((new_500 or {}).get("price") or "0"))
        old_price = Decimal(str((old_7d or {}).get("price") or "0"))
        if new_price <= 0 and old_price > 0:
            daily = (old_price / Decimal("7")).quantize(Decimal("0.01"))
            if daily > 0:
                await db.set_price("autolike500", str(daily))
                logger.info(
                    "Preço/dia Auto Like 500 migrado do plano antigo: R$ %s",
                    daily,
                )
    except (InvalidOperation, ValueError):
        logger.warning("Não foi possível migrar preço antigo do Auto Like 500.")

    owner_settings = await db.all_owner_settings()

    def private_setting(key: str, fallback: str = "") -> str:
        return (owner_settings.get(key) or fallback or "").strip()

    # Migração do preço antigo do Passe Booyah.
    # Só troca o valor legado de 19.90; preços personalizados pelo admin são preservados.
    passe_setting = await db.get_product_setting("passe")
    if passe_setting and str(passe_setting.get("price")) == "19.90":
        await db.set_price("passe", "4.00")
        logger.info("Preço do Passe Booyah migrado de R$ 19,90 para R$ 4,00.")

    autolike = AutoLikeApi(
        config.api_base_url,
        config.autolike_api_key,
        config.default_region,
    )
    likes_api = LikesApi(
        config.likes_api_base_url,
        private_setting("LIKES_API_KEY", config.likes_api_key),
        config.likes_quantity,
    )
    # Auto Like 220 + /like 220 e Auto Like 500 saem pela kasane
    # (freefirelikes220 / ffhub500, chaves lá). Nenhuma chave local de
    # provedor (AUTOSYSTEM_API_KEY/FFHUB_API_KEY) é exigida pra vender
    # ou entregar; ffhub_shop local fica só pra diagnóstico legado.
    autosystem_likes_api = None  # substituído abaixo por Kasane220Api
    kasane500_api = None  # substituído abaixo por Kasane500Api
    ffhub_shop = FFHubShopApi(
        config.ffhub_base_url,
        private_setting("FFHUB_API_KEY", config.ffhub_api_key),
    )
    kasane_produtos = KasaneProductsApi(
        private_setting("KASANE_URL", config.kasane_url),
        private_setting("BOTTG_SERVICE_KEY", config.bottg_service_key),
    )
    if kasane_produtos.configured:
        logger.info("Loja de produtos kasane configurada (%s).", kasane_produtos.base_url)
    else:
        logger.warning("Loja de produtos kasane sem BOTTG_SERVICE_KEY: Produtos indisponível.")

    # Auto Like 720/2220 via kasane (2220: Reserva 220 gate ->
    # userbot2000/FFD VIP; 720: Scarpe 500 -> FreeFireLikes 220).
    # Scarpe: usuário/senha do Like System preenchidos no Painel do
    # dono > Chaves e URLs mandam (etapa roda direto na conta do
    # dono); campos vazios = zero-config pela kasane.
    reserva_kasane = ReservaKasaneApi(
        private_setting("KASANE_URL", config.kasane_url),
        private_setting("BOTTG_SERVICE_KEY", config.bottg_service_key),
    )
    kasane_etapas = KasaneEtapasApi(
        private_setting("KASANE_URL", config.kasane_url),
        private_setting("BOTTG_SERVICE_KEY", config.bottg_service_key),
    )
    autosystem_likes_api = Kasane220Api(kasane_etapas)
    kasane500_api = Kasane500Api(kasane_etapas)

    def ls_setting(key: str, fallback: str) -> str:
        # Painel manda, inclusive vazio (dono limpou = volta pra
        # kasane); env só vale se o painel nunca foi tocado.
        if key in owner_settings:
            return (owner_settings.get(key) or "").strip()
        return (fallback or "").strip()

    scarpe720 = Scarpe720Api(
        LikeSystemScarpe(
            config.ls_base_url,
            ls_setting("LS_USUARIO", config.ls_usuario),
            ls_setting("LS_SENHA", config.ls_senha),
        ),
        kasane_etapas,
    )
    logger.info(
        "Scarpe 720: %s.",
        "usuário/senha do Like System do painel"
        if scarpe720.local_configurado
        else "zero-config via kasane (campos do painel vazios)",
    )

    async def _notify_1301_client(assinatura, texto, resultado) -> None:
        chat_id = assinatura.get("notify_chat_id") or assinatura.get("user_id")
        kwargs = {}
        if assinatura.get("notify_thread_id") is not None:
            kwargs["message_thread_id"] = int(assinatura["notify_thread_id"])
        # Sem engolir exceção: o orquestrador registra se o comprovante
        # saiu (comprovante_enviado) e loga a falha.
        await bot.send_message(int(chat_id), texto, **kwargs)
        # Anúncio da entrega 720/2.220 no grupo de anúncios, igual ao
        # 500 (Yosh 20/12): só entrega confirmada com dia descontado,
        # só total medido (sem etapa, sem fornecedor). Assinatura
        # vinculada a um grupo já recebeu o comprovante lá e não vai
        # pro grupo de anúncios, igual ao 500.
        if (
            resultado is not None
            and assinatura.get("notify_chat_id") is None
            and getattr(resultado, "dia_descontado", False)
            and getattr(resultado, "status", "") in ("entregue", "parcial")
            and int(getattr(resultado, "total", 0) or 0) > 0
            and not getattr(resultado, "ja_existia", False)
        ):
            provider = str(assinatura.get("provider") or "")
            plano = "720 LIKE" if provider == "kasane720" else "2.220 LIKE"
            total_dias = int(assinatura.get("days_total") or 0)
            restantes = getattr(resultado, "dias_restantes", None)
            done = (
                max(0, total_dias - int(restantes))
                if restantes is not None and total_dias
                else int(assinatura.get("sends_done") or 0) + 1
            )
            try:
                await announce_autolike_layout(
                    bot,
                    db,
                    user_id=int(assinatura["user_id"]),
                    plan=plano,
                    nickname=str(getattr(resultado, "nick", "") or "Jogador"),
                    uid=str(getattr(resultado, "game_id", "") or assinatura.get("game_id") or ""),
                    region=str(assinatura.get("region") or "BR"),
                    sent=int(resultado.total or 0),
                    before=getattr(resultado, "antes", None),
                    after=getattr(resultado, "depois", None),
                    done=done,
                    total=total_dias,
                )
                logger.info(
                    "Anúncio entrega %s no grupo | sub=%s total=+%s",
                    plano, assinatura.get("id"), resultado.total,
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Falha ao anunciar entrega %s sub=%s",
                    plano, assinatura.get("id"),
                )

    async def _notify_1301_owner(texto, resultado) -> None:
        for admin_id in config.admin_ids:
            try:
                await bot.send_message(int(admin_id), texto)
            except Exception:  # noqa: BLE001
                pass

    def _aplicar_dia_1301(finish):
        async def _aplicar(assinatura, resultado) -> int:
            updated = await finish(
                int(assinatura["id"]),
                dia_descontado=True,
                result_text=str(resultado.to_dict()),
                nickname=resultado.nick,
                likes_before=resultado.antes,
                likes_after=resultado.depois,
                likes_sent=int(resultado.total or 0),
            )
            if not updated:
                return 0
            return max(0, int(updated["days_total"]) - int(updated["sends_done"]))

        return _aplicar

    autolike2220 = Orquestrador2220(
        db.db,
        # FF Hub (ffhub500) é a 1a etapa, best-effort e sem gate; depois
        # reserva220 (não enviar220) e userbot2000. Todas aceitam region=.
        ffhub_fn=kasane_etapas.ffhub500,
        reserva_fn=reserva_kasane.reserva220,
        userbot_fn=kasane_etapas.userbot2000,
        notify_client=_notify_1301_client,
        notify_owner=_notify_1301_owner,
        aplicar_dia=_aplicar_dia_1301(db.finish_autolike2220_day),
    )
    autolike720 = Orquestrador720(
        db.db,
        scarpe_fn=scarpe720.scarpe,
        ffl_fn=kasane_etapas.freefirelikes220,
        notify_client=_notify_1301_client,
        notify_owner=_notify_1301_owner,
        aplicar_dia=_aplicar_dia_1301(db.finish_autolike720_day),
    )
    if kasane_etapas.configured:
        logger.info("Auto Like 720/2220 configurados via kasane (720 06:10 / 2220 04:10 BRT).")
    else:
        logger.warning(
            "Auto Like 720/2220 indisponíveis: falta a chave de serviço "
            "da kasane (BOTTG_SERVICE_KEY)."
        )
    for plano, tentativas in (
        ("2220", getattr(db, "tentativas_2220_analise", [])),
        ("720", getattr(db, "tentativas_720_analise", [])),
    ):
        for tentativa in tentativas:
            await _notify_1301_owner(
                f"<b>Auto Like {plano} em análise</b>\n\n"
                f"Assinatura: <code>{tentativa.get('subscription_id')}</code>\n"
                f"ID: <code>{tentativa.get('game_id')}</code>\n"
                f"Data: {tentativa.get('data_brt')}\n"
                "Envio interrompido por restart: conferir o perfil antes de "
                "qualquer nova tentativa. O dia não foi descontado.",
                None,
            )

    hublike_api = HublikeApi(
        private_setting("HUBLIKE_URL", os.getenv("HUBLIKE_URL", "")),
        enabled=private_setting("HUBLIKE_ENABLED") == "1",
        api_key=private_setting("HUBLIKE_KEY", os.getenv("HUBLIKE_KEY", "")),
    )

    # Likes Painel fica sem chamadas automáticas; /like usa apenas Auto System.
    passe = PasseApi(
        config.api_base_url,
        private_setting("PASSE_API_KEY", config.passe_api_key),
    )
    if owner_settings.get("MERCADOPAGO_ACCESS_TOKEN") and not config.mp_access_token:
        logger.warning(
            "Token Mercado Pago só existe no painel/banco: mover pra env "
            "MERCADOPAGO_ACCESS_TOKEN na Square e apagar do painel depois. "
            "Por enquanto ele continua valendo pra não quebrar o Pix."
        )
    gateway = MercadoPagoGateway(
        private_setting("MERCADOPAGO_ACCESS_TOKEN", config.mp_access_token),
        notification_url=(
            config.payment_notification_url if config.webhook_public_url else ""
        ),
        webhook_secret=config.mp_webhook_secret,
        # URL não-vazia agora é sempre explícita (default removido do config)
        notification_url_trusted=bool(config.webhook_public_url),
        token_source=(
            "database"
            if owner_settings.get("MERCADOPAGO_ACCESS_TOKEN")
            and not config.mp_access_token
            else "config"
        ),
    )

    delivery = DeliveryService(bot, db, config, autolike, passe, ffhub_shop)
    support_ai = SquareCloudAI(
        private_setting(
            "SQUARECLOUD_AI_KEY",
            os.getenv("SQUARECLOUD_AI_KEY") or os.getenv("SQUARECLOUD_API_KEY", ""),
        )
    )
    support_agent = SupportAgent(support_ai, bot, db, config, gateway, delivery)

    # Saída: idioma do usuário + visual Premium (emoji animado = função).
    bot.session.middleware(OutgoingTextMiddleware(db, config.admin_ids))
    asyncio.create_task(validar_premium(bot, config.admin_ids))

    dp = Dispatcher()
    dp.update.outer_middleware(UserLanguageMiddleware(db))
    # Trava OB56 antes de qualquer handler: comando/botão de like
    # responde o aviso e não debita saldo/dia/cota nem cria pedido.
    _ob56_middleware = Ob56LikesMiddleware(db, config)
    dp.message.outer_middleware(_ob56_middleware)
    dp.callback_query.outer_middleware(_ob56_middleware)
    # Injeção de dependências nos handlers
    dp["config"] = config
    dp["db"] = db
    dp["autolike"] = autolike
    dp["likes_api"] = likes_api
    dp["autosystem_likes_api"] = autosystem_likes_api
    dp["kasane220_api"] = autosystem_likes_api
    dp["kasane500_api"] = kasane500_api
    dp["ffhub_shop"] = ffhub_shop
    dp["kasane_etapas"] = kasane_etapas
    dp["scarpe720"] = scarpe720
    dp["passe"] = passe
    dp["gateway"] = gateway
    dp["delivery"] = delivery
    dp["api_orders"] = delivery.api_orders
    dp["hublike_api"] = hublike_api
    dp["kasane_produtos"] = kasane_produtos
    dp["reserva_kasane"] = reserva_kasane
    dp["autolike2220"] = autolike2220
    dp["autolike720"] = autolike720
    dp["support_ai"] = support_ai
    dp["support_agent"] = support_agent

    register_handlers(dp)

    # Zero-configuração: tabela resumida no boot, produto -> disponível
    # ou motivo exato (sem segredo). O dono vê o mesmo no diagnóstico.
    try:
        from app.catalog import resolve_products as _resolve_boot

        for _code, _rp in (await _resolve_boot(config, db)).items():
            if _rp.available:
                logger.info(
                    "Produto %s: DISPONÍVEL (R$ %s, estoque %s)",
                    _code, _rp.price, _rp.stock_label,
                )
            else:
                logger.warning(
                    "Produto %s: indisponível — %s",
                    _code, _rp.motivo_indisponivel,
                )
    except Exception:  # noqa: BLE001 - tabela é diagnóstico, não derruba boot
        logger.exception("Falha ao montar tabela de produtos no boot")

    # Pedidos da loja interrompidos por restart vão para análise do dono
    # (o token não é guardado, então não dá para retomar sozinho).
    try:
        swept = await sweep_interrupted_orders(db, bot, config)
        if swept:
            logger.warning("Pedidos da loja em análise após restart: %s", swept)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao varrer pedidos da loja interrompidos")

    # Agendador do Auto Like 500 fica ativo mesmo antes da chave
    # ser configurada, para aceitar /setkey ffhub sem precisar reiniciar.
    autolike_task = asyncio.create_task(
        watch_ffhub_autolikes(bot, db, kasane500_api),
        name="ffhub-autolike-watcher",
    )
    if kasane500_api.configured:
        logger.info("Agendador Auto Like 500 via kasane iniciado.")
    else:
        logger.warning(
            "Auto Like 500 indisponível: falta BOTTG_SERVICE_KEY (kasane)."
        )

    # Acompanha pedidos de diamantes até a entrega/estorno.
    diamonds_task = asyncio.create_task(
        delivery.api_orders.watch_diamonds(),
        name="api-diamonds-watcher",
    )

    autosystem_task = asyncio.create_task(
        watch_autosystem_autolikes(bot, db, autosystem_likes_api),
        name="autosystem-autolike-220-watcher",
    )
    if autosystem_likes_api.enabled:
        logger.info("Agendador Auto Like 220 via kasane iniciado para 04:00.")
    else:
        logger.warning(
            "Auto Like 220 indisponível: falta BOTTG_SERVICE_KEY (kasane)."
        )

    likesystem_task = asyncio.create_task(
        watch_legado_2000_reserved(bot, db, kasane_etapas, config),
        name="legado-2000-reserved-watcher",
    )
    logger.info("Agendador de pedidos antigos 2000 reservados iniciado (04:10 BRT).")

    # Yosh 02/01: entrega medida em qualquer etapa desconta o dia.
    # Reconcilia tentativas de 02/01+ entregues sem desconto (1x,
    # claim no razão) antes da rodada.
    try:
        _reconciliadas = (
            await autolike2220.reconciliar_entregas_sem_desconto()
        )
        if _reconciliadas:
            logger.info(
                "Auto Like 2220: %s entrega(s) reconciliada(s) "
                "com desconto do dia", _reconciliadas,
            )
    except Exception:  # noqa: BLE001 - não derruba o boot
        logger.exception("Falha ao reconciliar Auto Like 2220 no boot")

    autolike2220_task = asyncio.create_task(
        watch_autolike1301(bot, db, autolike2220, autolike720),
        name="autolike720-2220-watcher",
    )
    logger.info("Agendador Auto Like 720/2220 iniciado (720 06:10 / 2220 04:10 BRT).")

    # One-off 20/12: completa a etapa 2.000 dos 14 barrados no gate
    # antigo (só roda na data, lista fechada, claim no banco).
    asyncio.create_task(
        completar_reenvio_gate200_20261220(db, autolike2220),
        name="reenvio-gate200-20261220",
    )

    # Confirmação automática: o watcher fica ativo mesmo antes do token
    # ser cadastrado no painel; assim a configuração passa a valer imediatamente.
    backup_task = asyncio.create_task(
        watch_backups(bot, db, config),
        name="db-backup-watcher",
    )

    payment_task = asyncio.create_task(
        watch_pending_payments(db, gateway, delivery, config),
        name="mercadopago-payment-watcher",
    )

    binance_task = asyncio.create_task(
        watch_binance_payments(bot, db, config, delivery),
        name="binance-email-payment-watcher",
    )
    report_task = asyncio.create_task(
        watch_daily_report(bot, db, config),
        name="autolike-daily-report",
    )
    if gateway.configured:
        logger.info("Monitor automático de pagamentos Mercado Pago iniciado.")
    else:
        logger.warning(
            "Mercado Pago ainda não configurado — informe o Access Token "
            "no painel do dono. O monitor já está aguardando a configuração."
        )

    # HTTP fica somente para health check e Mercado Pago.
    # Telegram usa polling. Antes de iniciar, removemos e confirmamos a remoção
    # de qualquer webhook antigo para evitar TelegramConflictError.
    runner = None
    web_app = build_webhook_app(config, db, gateway, delivery)
    runner = await start_webhook_server(web_app, config)
    if config.webhook_public_url:
        logger.info(
            "Webhook Mercado Pago disponível em %s",
            config.payment_notification_url,
        )
    else:
        logger.warning(
            "WEBHOOK_PUBLIC_URL não definida: notification_url não será "
            "anunciada ao Mercado Pago (Pix segue por polling/Já paguei). "
            "Defina a env com o domínio público do app pra ligar o webhook."
        )
    if not config.mp_webhook_secret:
        logger.warning(
            "MERCADOPAGO_WEBHOOK_SECRET não definida: webhook aceito sem "
            "assinatura (status é reconsultado no MP antes de entregar). "
            "Defina o segredo no painel do Mercado Pago + env pra validar."
        )

    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Abrir menu principal"),
                BotCommand(command="menu", description="Abrir menu principal"),
                BotCommand(command="like", description="Enviar likes pelo grupo"),
                BotCommand(command="presentes", description="Enviar presentes Free Fire"),
                BotCommand(command="diamantes", description="Comprar diamantes"),
                BotCommand(command="loja", description="Loja de produtos"),
                BotCommand(command="snickers", description="Comprar código Snickers"),
                BotCommand(command="id", description="Mostrar meu ID do Telegram"),
                BotCommand(command="suporte", description="Falar com o suporte"),
                BotCommand(command="idioma", description="Mudar idioma do menu"),
            ]
        )
        # Descrições dos comandos para quem usa o Telegram em espanhol/inglês.
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Abrir menú principal"),
                BotCommand(command="menu", description="Abrir menú principal"),
                BotCommand(command="like", description="Enviar likes en el grupo"),
                BotCommand(command="loja", description="Ver productos y comprar"),
                BotCommand(command="presentes", description="Enviar regalos Free Fire"),
                BotCommand(command="diamantes", description="Comprar diamantes"),
                BotCommand(command="snickers", description="Comprar código Snickers"),
                BotCommand(command="divulgar", description="Agregar el bot a tu grupo"),
                BotCommand(command="id", description="Mostrar mi ID de Telegram"),
                BotCommand(command="suporte", description="Hablar con soporte"),
                BotCommand(command="idioma", description="Cambiar idioma del menú"),
            ],
            language_code="es",
        )
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Open main menu"),
                BotCommand(command="menu", description="Open main menu"),
                BotCommand(command="like", description="Send likes in the group"),
                BotCommand(command="loja", description="View products and buy"),
                BotCommand(command="presentes", description="Send Free Fire gifts"),
                BotCommand(command="diamantes", description="Buy diamonds"),
                BotCommand(command="snickers", description="Buy Snickers code"),
                BotCommand(command="divulgar", description="Add the bot to your group"),
                BotCommand(command="id", description="Show my Telegram ID"),
                BotCommand(command="suporte", description="Talk to support"),
                BotCommand(command="language", description="Change menu language"),
            ],
            language_code="en",
        )
        me = await bot.get_me()
        logger.info("Bot iniciado como @%s", me.username)
        if not me.can_read_all_group_messages:
            logger.warning(
                "Privacy mode ATIVO em @%s: em grupos com outros bots o /like "
                "sem @%s pode não chegar. Desative no @BotFather (/setprivacy "
                "-> Disable) e readicione o bot nos grupos, ou deixe-o admin.",
                me.username,
                me.username,
            )

        # Limpa webhook do Telegram com tentativas e verifica antes do polling.
        for attempt in range(1, 6):
            try:
                await bot.delete_webhook(drop_pending_updates=True)
                info = await bot.get_webhook_info()
                if not info.url:
                    logger.info(
                        "Webhook Telegram removido. Polling liberado (tentativa %s).",
                        attempt,
                    )
                    break
                logger.warning(
                    "Webhook Telegram ainda ativo em %s após tentativa %s.",
                    info.url,
                    attempt,
                )
            except Exception:
                logger.exception(
                    "Falha ao remover webhook Telegram na tentativa %s.",
                    attempt,
                )
            await asyncio.sleep(1)
        else:
            raise RuntimeError(
                "Não foi possível remover o webhook do Telegram; polling abortado."
            )

        logger.info("Telegram em POLLING exclusivo.")
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        if autolike_task:
            autolike_task.cancel()
            try:
                await autolike_task
            except asyncio.CancelledError:
                pass
        if autosystem_task:
            autosystem_task.cancel()
            try:
                await autosystem_task
            except asyncio.CancelledError:
                pass
        if likesystem_task:
            likesystem_task.cancel()
            try:
                await likesystem_task
            except asyncio.CancelledError:
                pass
        autolike2220_task.cancel()
        try:
            await autolike2220_task
        except asyncio.CancelledError:
            pass
        if backup_task:
            backup_task.cancel()
            try:
                await backup_task
            except asyncio.CancelledError:
                pass
        if payment_task:
            payment_task.cancel()
            try:
                await payment_task
            except asyncio.CancelledError:
                pass
        binance_task.cancel()
        try:
            await binance_task
        except asyncio.CancelledError:
            pass
        report_task.cancel()
        try:
            await report_task
        except asyncio.CancelledError:
            pass
        diamonds_task.cancel()
        try:
            await diamonds_task
        except asyncio.CancelledError:
            pass
        if runner:
            await runner.cleanup()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Encerrando...")
