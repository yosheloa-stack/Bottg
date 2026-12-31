"""Ativação do Auto-Like Premium após confirmação do PIX."""
from __future__ import annotations

import asyncio
import html
import inspect
import logging
from decimal import Decimal, ROUND_HALF_UP

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app import texts
from app.autolike_report import REGIONS, activation_text, send_fancy
from app.api_orders import TOKEN_DELIVERIES, ApiOrders, diamond_status_button
from app.config import Config
from app.database import Database
from app.keyboards.inline import back_home
from app.ob56 import AVISO_OB56, AVISO_OB56_CURTO, eh_entrega_like, likes_desligados
from app.i18n import user_lang
from app.services.autosystem_likes import AutoSystemLikesApi
from app.services.kasane_etapas import InfoResult, regiao_bloqueada
from app.services.ffhub_shop import FFHubShopApi, parse_like_delivery
from app.services.likes import measured_delta
from app.utils import clean_game_id

logger = logging.getLogger(__name__)

router = Router(name="paid_autolike")


def _valid_uid(uid: str) -> bool:
    return uid.isdigit() and 8 <= len(uid) <= 11


# Verificação de ID (info própria via kasane) aguardando confirmação:
# order_id -> InfoResult. Restart perde o cache e a ativação reconsulta.
_INFO_PENDENTE: dict[int, InfoResult] = {}

# Serializa claim+conferência+criação da ativação: toque duplo e dois
# usuários ativando o mesmo ID+plano não passam um pelo outro.
_ATIVACAO_LOCK = asyncio.Lock()


def _aceita_kwarg(fn, nome: str) -> bool:
    """Decide via inspect ANTES de chamar; except TypeError re-disparava
    envio já despachado quando o erro vinha de dentro da chamada."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return nome in params or any(
        p.kind == p.VAR_KEYWORD for p in params.values()
    )

# Regiões declaradas manualmente quando a verificação está fora do ar
# (todas menos Rússia e Índia, ordem do Yosh 17/12).
REGIOES_DECLARAVEIS = (
    "BR", "SAC", "NA", "US", "ME", "ID", "TH", "VN", "PK", "BD",
    "SG", "TW", "EU",
)

_TEXTOS = {
    "pt": {
        "conferindo": "Conferindo seu ID...",
        "confirmar": "<b>Confirmar ativação</b>",
        "nick": "Nick", "nivel": "Nível", "likes": "Likes atuais",
        "regiao": "Região",
        "confere": (
            "Confira se é a sua conta. Os envios de Auto Like funcionam "
            "para <b>todas as regiões, menos Rússia e Índia</b>."
        ),
        "ativar": "Ativar ({regiao})",
        "cancelar": "Cancelar",
        "bloqueada": (
            "<b>Região não atendida.</b>\n\n"
            "A conta <code>{uid}</code> é da região <b>{regiao}</b> "
            "(Rússia/Índia) e os envios de Auto Like não funcionam para "
            "ela. Nada foi ativado nem descontado: seu pedido continua "
            "guardado. Envie o ID de uma conta de outra região ou fale "
            "com o suporte."
        ),
        "nao_encontrado": (
            "<b>ID não encontrado.</b>\n\n"
            "Não achei a conta <code>{uid}</code> em nenhuma região. "
            "Confira o ID e envie de novo — nada foi ativado nem "
            "descontado, seu pedido continua guardado."
        ),
        "indisponivel": (
            "<b>Não deu pra conferir o ID agora.</b>\n"
            "ID: <code>{uid}</code>\n\n"
            "A verificação está indisponível no momento. Toque em "
            "<b>Tentar de novo</b> ou declare a região da sua conta "
            "(todas menos Rússia e Índia) para ativar sem verificação."
        ),
        "tentar": "Tentar de novo",
        "sem_verificacao": "Região declarada sem verificação de ID.",
    },
    "es": {
        "conferindo": "Verificando tu ID...",
        "confirmar": "<b>Confirmar activación</b>",
        "nick": "Nick", "nivel": "Nivel", "likes": "Likes actuales",
        "regiao": "Región",
        "confere": (
            "Confirma que es tu cuenta. Los envíos de Auto Like funcionan "
            "para <b>todas las regiones, menos Rusia e India</b>."
        ),
        "ativar": "Activar ({regiao})",
        "cancelar": "Cancelar",
        "bloqueada": (
            "<b>Región no atendida.</b>\n\n"
            "La cuenta <code>{uid}</code> es de la región <b>{regiao}</b> "
            "(Rusia/India) y los envíos de Auto Like no funcionan para "
            "ella. Nada fue activado ni descontado: tu pedido sigue "
            "guardado. Envía el ID de una cuenta de otra región o habla "
            "con soporte."
        ),
        "nao_encontrado": (
            "<b>ID no encontrado.</b>\n\n"
            "No encontré la cuenta <code>{uid}</code> en ninguna región. "
            "Revisa el ID y envíalo de nuevo — nada fue activado ni "
            "descontado, tu pedido sigue guardado."
        ),
        "indisponivel": (
            "<b>No se pudo verificar el ID ahora.</b>\n"
            "ID: <code>{uid}</code>\n\n"
            "La verificación está indisponible por el momento. Toca "
            "<b>Intentar de nuevo</b> o declara la región de tu cuenta "
            "(todas menos Rusia e India) para activar sin verificación."
        ),
        "tentar": "Intentar de nuevo",
        "sem_verificacao": "Región declarada sin verificación de ID.",
    },
    "en": {
        "conferindo": "Checking your ID...",
        "confirmar": "<b>Confirm activation</b>",
        "nick": "Nick", "nivel": "Level", "likes": "Current likes",
        "regiao": "Region",
        "confere": (
            "Check this is your account. Auto Like sends work for "
            "<b>every region except Russia and India</b>."
        ),
        "ativar": "Activate ({regiao})",
        "cancelar": "Cancel",
        "bloqueada": (
            "<b>Region not supported.</b>\n\n"
            "Account <code>{uid}</code> is from region <b>{regiao}</b> "
            "(Russia/India) and Auto Like sends do not work for it. "
            "Nothing was activated or deducted: your order is kept. "
            "Send an ID from another region or contact support."
        ),
        "nao_encontrado": (
            "<b>ID not found.</b>\n\n"
            "I could not find account <code>{uid}</code> in any region. "
            "Check the ID and send it again — nothing was activated or "
            "deducted, your order is kept."
        ),
        "indisponivel": (
            "<b>Could not check the ID right now.</b>\n"
            "ID: <code>{uid}</code>\n\n"
            "Verification is unavailable at the moment. Tap "
            "<b>Try again</b> or declare your account region "
            "(every region except Russia and India) to activate "
            "without verification."
        ),
        "tentar": "Try again",
        "sem_verificacao": "Region declared without ID verification.",
    },
}


def _tx(lang: str, key: str, **kwargs) -> str:
    texto = _TEXTOS.get(lang, _TEXTOS["pt"]).get(key) or _TEXTOS["pt"][key]
    return texto.format(**kwargs) if kwargs else texto


async def _verificar_id(kasane_etapas, uid: str) -> InfoResult:
    """Info própria via kasane; sem cliente/erro = indisponível."""
    info_fn = getattr(kasane_etapas, "info", None)
    if not callable(info_fn):
        return InfoResult(indisponivel=True)
    try:
        resultado = await info_fn(uid)
    except Exception:  # noqa: BLE001 - verificação fora não trava a venda
        logger.exception("Verificação de ID falhou uid=%s", uid)
        return InfoResult(indisponivel=True)
    return resultado if isinstance(resultado, InfoResult) else InfoResult(
        indisponivel=True
    )


@router.message(F.text)
async def receive_paid_autolike_uid(
    message: Message,
    db: Database,
    config: Config,
    kasane500_api,
    autosystem_likes_api: AutoSystemLikesApi,
    api_orders: ApiOrders,
    kasane_etapas=None,
) -> None:
    if not message.from_user or message.chat.type != "private":
        return

    order = await db.get_awaiting_id_order(message.from_user.id)
    if not order:
        return

    token_product = config.products.get(order["product_code"])
    if token_product and token_product.delivery in TOKEN_DELIVERIES:
        status = await message.reply("Processando seu pedido...")
        try:
            reply = await api_orders.submit_token(order, message.text or "")
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).exception(
                "Erro ao processar token do pedido %s", order["id"]
            )
            reply = (
                "Não foi possível processar o pedido agora. "
                "Nossa equipe foi avisada."
            )
        # Remove o token da conversa por segurança.
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass
        fresh = await db.get_order(int(order["id"])) or order
        markup = (
            diamond_status_button(int(order["id"]))
            if fresh.get("status") == "processing"
            else back_home()
        )
        try:
            if reply:
                await status.edit_text(reply, reply_markup=markup)
            else:
                await status.delete()
        except Exception:  # noqa: BLE001
            if reply:
                await message.answer(reply, reply_markup=markup)
        return

    # Trava OB56: ID de pedido de like não ativa nem envia agora.
    # O pedido continua awaiting_id, sem dia descontado; quando
    # religar, o cliente reenvia o ID aqui.
    _produto = config.products.get(order["product_code"])
    if (
        likes_desligados()
        and _produto
        and eh_entrega_like(_produto.delivery)
    ):
        await message.reply(AVISO_OB56, reply_markup=back_home())
        return

    uid = clean_game_id(message.text or "")
    if not _valid_uid(uid):
        await message.reply(
            "<b>ID inválido.</b>\n"
            "Envie somente o ID numérico da conta, com 8 a 11 dígitos."
        )
        return

    product = config.products.get(order["product_code"])
    if not product or product.delivery not in {
        "ffhub_autolike",
        "ffhub_like_once",
        "autosystem_autolike",
        "autolike720",
        "autolike2220",
        "likesystem_2k",
    }:
        await db.update_order_status(order["id"], "failed")
        await message.reply(
            "Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return

    await db.set_order_game_id(order["id"], uid)
    lang = await user_lang(db, message.from_user)

    if product.delivery in {"autosystem_autolike", "ffhub_autolike", "autolike720", "autolike2220"}:
        # Verificação de ID pela info própria: nick/região/nível/likes na
        # confirmação; todas as regiões menos Rússia e Índia.
        conferindo = await message.reply(_tx(lang, "conferindo"))
        info = await _verificar_id(kasane_etapas, uid)
        texto, markup = _confirmacao_ativacao(
            int(order["id"]), uid, info, lang
        )
        try:
            await conferindo.edit_text(texto, reply_markup=markup)
        except Exception:  # noqa: BLE001
            await message.reply(texto, reply_markup=markup)
        return

    # Envio avulso de likes: mesma verificação antes de enviar.
    info = await _verificar_id(kasane_etapas, uid)
    if info.encontrado and (info.bloqueada or regiao_bloqueada(info.regiao)):
        await message.reply(
            _tx(lang, "bloqueada", uid=uid, regiao=info.regiao or "RU/IN"),
            reply_markup=back_home(),
        )
        return
    if not info.encontrado and not info.indisponivel:
        await message.reply(
            _tx(lang, "nao_encontrado", uid=uid), reply_markup=back_home()
        )
        return
    regiao_avulso = info.regiao if info.encontrado else None

    if product.delivery == "likesystem_2k":
        if not await db.transition_order_status(
            int(order["id"]), "awaiting_id", "paid"
        ):
            return
        oid = order["id"]
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(text="Enviar agora", callback_data=f"ls2k:now:{oid}"),
        )
        kb.row(
            InlineKeyboardButton(
                text="Reservar para as 04:10", callback_data=f"ls2k:reserve:{oid}"
            ),
        )
        kb.row(InlineKeyboardButton(text="‹ Menu", callback_data="nav:v2:home"))
        await message.reply(
            "<b>2000 LIKES</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"ID: <code>{uid}</code>\n"
            f"Pedido: <code>#{oid}</code>\n\n"
            "<b>Enviar agora</b> — os likes são enviados na hora.\n"
            "<b>Reservar para as 04:10</b> — envio programado no reset "
            "diário (horário de Brasília).\n\n"
            "Se o envio falhar, o valor volta para o seu saldo.",
            reply_markup=kb.as_markup(),
        )
        return

    if product.delivery == "ffhub_like_once":
        # Claim atômico awaiting_id -> sending: ID reenviado/toque duplo
        # não dispara segundo envio do mesmo pedido pago.
        if not await db.transition_order_status(
            int(order["id"]), "awaiting_id", "sending"
        ):
            return
        sending = await message.reply("Enviando seus likes...")
        # Chave determinística por pedido: retry/crash cai na mesma
        # chave e a kasane deduplica. Kwargs via inspect, sem fallback
        # por TypeError (re-disparava envio já despachado).
        _kwargs500 = {}
        if _aceita_kwarg(kasane500_api.send_paid_likes, "region"):
            _kwargs500["region"] = regiao_avulso
        if _aceita_kwarg(kasane500_api.send_paid_likes, "chave_idempotencia"):
            _kwargs500["chave_idempotencia"] = (
                f"bottg500-avulso:{int(order['id'])}"
            )
        try:
            result = await kasane500_api.send_paid_likes(uid, **_kwargs500)
        except Exception:  # noqa: BLE001 - pode ter despachado: análise
            logger.exception(
                "Avulso 500 exceção pedido=%s", order["id"]
            )
            await db.update_order_status(int(order["id"]), "review")
            await sending.edit_text(
                "<b>Pedido em análise</b>\n"
                f"ID: <code>{uid}</code>\n\n"
                "Não deu pra confirmar o envio agora. Nossa equipe vai "
                "verificar e retornar o mais rápido possível.",
                reply_markup=back_home(),
            )
            return

        if not result.ok:
            try:
                await sending.delete()
            except Exception:  # noqa: BLE001
                pass
            fresh = await db.get_order(int(order["id"])) or order
            # Estorna ao saldo quando é seguro; senão vai para análise.
            await api_orders.handle_failure(fresh, result, field="ID")
            return

        data = result.data if isinstance(result.data, dict) else {}
        parsed_like = parse_like_delivery(data)
        before = parsed_like["before"]
        after = parsed_like["after"]
        delta = measured_delta(before, after)

        if delta is None:
            # Ok sem contador medido não prova entrega: análise, sem
            # marcar entregue e sem estorno cego.
            await db.update_order_status(
                int(order["id"]), "review", str(data)
            )
            await sending.edit_text(
                "<b>Pedido em análise</b>\n"
                f"ID: <code>{uid}</code>\n\n"
                "Não deu pra confirmar o envio agora. Nossa equipe vai "
                "verificar e retornar o mais rápido possível.",
                reply_markup=back_home(),
            )
            return

        if delta <= 0:
            # Delta medido 0: nada entrou, estorno integral ao saldo
            # (credit_wallet é idempotente por pedido).
            fresh = await db.get_order(int(order["id"])) or order
            await api_orders.refund_to_wallet(
                fresh, f"avulso500 delta0 pedido={order['id']}"
            )
            await sending.edit_text(
                "<b>Nenhum like foi entregue</b>\n"
                f"ID: <code>{uid}</code>\n\n"
                "O valor do pedido foi devolvido ao seu saldo no bot.",
                reply_markup=back_home(),
            )
            return

        await db.update_order_status(order["id"], "delivered", str(data))
        await db.decrement_stock(order["product_code"])

        receipt_lines = [
            "<b>LIKE2 ENVIADO</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"ID: <code>{uid}</code>",
        ]
        if before is not None:
            receipt_lines.append(f"Likes antes: <b>{before}</b>")
        receipt_lines.append(f"Enviados: <b>+{delta}</b>")
        if after is not None:
            receipt_lines.append(f"Likes depois: <b>{after}</b>")
        if delta < 500:
            # Parcial medido: estorna a parte que faltou dos 500,
            # proporcional ao valor pago (uma vez, por pedido).
            amount_cents = int(
                (Decimal(str(order.get("amount") or 0)) * 100).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            refund_cents = int(
                (
                    Decimal(amount_cents) * (500 - delta) / Decimal(500)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
            if refund_cents > 0:
                await db.credit_wallet(
                    int(order["user_id"]),
                    refund_cents,
                    order_id=int(order["id"]),
                    description=(
                        f"Estorno parcial do pedido #{order['id']}"
                    ),
                )
                receipt_lines.append(
                    "Parte não entregue devolvida ao seu saldo: "
                    f"<b>R$ {refund_cents / 100:.2f}</b>".replace(".", ",")
                )
        receipt_lines += ["", "Pedido concluído com sucesso."]
        await sending.edit_text(
            "\n".join(receipt_lines),
            reply_markup=back_home(),
        )
        return


async def _existing_active_sub(db: Database, user_id: int, uid: str, provider: str):
    """Assinatura ativa do mesmo usuário+ID+plano, se houver (soma de dias)."""
    fetch = getattr(db, "autolike_subscriptions_for", None)
    if not callable(fetch):
        return None
    try:
        rows = await fetch(user_id=user_id, limit=50)
    except Exception:  # noqa: BLE001
        return None
    for row in rows or []:
        if (
            str(row.get("game_id")) == str(uid)
            and str(row.get("provider") or "") == provider
            and str(row.get("status") or "active") == "active"
        ):
            return row
    return None


async def _activate_autolike(
    message: Message,
    db: Database,
    config: Config,
    autosystem_likes_api: AutoSystemLikesApi,
    order: dict,
    uid: str,
    region: str,
    info: InfoResult | None = None,
    sem_verificacao: bool = False,
) -> None:
    """Cria (ou soma dias na) assinatura 220, 500, 720 ou 2220 após o ID.

    Mesmo usuário + mesmo ID + mesmo plano nunca duplica: os dias somam
    na assinatura ativa existente. Região é a detectada na verificação
    de ID (todas menos Rússia e Índia) ou a declarada sem verificação.
    """
    if likes_desligados():
        # Trava OB56: não cria/soma assinatura nem desconta dia.
        await message.answer(AVISO_OB56, reply_markup=back_home())
        return
    region = str(region or "BR").upper()
    if regiao_bloqueada(region):
        await message.answer(
            _tx("pt", "bloqueada", uid=uid, regiao=region),
            reply_markup=back_home(),
        )
        return
    # Claim atômico awaiting_id -> paid: toque duplo no Ativar só
    # entra uma vez (o segundo encontra o pedido já reivindicado).
    if not await db.transition_order_status(
        int(order["id"]), "awaiting_id", "paid"
    ):
        await message.answer(
            "Esse cadastro já foi concluído.", reply_markup=back_home()
        )
        return
    user_id = int(order["user_id"])
    product = config.products.get(order["product_code"])
    if not product:
        await db.update_order_status(order["id"], "failed")
        await message.answer(
            "Não consegui localizar o produto deste pedido. "
            "Fale com o suporte.",
            reply_markup=back_home(),
        )
        return
    days = int(order.get("plan_days") or product.days or 0)

    plans = {
        "autosystem_autolike": ("autosystem", "220 LIKE", "220 likes", 90),
        "ffhub_autolike": ("ffhub", "500/1000+ LIKE", "500 a 1.000 likes", 365),
        "autolike720": ("kasane720", "720 LIKE", "720 likes", 90),
        "autolike2220": ("reserva2220", "2220 LIKE", "2.220 likes", 90),
    }
    provider, plan_label, per_send, max_days = plans.get(
        product.delivery, ("ffhub", "500/1000+ LIKE", "500 a 1.000 likes", 365)
    )

    if not 1 <= days <= max_days:
        await db.update_order_status(order["id"], "failed")
        await message.reply(
            "O período deste pedido está inválido. Fale com o suporte."
        )
        return

    # Auto Like 220 entrega via kasane freefirelikes220: ativação não
    # exige chave local; kasane nao_configurado na entrega vira
    # indisponível sem desconto + alerta (scheduler).

    # Mesmo ID + mesmo plano ativo de OUTRO usuário: bloqueia (dois
    # planos iguais no mesmo ID duplicariam envio/custo). Pedido volta
    # pra awaiting_id pra o cliente enviar outro ID; nada é descontado.
    fetch = getattr(db, "autolike_subscriptions_for", None)
    if callable(fetch):
        try:
            rows = await fetch(game_id=str(uid), limit=50)
        except Exception:  # noqa: BLE001
            rows = []
        for row in rows or []:
            if (
                str(row.get("provider") or "") == provider
                and str(row.get("status") or "active") == "active"
                and int(row.get("user_id") or 0) != user_id
                and int(row.get("sends_done") or 0)
                < int(row.get("days_total") or 0)
            ):
                await db.transition_order_status(
                    int(order["id"]), "paid", "awaiting_id"
                )
                await message.answer(
                    "<b>Este ID já tem esse plano ativo.</b>\n"
                    f"ID: <code>{uid}</code>\n\n"
                    "Nada foi ativado nem descontado: seu pedido "
                    "continua guardado. Envie o ID de outra conta ou "
                    "fale com o suporte.",
                    reply_markup=back_home(),
                )
                return

    existing = await _existing_active_sub(db, user_id, uid, provider)
    merged = bool(existing and int(existing.get("order_id") or 0) != int(order["id"]))

    sub_id = None
    try:
        if product.delivery in {"autolike720", "autolike2220"}:
            create_name = f"create_{product.delivery}_subscription"
            create = getattr(db, create_name, None)
            if not callable(create):
                raise RuntimeError(f"{create_name} ausente")
            result = await create(
                order_id=int(order["id"]),
                user_id=user_id,
                game_id=uid,
                days_total=days,
            )
            if isinstance(result, (tuple, list)):
                sub_id = int(result[0]) if result else None
                if len(result) > 1:
                    merged = merged or bool(result[1])
            elif result:
                sub_id = int(result)
        elif product.delivery == "autosystem_autolike":
            sub_id = await db.create_autosystem_autolike_subscription(
                order_id=order["id"],
                user_id=user_id,
                game_id=uid,
                days_total=days,
            )
        else:
            sub_id = await db.create_ffhub_autolike_subscription(
                order_id=order["id"],
                user_id=user_id,
                game_id=uid,
                days_total=days,
            )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Falha ao ativar Auto Like pedido=%s delivery=%s",
            order["id"],
            product.delivery,
        )
        await db.update_order_status(order["id"], "review")
        await _alert_admins(
            message.bot,
            config,
            order,
            f"Ativação do {plan_label} falhou após o pagamento; "
            "pedido em análise para ativação manual.",
            title="Auto Like: pedido precisa de atenção",
        )
        await message.answer(
            "<b>Pagamento confirmado!</b>\n\n"
            "Seu plano está sendo ativado pela equipe e você será avisado "
            "aqui assim que estiver pronto. Guarde o número do pedido: "
            f"<code>#{order['id']}</code>",
            reply_markup=back_home(),
        )
        return

    if sub_id:
        if _aceita_kwarg(db.set_autolike_region, "subscription_id"):
            await db.set_autolike_region(
                subscription_id=int(sub_id), region=region
            )
        else:
            await db.set_autolike_region(order_id=order["id"], region=region)
    await db.update_order_status(order["id"], "active")
    await db.decrement_stock(order["product_code"])

    next_send_ts = None
    if sub_id:
        get_sub = getattr(db, "get_autolike_subscription", None)
        if callable(get_sub):
            try:
                sub = await get_sub(int(sub_id))
            except Exception:  # noqa: BLE001
                sub = None
            if sub:
                next_send_ts = sub.get("next_send_at")
    if not next_send_ts and product.delivery in {"autolike720", "autolike2220"}:
        next_send_ts = _next_autolike_window_epoch(product.delivery)

    footer = None
    if sem_verificacao:
        logger.info(
            "Auto Like ativado sem verificação de ID | pedido=%s uid=%s regiao=%s",
            order["id"], uid, region,
        )
        footer = _tx("pt", "sem_verificacao")
    if merged:
        footer = (
            f"Dias somados ao plano existente deste ID: <b>+{days} dias</b>.\n"
            "Acompanhe em <b>Meus envios</b>."
        )
    elif product.delivery in {"autolike720", "autolike2220"}:
        _hora = "06:10" if product.delivery == "autolike720" else "04:10"
        footer = (
            f"Envio diário às <b>{_hora}</b> (horário de Brasília).\n"
            "Acompanhe cada envio em <b>Meus envios</b>."
        )
    await send_fancy(
        message.bot,
        db,
        message.chat.id,
        activation_text(
            plan=plan_label,
            uid=uid,
            region=region,
            days=days,
            per_send=per_send,
            next_send_ts=int(next_send_ts) if next_send_ts else None,
            footer=footer,
        ),
        reply_markup=back_home(),
    )


def _confirmacao_ativacao(
    order_id: int, uid: str, info: InfoResult, lang: str
) -> tuple[str, InlineKeyboardMarkup]:
    """Tela pós-verificação: confirma, bloqueia RU/IN, ID inexistente ou
    info fora do ar (tentar de novo / declarar região)."""
    if info.encontrado and (info.bloqueada or regiao_bloqueada(info.regiao)):
        _INFO_PENDENTE.pop(order_id, None)
        return (
            _tx(lang, "bloqueada", uid=uid, regiao=info.regiao or "RU/IN"),
            back_home(),
        )
    if not info.encontrado and not info.indisponivel:
        _INFO_PENDENTE.pop(order_id, None)
        return _tx(lang, "nao_encontrado", uid=uid), back_home()
    if info.indisponivel or not info.encontrado:
        _INFO_PENDENTE.pop(order_id, None)
        rows = [
            [InlineKeyboardButton(
                text=_tx(lang, "tentar"),
                callback_data=f"alinfo:{order_id}",
            )]
        ]
        for i in range(0, len(REGIOES_DECLARAVEIS), 4):
            rows.append([
                InlineKeyboardButton(
                    text=regiao,
                    callback_data=f"alreg:{order_id}:{regiao}:manual",
                )
                for regiao in REGIOES_DECLARAVEIS[i:i + 4]
            ])
        rows.append([InlineKeyboardButton(
            text=_tx(lang, "cancelar"), callback_data="cancel"
        )])
        return (
            _tx(lang, "indisponivel", uid=uid),
            InlineKeyboardMarkup(inline_keyboard=rows),
        )
    _INFO_PENDENTE[order_id] = info
    regiao = str(info.regiao or "BR").upper()
    linhas = [_tx(lang, "confirmar")]
    if info.nick:
        linhas.append(
            f"{_tx(lang, 'nick')}: <b>{html.escape(str(info.nick))}</b>"
        )
    linhas.append(f"ID: <code>{uid}</code>")
    if info.nivel is not None:
        linhas.append(f"{_tx(lang, 'nivel')}: <b>{int(info.nivel)}</b>")
    if info.likes is not None:
        linhas.append(
            f"{_tx(lang, 'likes')}: <b>{int(info.likes):,}</b>".replace(",", ".")
        )
    linhas.append(f"{_tx(lang, 'regiao')}: <b>{html.escape(regiao)}</b>")
    linhas += ["", _tx(lang, "confere")]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=_tx(lang, "ativar", regiao=regiao),
            callback_data=f"alreg:{order_id}:{regiao}",
        )],
        [InlineKeyboardButton(
            text=_tx(lang, "cancelar"), callback_data="cancel"
        )],
    ])
    return "\n".join(linhas), markup


def _region_keyboard(order_id: int, region: str = "BR") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Ativar ({region})",
                    callback_data=f"alreg:{order_id}:{region}",
                )
            ],
            [InlineKeyboardButton(text="Cancelar", callback_data="cancel")],
        ]
    )


@router.callback_query(F.data.startswith("alinfo:"))
async def retry_autolike_info(
    callback: CallbackQuery,
    db: Database,
    kasane_etapas=None,
) -> None:
    """Tentar de novo a verificação de ID (info estava fora do ar)."""
    try:
        order_id = int((callback.data or "").split(":")[1])
    except (IndexError, ValueError):
        await callback.answer()
        return
    order = await db.get_order(order_id)
    if (
        not order
        or int(order["user_id"]) != callback.from_user.id
        or order.get("status") != "awaiting_id"
        or not order.get("game_id")
    ):
        await callback.answer("Esse cadastro já foi concluído.")
        return
    await callback.answer()
    lang = await user_lang(db, callback.from_user)
    uid = str(order["game_id"])
    info = await _verificar_id(kasane_etapas, uid)
    texto, markup = _confirmacao_ativacao(order_id, uid, info, lang)
    if callback.message:
        try:
            await callback.message.edit_text(texto, reply_markup=markup)
        except Exception:  # noqa: BLE001
            await callback.message.answer(texto, reply_markup=markup)


@router.callback_query(F.data.startswith("alreg:"))
async def choose_autolike_region(
    callback: CallbackQuery,
    db: Database,
    config: Config,
    autosystem_likes_api: AutoSystemLikesApi,
    kasane_etapas=None,
) -> None:
    if likes_desligados():
        # Trava OB56: botão Ativar não cria assinatura nem desconta dia.
        await callback.answer(AVISO_OB56_CURTO, show_alert=True)
        if callback.message:
            await callback.message.answer(AVISO_OB56, reply_markup=back_home())
        return
    partes = (callback.data or "").split(":")
    try:
        order_id = int(partes[1])
        region = partes[2].upper()
    except (IndexError, ValueError):
        await callback.answer()
        return
    manual = len(partes) > 3 and partes[3] == "manual"
    order = await db.get_order(order_id)
    lang = await user_lang(db, callback.from_user)
    if regiao_bloqueada(region) or region not in REGIONS and region not in REGIOES_DECLARAVEIS:
        await callback.answer(
            _tx(lang, "bloqueada", uid=(order or {}).get("game_id") or "",
                regiao=region)[:190],
            show_alert=True,
        )
        return
    if (
        not order
        or int(order["user_id"]) != callback.from_user.id
        or order.get("status") != "awaiting_id"
        or not order.get("game_id")
    ):
        await callback.answer("Esse cadastro já foi concluído.")
        return

    uid = str(order["game_id"])
    info = None if manual else _INFO_PENDENTE.pop(order_id, None)
    if not manual and info is None:
        # Restart perdeu o cache: reconsulta antes de ativar no escuro.
        info = await _verificar_id(kasane_etapas, uid)
        if info.encontrado and (
            info.bloqueada or regiao_bloqueada(info.regiao)
        ):
            texto, markup = _confirmacao_ativacao(order_id, uid, info, lang)
            await callback.answer()
            if callback.message:
                await callback.message.edit_text(texto, reply_markup=markup)
            return
        if not info.encontrado:
            # Info caiu entre a confirmação e o toque: volta pra tela de
            # tentar de novo / declarar região, sem ativar no escuro.
            texto, markup = _confirmacao_ativacao(order_id, uid, info, lang)
            await callback.answer()
            if callback.message:
                await callback.message.edit_text(texto, reply_markup=markup)
            return
        region = str(info.regiao or region).upper()

    await callback.answer(f"Região {region} selecionada")
    if not callback.message:
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    # Lock + claim atômico dentro: toque duplo não ativa duas vezes e
    # dois usuários não ativam o mesmo ID+plano ao mesmo tempo.
    async with _ATIVACAO_LOCK:
        await _activate_autolike(
            callback.message,
            db,
            config,
            autosystem_likes_api,
            order,
            uid,
            region,
            info=info,
            sem_verificacao=manual,
        )


class Like2kFailure(Exception):
    """Falha no envio 2K já tratada (devolução ou análise).

    ``client_text`` é a mensagem pronta para o cliente, sem detalhe do
    provedor. ``kind``: "refunded" (valor devolvido) ou "review" (análise).
    """

    def __init__(self, kind: str, client_text: str) -> None:
        super().__init__(kind)
        self.kind = kind
        self.client_text = client_text


def _failure_is_definite(result) -> bool:
    """True quando dá para afirmar que nada foi enviado (devolve integral).

    Timeout/rede (status 0), 408, 429 e 5xx são incertos: o envio pode ter
    acontecido, então o pedido vai para análise em vez de estorno cego.
    """
    if getattr(result, "incerto", False):
        return False
    status = int(getattr(result, "status", 0) or 0)
    if status == 0 or status in {408, 429} or status >= 500:
        return False
    return True


async def _alert_admins(
    bot: Bot, config, order: dict, detail: str, *, title: str
) -> None:
    admin_ids = getattr(config, "admin_ids", ()) or ()
    for admin_id in admin_ids:
        try:
            await bot.send_message(
                int(admin_id),
                f"<b>{html.escape(title)}</b>\n"
                f"Pedido: <code>#{order['id']}</code>\n"
                f"Cliente: <code>{order['user_id']}</code>\n"
                f"ID: <code>{order.get('game_id') or ''}</code>\n"
                f"Detalhe: <code>{html.escape(detail)[:500]}</code>\n\n"
                f"Resolver: <code>/reembolsar {order['id']}</code> ou "
                f"<code>/concluir {order['id']}</code>",
            )
        except Exception:  # noqa: BLE001
            pass


async def _alert_2k_admins(bot: Bot, config, order: dict, detail: str) -> None:
    await _alert_admins(
        bot, config, order, detail, title="2000 Likes: pedido precisa de atenção"
    )


def _normaliza_2k_legado(bruto) -> dict:
    """Normaliza kasane userbot2000 {ok,antes,depois,entrou,nick,erro,incerto,
    nao_configurado} e o formato legado do painel local
    {ok,status,data:{likes_sent,player_nickname},error}."""
    data = getattr(bruto, "data", None)
    if not isinstance(data, dict):
        data = {}
    def _int(*valores):
        for valor in valores:
            if valor is None or isinstance(valor, bool):
                continue
            try:
                return int(valor)
            except (TypeError, ValueError):
                continue
        return None
    return {
        "ok": bool(getattr(bruto, "ok", False)),
        "status": int(getattr(bruto, "status", 0) or 0),
        "antes": _int(getattr(bruto, "antes", None), data.get("likes_before")),
        "depois": _int(getattr(bruto, "depois", None), data.get("likes_after")),
        "entrou": _int(getattr(bruto, "entrou", None), data.get("likes_sent")),
        "nick": getattr(bruto, "nick", None) or data.get("player_nickname"),
        "erro": getattr(bruto, "erro", None) or getattr(bruto, "error", None),
        "incerto": bool(getattr(bruto, "incerto", False)),
        "nao_configurado": bool(getattr(bruto, "nao_configurado", False)),
        "credencial": bool(getattr(bruto, "credencial", False)),
        "raw": data,
    }


async def deliver_likesystem_2k(
    bot: Bot,
    db: Database,
    kasane_etapas,
    order: dict,
    config=None,
) -> str:
    """Entrega pedido ANTIGO já pago do 2000 Likes avulso (removido da venda).

    Caminho de produção: kasane POST /api/bottg/userbot2000,
    chave de idempotência determinística por pedido. Pedido pago pendente
    (awaiting_id/paid/reserved) não some nem duplica: a transição
    paid/reserved -> sending é atômica e a kasane deduplica pela chave.
    Falha provada devolve integral (parcial confirmado devolve só a parte
    que faltou); incerto marca review e avisa os donos. O cliente nunca
    vê erro do provedor.

    Aceita também o objeto legado com send_likes/player_info (mocks e
    testes antigos); produção injeta KasaneEtapasApi.
    """
    if likes_desligados():
        # Trava OB56: não reivindica o pedido, não envia, não devolve
        # nem marca análise. Pedido pago/reservado fica guardado.
        raise Like2kFailure(
            "ob56",
            AVISO_OB56
            + f"\n\nSeu pedido <code>#{int(order['id'])}</code> está "
            "guardado e nada foi descontado. Quando o serviço voltar, "
            "toque em <b>Enviar agora</b> de novo.",
        )
    from decimal import Decimal

    from app.utils import format_price

    order_id = int(order["id"])
    uid = str(order["game_id"])
    claimed = False
    for from_status in ("paid", "reserved"):
        if await db.transition_order_status(order_id, from_status, "sending"):
            claimed = True
            break
    if not claimed:
        fresh = await db.get_order(order_id) or order
        raise Like2kFailure(
            "review" if fresh.get("status") == "review" else "refunded",
            "<b>Este pedido já foi processado.</b>\n\n"
            f"Pedido: <code>#{order_id}</code>\n"
            "Confira em <b>Meus pedidos</b>. Se algo estiver errado, "
            "fale com o suporte informando o número do pedido.",
        )

    likes_before = None
    nickname = "Jogador"
    player_info = getattr(kasane_etapas, "player_info", None)
    if callable(player_info):
        try:
            info_before = await player_info(uid)
            if info_before.ok and isinstance(info_before.data, dict):
                basic = info_before.data.get("basicInfo") or {}
                likes_before = basic.get("liked")
                nickname = str(basic.get("nickname") or nickname)
        except Exception:  # noqa: BLE001
            pass

    userbot2000 = getattr(kasane_etapas, "userbot2000", None)
    if callable(userbot2000):
        bruto = await userbot2000(uid, f"bottg2k-legado:{order_id}")
    else:
        bruto = await kasane_etapas.send_likes(uid, amount=2000)
    result = _normaliza_2k_legado(bruto)
    if result["antes"] is not None:
        likes_before = result["antes"]
    if result["nick"]:
        nickname = str(result["nick"])

    def _fmt(value) -> str:
        return f"{int(value):,}".replace(",", ".")

    entregues = result["entrou"]
    if entregues is None and likes_before is not None and result["depois"] is not None:
        entregues = max(0, int(result["depois"]) - int(likes_before))
    if entregues is not None:
        entregues = max(0, min(2000, int(entregues)))

    # Sucesso só com entrega medida completa; ok sem número = incerto.
    if result["ok"] and entregues is not None and entregues >= 2000:
        await db.update_order_status(
            order_id, "delivered", str(result["raw"] or result)[:2000]
        )
        await db.decrement_stock(order["product_code"])
        lines = [
            "<b>COMPROVANTE — 2000 LIKES</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Nick: <b>{html.escape(nickname)}</b>",
            f"ID: <code>{uid}</code>",
            f"Pedido: <code>#{order_id}</code>",
        ]
        if likes_before is not None:
            lines.append(f"Likes antes: <b>{_fmt(likes_before)}</b>")
        lines.append(f"Likes enviados: <b>+{_fmt(entregues)}</b>")
        depois = result["depois"]
        if depois is None and likes_before is not None:
            depois = int(likes_before) + entregues
        if depois is not None:
            lines.append(f"Likes depois: <b>{_fmt(depois)}</b>")
        lines += ["━━━━━━━━━━━━━━━━━━━━", "Pedido concluído. Obrigado pela compra!"]
        return "\n".join(lines)

    detail = str(result["erro"] or result["raw"] or "")[:1000]
    logger.warning(
        "2K legado falhou pedido=%s status=%s erro=%s entrou=%s",
        order_id, result["status"], result["erro"], entregues,
    )
    amount = Decimal(str(order.get("amount") or 0)).quantize(Decimal("0.01"))

    class _Shim:
        pass

    shim = _Shim()
    shim.incerto = result["incerto"] or (result["ok"] and entregues is None)
    shim.status = result["status"]
    if _failure_is_definite(shim) and not result["nao_configurado"] or result["nao_configurado"]:
        # Parcial confirmado: devolve só a parte que faltou, proporcional.
        if entregues:
            faltam = 2000 - entregues
            refund = (amount * Decimal(faltam) / Decimal(2000)).quantize(
                Decimal("0.01"))
            cents = int((refund * 100).to_integral_value())
            new_balance = await db.credit_wallet(
                int(order["user_id"]),
                cents,
                order_id=order_id,
                description=(
                    f"Estorno parcial do pedido #{order_id} "
                    f"({entregues} de 2000 Likes entregues)"
                ),
            )
            await db.update_order_status(order_id, "partial", detail)
            await db.decrement_stock(order["product_code"])
            if result["nao_configurado"]:
                await _alert_2k_admins(
                    bot, config, order,
                    "Userbot 2.000 via kasane não configurado (nao_configurado). "
                    "Confira BOTTG_SERVICE_KEY e a configuração na kasane.",
                )
            raise Like2kFailure(
                "refunded",
                "<b>Entrega parcial — 2000 LIKES</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Pedido: <code>#{order_id}</code>\n"
                f"ID: <code>{uid}</code>\n"
                f"Likes entregues: <b>+{_fmt(entregues)}</b>\n\n"
                "Não foi possível completar os 2.000 agora. "
                f"O valor proporcional aos {_fmt(faltam)} likes que "
                f"faltaram, <b>R$ {format_price(refund)}</b>, foi "
                "devolvido ao seu saldo no bot.\n"
                f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>",
            )
        cents = int((amount * 100).to_integral_value())
        new_balance = await db.credit_wallet(
            int(order["user_id"]),
            cents,
            order_id=order_id,
            description=f"Estorno do pedido #{order_id} (2000 Likes)",
        )
        await db.update_order_status(order_id, "refunded", detail)
        if (
            not getattr(kasane_etapas, "configured", True)
            or result["nao_configurado"]
            or result["credencial"]
        ):
            await _alert_2k_admins(
                bot, config, order,
                "Userbot 2.000 via kasane não configurado ou recusado. "
                "Confira BOTTG_SERVICE_KEY e a configuração na kasane.",
            )
        raise Like2kFailure(
            "refunded",
            "<b>Não foi possível enviar os 2.000 likes agora.</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Pedido: <code>#{order_id}</code>\n"
            f"ID: <code>{uid}</code>\n\n"
            f"O valor de <b>R$ {format_price(amount)}</b> foi devolvido "
            "integralmente ao seu saldo no bot.\n"
            f"Saldo atual: <b>R$ {format_price(Decimal(new_balance) / Decimal(100))}</b>\n\n"
            "Você pode tentar a compra de novo quando quiser.",
        )
    await db.update_order_status(order_id, "review", detail)
    await _alert_2k_admins(bot, config, order, detail)
    raise Like2kFailure(
        "review",
        "<b>Seu pedido ficou em análise.</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Pedido: <code>#{order_id}</code>\n"
        f"ID: <code>{uid}</code>\n\n"
        "O envio não foi confirmado. Nossa equipe vai verificar e, "
        "se os likes não tiverem sido entregues, o valor volta para "
        "o seu saldo. Você será avisado aqui.",
    )


# Nome claro do caminho legado (pedido antigo já pago).
deliver_legado_2000 = deliver_likesystem_2k


@router.callback_query(F.data.startswith("ls2k:now:"))
async def cb_ls2k_now(
    cb: CallbackQuery,
    db: Database,
    config: Config,
    kasane_etapas,
) -> None:
    if likes_desligados():
        await cb.answer(AVISO_OB56_CURTO, show_alert=True)
        if cb.message:
            await cb.message.answer(AVISO_OB56, reply_markup=back_home())
        return
    await cb.answer()
    try:
        order_id = int((cb.data or "").split(":")[-1])
    except ValueError:
        return
    order = await db.get_order(order_id)
    if (
        not order
        or int(order["user_id"]) != cb.from_user.id
        or order["status"] != "paid"
    ):
        await cb.message.edit_text(
            "Pedido não encontrado ou já processado. Confira em "
            "<b>Meus pedidos</b>.",
            reply_markup=back_home(),
        )
        return

    sending = await cb.message.edit_text("Enviando 2.000 likes, só um instante...")
    try:
        receipt = await deliver_likesystem_2k(
            cb.bot, db, kasane_etapas, order, config
        )
    except Like2kFailure as exc:
        await sending.edit_text(exc.client_text, reply_markup=back_home())
        return
    await sending.edit_text(receipt, reply_markup=back_home())


@router.callback_query(F.data.startswith("ls2k:reserve:"))
async def cb_ls2k_reserve(
    cb: CallbackQuery,
    db: Database,
) -> None:
    if likes_desligados():
        # Não reserva: pedido continua paid, guardado para religar.
        await cb.answer(AVISO_OB56_CURTO, show_alert=True)
        if cb.message:
            await cb.message.answer(AVISO_OB56, reply_markup=back_home())
        return
    await cb.answer()
    try:
        order_id = int((cb.data or "").split(":")[-1])
    except ValueError:
        return
    order = await db.get_order(order_id)
    if (
        not order
        or int(order["user_id"]) != cb.from_user.id
        or not await db.transition_order_status(order_id, "paid", "reserved")
    ):
        await cb.message.edit_text(
            "Pedido não encontrado ou já processado. Confira em "
            "<b>Meus pedidos</b>.",
            reply_markup=back_home(),
        )
        return

    await cb.message.edit_text(
        "<b>RESERVADO — 2000 LIKES</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"ID: <code>{order['game_id']}</code>\n"
        f"Pedido: <code>#{order_id}</code>\n"
        "Envio programado: <b>04:10 (horário de Brasília)</b>\n\n"
        "Você recebe o comprovante aqui assim que os likes forem enviados. "
        "Se algo falhar, o valor volta para o seu saldo e você é avisado.",
        reply_markup=back_home(),
    )


# ---------------------------------------------------------------------------
# Aviso de falha do Auto Like ao cliente (sem nome de provedor).
# O agendador diário (bot.py) deve chamar notify_autolike_failure quando a
# tentativa do dia falhar, em vez de seguir em silêncio.
# ---------------------------------------------------------------------------
def autolike_failure_text(
    *,
    plan_label: str,
    game_id: str,
    nickname: str | None = None,
    next_at: int | None = None,
    done: int | None = None,
    total: int | None = None,
) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    lines = [
        f"<b>{html.escape(plan_label)}: envio de hoje não realizado</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    lines.append(f"ID: <code>{html.escape(str(game_id))}</code>")
    lines.append("")
    lines.append(
        "Não foi possível entregar os likes de hoje. "
        "Este dia <b>não foi descontado</b> do seu plano."
    )
    if done is not None and total is not None:
        lines.append(f"Entregas realizadas: <b>{done}/{total}</b>")
    if next_at:
        when = datetime.fromtimestamp(
            int(next_at), ZoneInfo("America/Sao_Paulo")
        ).strftime("%d/%m/%Y às %H:%M")
        lines.append(f"Nova tentativa automática: <b>{when}</b> (horário de Brasília).")
    lines.append("")
    lines.append("Você não precisa fazer nada. Se repetir, fale com o suporte.")
    return "\n".join(lines)


async def notify_autolike_failure(
    bot: Bot,
    sub: dict,
    *,
    plan_label: str,
    nickname: str | None = None,
    next_at: int | None = None,
) -> None:
    """Avisa o cliente (e o grupo vinculado, se houver) da falha do dia."""
    text = autolike_failure_text(
        plan_label=plan_label,
        game_id=str(sub.get("game_id") or ""),
        nickname=nickname or sub.get("nickname"),
        next_at=next_at if next_at is not None else sub.get("next_send_at"),
        done=int(sub.get("sends_done") or 0),
        total=int(sub.get("days_total") or 0),
    )
    try:
        await bot.send_message(int(sub["user_id"]), text, reply_markup=back_home())
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao avisar cliente do Auto Like sub=%s", sub.get("id"))
    notify_chat_id = sub.get("notify_chat_id")
    if notify_chat_id is not None:
        kwargs = {}
        if sub.get("notify_thread_id") is not None:
            kwargs["message_thread_id"] = int(sub["notify_thread_id"])
        try:
            await bot.send_message(int(notify_chat_id), text, **kwargs)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Falha ao avisar grupo do Auto Like sub=%s", sub.get("id")
            )


def _next_autolike_window_epoch(delivery: str) -> int:
    """Próxima janela fixa (BRT) da modalidade: 720=06:10, 2220=04:10."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/Sao_Paulo")
    hora, minuto = (6, 10) if delivery == "autolike720" else (4, 10)
    now = datetime.now(tz)
    target = now.replace(hour=hora, minute=minuto, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return int(target.timestamp())
