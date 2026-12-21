"""Handler de envio de likes. Funciona SOMENTE em grupos (via /like)."""
from __future__ import annotations

import asyncio
import html
import inspect
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.autolike_report import (
    announce_autolike_layout,
    autolike_layout_text,
    edit_fancy,
)
from app import texts
from app.announcements import announce_autolike_send
from app.config import Config
from app.database import Database
from app.i18n import user_lang
from app.keyboards.inline import main_menu
from app.owner_auth import group_has_owner_admin, resolve_owner_id
from app.services.autosystem_likes import AutoSystemLikesApi
from app.services.ffhub_shop import FFHubShopApi, parse_like_delivery
from app.services.likes import LIKE_QUANTITY, measured_delta
from app.utils import clean_game_id

router = Router(name="likes")
logger = logging.getLogger(__name__)

GROUP_TYPES = {"group", "supergroup"}
# Máximo de IDs num único /like (VIP/dono). Dá para repetir o comando sem limite.
MAX_IDS_PER_COMMAND = 10


async def _buy_vip_markup(message: Message) -> InlineKeyboardMarkup | None:
    """Botão Adquirir VIP do aviso de limite: abre a compra do VIP no privado."""
    if message.chat.type == "private":
        url = None
    else:
        me = await message.bot.get_me()
        if not me.username:
            return None
        url = f"https://t.me/{me.username}?start=vip"
    button = (
        InlineKeyboardButton(text="Adquirir VIP", url=url)
        if url
        else InlineKeyboardButton(text="Adquirir VIP", callback_data="shop:vip")
    )
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def _add_group_markup(
    bot: Bot,
    base: InlineKeyboardMarkup | None = None,
) -> InlineKeyboardMarkup | None:
    """Botão "Adicionar em grupo" embaixo de toda resposta de likes."""
    try:
        me = await bot.get_me()
    except Exception:  # noqa: BLE001
        return base
    if not me.username:
        return base
    rows = list(base.inline_keyboard) if base else []
    rows.append(
        [
            InlineKeyboardButton(
                text="Adicionar em grupo",
                url=f"https://t.me/{me.username}?startgroup=true",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _valid_like_uid(game_id: str) -> bool:
    """Valida ID numérico aceito pelo comando /like."""
    return game_id.isdigit() and 8 <= len(game_id) <= 11


def _to_counter_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip().replace(".", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


async def _do_send_like(
    message: Message,
    game_id: str,
    autosystem_likes_api: AutoSystemLikesApi,
    db: Database,
    *,
    use_cooldown: bool = True,
    kasane_etapas=None,
) -> None:
    """Envia /like 220 via kasane freefirelikes220 (Auto Like System).

    Antes de enviar, verifica o ID na info própria: Rússia/Índia não
    recebe e ID inexistente não gasta o envio. Info fora do ar segue
    sem verificação (região BR, comportamento antigo).
    """
    status_msg = await message.reply("Enviando likes...", reply_markup=await _add_group_markup(message.bot))
    started_at = time.perf_counter()

    if not autosystem_likes_api.enabled:
        if use_cooldown:
            await db.release_like_slot(message.from_user.id)
        await status_msg.edit_text(
            "<b>Serviço de likes não configurado.</b>\n"
            "Avise um administrador.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    # Verificação de ID (info própria via kasane).
    regiao_like = "BR"
    info_fn = getattr(kasane_etapas, "info", None)
    if callable(info_fn):
        try:
            info = await info_fn(game_id)
        except Exception:  # noqa: BLE001 - info fora não trava o /like
            info = None
        if info is not None and getattr(info, "encontrado", False):
            from app.services.kasane_etapas import regiao_bloqueada

            if getattr(info, "bloqueada", False) or regiao_bloqueada(
                getattr(info, "regiao", None)
            ):
                if use_cooldown:
                    await db.release_like_slot(message.from_user.id)
                await status_msg.edit_text(
                    "<b>Região não atendida.</b>\n"
                    f"ID: <code>{html.escape(str(game_id))}</code>\n\n"
                    "Os envios de likes funcionam para todas as regiões, "
                    "menos <b>Rússia e Índia</b>.",
                    reply_markup=await _add_group_markup(message.bot),
                )
                return
            regiao_like = str(info.regiao or "BR").upper()
        elif info is not None and not getattr(info, "indisponivel", False):
            if use_cooldown:
                await db.release_like_slot(message.from_user.id)
            await status_msg.edit_text(
                texts.LIKE_NOT_FOUND,
                reply_markup=await _add_group_markup(message.bot),
            )
            return

    import inspect as _inspect

    _send_kwargs = {"quantity": LIKE_QUANTITY}
    if "region" in _inspect.signature(autosystem_likes_api.send_like).parameters:
        _send_kwargs["region"] = regiao_like
    # Delta 0 provado (pool/ritmo do fornecedor, ex. 19/12 12:56 BRT):
    # tenta de novo espaçado antes de desistir — chave nova por tentativa,
    # sem repetir envio incerto e sem cobrar/cooldown em dobro.
    result = await autosystem_likes_api.send_like(game_id, **_send_kwargs)
    # 20/12 22:36: fonte sem bots nas duas chaves = delta 0 em todo ID;
    # 2 retentativas de 45s faziam o /like parecer travado por ~95s.
    # Uma retentativa curta só, depois conclui honesto.
    for _tentativa in range(1):
        _d = result.data if isinstance(result.data, dict) else {}
        _provado_zero = (
            not result.ok
            and not _d.get("probably_sent")
            and not _d.get("delivery_unknown")
            and not _d.get("nao_configurado")
            and (_d.get("likes_sent") or 0) == 0
        )
        if not _provado_zero:
            break
        logger.warning(
            "/like delta 0 provado uid=%s tentativa=%s — retentando em 20s",
            game_id, _tentativa + 1,
        )
        try:
            await status_msg.edit_text(
                "Enviando likes... tentando de novo.",
                reply_markup=await _add_group_markup(message.bot),
            )
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(20)
        result = await autosystem_likes_api.send_like(game_id, **_send_kwargs)
    data = result.data if isinstance(result.data, dict) else {}
    error = (result.error or "").strip()
    if "etapa" in error.lower():
        # Estágio interno nunca vai pro cliente: total honesto, sem fornecedor.
        error = (
            "Nenhum like entrou agora. O serviço está sem entrega "
            "neste momento — tente novamente mais tarde."
        )

    if result.ok:
        nick = data.get("nickname") or "Jogador"
        before = data.get("likes_before")
        after = data.get("likes_after")
        region = data.get("region") or "BR"

        before_int = _to_counter_int(before)
        after_int = _to_counter_int(after)
        # Recibo só com o delta medido do contador. Sem antes/depois,
        # nada é dado como entregue (reportado/confirmado não conta).
        delta = measured_delta(before_int, after_int)
        sent_int = delta if delta is not None else 0

        if use_cooldown:
            if sent_int > 0:
                await db.complete_like_slot(message.from_user.id)
            else:
                await db.release_like_slot(message.from_user.id)

        elapsed = time.perf_counter() - started_at
        logger.info(
            "LIKE Auto System | uid=%s antes=%s depois=%s enviado=%s",
            game_id,
            before_int,
            after_int,
            sent_int,
        )

        if sent_int <= 0:
            # Nenhum like medido: não é sucesso. O limite do comando já foi
            # liberado acima, então o usuário pode tentar outro ID.
            if delta is None:
                detail = (
                    "O envio não foi confirmado pelo contador de likes. "
                    "Confira o perfil em alguns minutos antes de tentar de novo."
                )
            else:
                detail = (
                    "Este ID já atingiu o limite de likes que pode receber "
                    "hoje. Tente novamente amanhã."
                )
            await status_msg.edit_text(
                "<b>Nenhum like foi entregue</b>\n"
                f"ID: <code>{html.escape(str(game_id))}</code>\n\n"
                f"{detail}",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        layout_fields = dict(
            plan=f"{sent_int} LIKE" if sent_int else "LIKE",
            title="LIKE SEND SUCCESS",
            nickname=str(nick),
            uid=str(game_id),
            region=str(region),
            sent=sent_int,
            before=before_int,
            after=after_int,
            done=1,
            total=1,
            elapsed=elapsed,
        )
        await edit_fancy(
            status_msg,
            db,
            autolike_layout_text(**layout_fields),
            reply_markup=await _add_group_markup(message.bot),
        )
        # Aviso no grupo só para envios feitos no privado do bot.
        if sent_int > 0 and message.chat.type == "private":
            try:
                await announce_autolike_layout(
                    message.bot,
                    db,
                    user_id=message.from_user.id,
                    **layout_fields,
                )
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao anunciar /like uid=%s", game_id)
        return

    if use_cooldown:
        if data.get("probably_sent"):
            await db.complete_like_slot(message.from_user.id)
        else:
            await db.release_like_slot(message.from_user.id)

    logger.warning(
        "Falha Auto System no /like uid=%s status=%s error=%s data=%s",
        game_id,
        result.status,
        error,
        data,
    )

    if data.get("probably_sent"):
        await status_msg.edit_text(
            "<b>Pedido recebido!</b>\n"
            f"ID: <code>{game_id}</code>\n\n"
            "O serviço confirmou o envio de forma incompleta, mas os likes "
            "provavelmente já foram entregues. Confira o perfil em alguns minutos.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if data.get("delivery_unknown"):
        await status_msg.edit_text(
            "O serviço de likes respondeu de forma incompleta. "
            "Confira o perfil em alguns minutos antes de tentar de novo.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status == 400:
        await status_msg.edit_text(
            f"{html.escape(error or 'Parâmetros inválidos para envio de likes.')}",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status in (401, 403):
        await status_msg.edit_text(
            "O serviço de likes está temporariamente indisponível. "
            "Avise um administrador.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status == 404:
        # HTTP 404 isolado nao comprova que o jogador nao existe.
        # Exigir sinal explicito da API antes de exibir erro definitivo.
        code = str(data.get("code") or "").upper()
        detail = str(error or "").lower()
        confirmed_missing = code in {"PLAYER_NOTFOUND", "PLAYER_NOT_FOUND", "UID_NOT_FOUND"}
        if confirmed_missing and ("jogador" in detail or "player" in detail or "uid" in detail):
            await status_msg.edit_text(texts.LIKE_NOT_FOUND, reply_markup=await _add_group_markup(message.bot))
        else:
            await status_msg.edit_text(
                "Não foi possível confirmar o perfil desse ID agora. "
                "Tente novamente em alguns minutos. Nenhum envio foi confirmado.",
                reply_markup=await _add_group_markup(message.bot),
            )
        return

    if result.status == 409:
        cooldown_text = data.get("tempo_restante") or ""
        await status_msg.edit_text(
            texts.LIKE_ALREADY.format(
                game_id=game_id,
                cooldown=(
                    f"{html.escape(str(cooldown_text))}"
                    if cooldown_text
                    else ""
                ),
            ),
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status == 429:
        await status_msg.edit_text(
            f"{html.escape(error or 'Limite do serviço atingido. Tente novamente em instantes.')}",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status == 503:
        await status_msg.edit_text(
            f"{html.escape(error or 'Serviço temporariamente indisponível. Tente novamente em instantes.')}",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if result.status == 0:
        # Falha de rede/transporte: nunca mostra a exceção crua ao usuário.
        await status_msg.edit_text(
            "Não consegui falar com o serviço de likes agora. "
            "Tente novamente em alguns minutos.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    if error:
        await status_msg.edit_text(f"{html.escape(error)}", reply_markup=await _add_group_markup(message.bot))
        return

    await status_msg.edit_text(texts.GENERIC_ERROR, reply_markup=await _add_group_markup(message.bot))


@router.message(Command("like", "likes"))
async def cmd_like(
    message: Message,
    command: CommandObject,
    autosystem_likes_api: AutoSystemLikesApi,
    db: Database,
    config: Config,
    bot: Bot,
    kasane_etapas=None,
) -> None:
    if not message.from_user:
        return

    owner_id = await resolve_owner_id(message, bot, config)
    is_owner = owner_id is not None
    is_vip = await db.is_vip(message.from_user.id)

    # Usuário comum/VIP segue usando /like em grupos.
    # Donos têm acesso total e podem usar também no privado.
    if message.chat.type not in GROUP_TYPES and not is_owner:
        await message.answer(texts.LIKE_PRIVATE_BLOCKED, reply_markup=await _add_group_markup(message.bot))
        return

    # Grupos administrados pelos donos são liberados. Outros grupos precisam
    # ter uma licença de aluguel ativa. Usuário VIP vale em qualquer grupo.
    if message.chat.type in GROUP_TYPES and not (is_owner or is_vip):
        owner_group = await group_has_owner_admin(message, bot, config)
        if not owner_group:
            rental = await db.active_rental_for_chat(message.chat.id)
            if not rental:
                await message.reply(
                    "<b>Bot sem licença ativa neste grupo.</b>\n\n"
                    "Para usar o envio de likes aqui, alugue o bot pelo menu "
                    "no privado e vincule a licença a este grupo.",
                    reply_markup=await _add_group_markup(message.bot),
                )
                return

    arg = (command.args or "").strip()
    if not arg:
        await message.reply("Use assim: <code>/like SEU_ID</code>", reply_markup=await _add_group_markup(message.bot))
        return

    use_cooldown = not (is_owner or is_vip)

    # VIP e dono podem mandar vários IDs de uma vez: /like ID1 ID2 ID3.
    # Quem usa o envio grátis continua com 1 ID por comando.
    raw_ids = arg.replace(",", " ").replace(";", " ").split()
    if use_cooldown:
        raw_ids = raw_ids[:1]
    game_ids: list[str] = []
    for raw in raw_ids:
        gid = clean_game_id(raw)
        if gid not in game_ids:
            game_ids.append(gid)
    invalid = [g for g in game_ids if not _valid_like_uid(g)]
    game_ids = [g for g in game_ids if _valid_like_uid(g)]
    if not game_ids:
        await message.reply(
            "ID inválido. Envie somente números, de 8 a 11 dígitos.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return
    if len(game_ids) > MAX_IDS_PER_COMMAND:
        await message.reply(
            f"Envie no máximo <b>{MAX_IDS_PER_COMMAND} IDs</b> por comando. "
            "Vou enviar para os primeiros agora; mande o resto em outro <code>/like</code>.",
            reply_markup=await _add_group_markup(message.bot),
        )
        game_ids = game_ids[:MAX_IDS_PER_COMMAND]
    if invalid:
        await message.reply(
            "Ignorei ID(s) inválido(s): "
            + ", ".join(f"<code>{html.escape(g)}</code>" for g in invalid[:10]),
            reply_markup=await _add_group_markup(message.bot),
        )
    game_id = game_ids[0]

    if use_cooldown:
        allowed, remaining = await db.acquire_like_slot(message.from_user.id)
        if not allowed and remaining < 0:
            await message.reply(
                "Seu envio anterior ainda está em andamento. Aguarde alguns instantes.",
                reply_markup=await _add_group_markup(bot),
            )
            return
        if not allowed:
            days, rem = divmod(max(0, remaining), 86400)
            hours, rem = divmod(rem, 3600)
            minutes, seconds = divmod(rem, 60)
            if days > 0:
                wait_text = f"{days}d {hours}h"
            elif hours > 0:
                wait_text = f"{hours}h {minutes}min"
            elif minutes > 0:
                wait_text = f"{minutes}min {seconds}s"
            else:
                wait_text = f"{seconds}s"

            await message.reply(
                "<b>Limite semanal atingido.</b>\n\n"
                f"Cada pessoa pode fazer <b>{db.LIKE_FREE_PER_WINDOW} envios grátis de 220 likes por semana</b>.\n"
                f"Você poderá usar novamente em <b>{wait_text}</b>.\n\n"
                "Com o VIP você envia sem esse limite. Toque em <b>Adquirir VIP</b>.",
                reply_markup=await _add_group_markup(bot, await _buy_vip_markup(message)),
            )
            return

    if not use_cooldown:
        # VIP/dono: sem limite. Envia um ID por vez, na ordem informada.
        for gid in game_ids:
            try:
                await _do_send_like(
                    message,
                    gid,
                    autosystem_likes_api,
                    db,
                    use_cooldown=False,
                    kasane_etapas=kasane_etapas,
                )
            except Exception:  # noqa: BLE001
                logger.exception("Falha no /like VIP uid=%s", gid)
                try:
                    await message.reply(
                        f"Não consegui enviar para <code>{gid}</code> agora. Tente de novo em instantes.",
                        reply_markup=await _add_group_markup(bot),
                    )
                except Exception:  # noqa: BLE001
                    pass
        return

    try:
        await _do_send_like(
            message,
            game_id,
            autosystem_likes_api,
            db,
            use_cooldown=use_cooldown,
            kasane_etapas=kasane_etapas,
        )
    except Exception:
        if use_cooldown:
            await db.release_like_slot(message.from_user.id)
        raise


@router.message(Command("like2"))
async def cmd_like2(
    message: Message,
    command: CommandObject,
    db: Database,
    config: Config,
    kasane500_api,
    bot: Bot,
) -> None:
    """Dono envia direto; clientes recebem os pacotes pagos."""
    # Manutenção do like2 (Yosh, 2026-12-20): responde e retorna antes de
    # qualquer consulta de acesso, consumo de crédito/slot VIP2 ou envio.
    await message.reply(
        "🛠️ O comando like2 está em manutenção no momento. "
        "Nenhum like foi enviado e nada foi descontado. "
        "Tente novamente mais tarde."
    )
    return

    if not message.from_user:
        return

    owner_id = await resolve_owner_id(message, bot, config)
    is_owner = owner_id is not None
    is_vip2 = await db.is_vip2(message.from_user.id)
    credits = 0 if is_owner else await db.get_like2_credits(message.from_user.id)
    arg = (command.args or "").strip()

    has_direct_access = is_owner or is_vip2 or credits > 0

    # Sem UID: dono/VIP2/grupo do dono recebe instrução do envio direto.
    if not arg and has_direct_access:
        perfil = (
            "DONO"
            if is_owner
            else "VIP2"
            if is_vip2
            else f"{credits} ENVIO(S) LIBERADO(S)"
        )
        await message.reply(
            f"<b>LIKE2 • {perfil}</b>\n\n"
            "Use assim:\n"
            "<code>/like2 SEU_ID</code>\n\n"
            "Pode usar em grupos.\n"
            "Envio direto e automático.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    # /like2 UID é uma porta separada: dono, VIP2 ou grupo validado do dono.
    # Quem não passar daqui NÃO chega à FFHub.
    if arg and not has_direct_access:
        await message.reply(
            "<b>LIKE2 exclusivo para VIP2</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Você não possui acesso VIP2 ativo nem envios liberados.\n\n"
            "Nenhuma requisição foi enviada.\n"
            "Use <code>/vip2</code> para consultar seu acesso.",
            reply_markup=await _add_group_markup(message.bot),
        )
        return

    # Daqui pra baixo só entra dono/VIP2/grupo do dono com UID informado.
    if arg and has_direct_access:
        game_id = clean_game_id(arg.split()[0])
        if not _valid_like_uid(game_id):
            await message.reply(
                "ID inválido. Envie somente números, de 8 a 11 dígitos.\n"
                "Exemplo: <code>/like2 813856263</code>",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        if not kasane500_api.configured:
            await message.reply(
                "<b>LIKE2 temporariamente indisponível.</b>\n\n"
                "A integração ainda não está configurada.",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        # VIP2 pode fazer somente 1 envio concluído a cada 24 horas.
        # Fora disso, usa os envios liberados pelo dono (/liberarlike2).
        # Donos continuam sem limite.
        vip2_slot_reserved = False
        credit_used = False
        if is_vip2 and not is_owner:
            allowed, remaining = await db.acquire_vip2_slot(message.from_user.id)
            if not allowed and credits > 0:
                credit_used = await db.consume_like2_credit(message.from_user.id)
            if not allowed and not credit_used:
                hours, rem = divmod(max(0, remaining), 3600)
                minutes, seconds = divmod(rem, 60)
                if hours > 0:
                    wait_text = f"{hours}h {minutes}min"
                elif minutes > 0:
                    wait_text = f"{minutes}min {seconds}s"
                else:
                    wait_text = f"{seconds}s"

                await message.reply(
                    "<b>Limite diário do VIP2 atingido.</b>\n\n"
                    "Seu VIP2 permite <b>1 envio de Like2 a cada 24 horas</b>.\n"
                    f"Você poderá enviar novamente em <b>{wait_text}</b>.",
                    reply_markup=await _add_group_markup(message.bot),
                )
                return
            vip2_slot_reserved = allowed
        elif not is_owner:
            credit_used = await db.consume_like2_credit(message.from_user.id)
            if not credit_used:
                await message.reply(
                    "<b>Seus envios de Like2 acabaram.</b>\n\n"
                    "Nenhuma requisição foi enviada.",
                    reply_markup=await _add_group_markup(message.bot),
                )
                return

        async def _undo_reservation() -> None:
            # Só falha PROVADA devolve. Timeout/incerto não passa aqui:
            # o envio pode ter acontecido e devolver liberaria re-disparo
            # grátis por cima (duplicando likes).
            if vip2_slot_reserved:
                await db.release_vip2_slot(message.from_user.id)
            if credit_used:
                await db.refund_like2_credit(message.from_user.id)

        async def _keep_reservation() -> None:
            # Incerto: crédito fica consumido e o slot VIP2 conta como
            # usado (24h), igual a um envio concluído.
            if vip2_slot_reserved:
                await db.complete_vip2_slot(message.from_user.id)

        status_msg = await message.reply("Enviando Like2...", reply_markup=await _add_group_markup(message.bot))
        started_at = time.perf_counter()
        access_type = (
            "owner"
            if is_owner
            else "vip2"
            if vip2_slot_reserved
            else "credito"
        )
        logger.info(
            "LIKE2 inicio | acesso=%s user=%s uid=%s",
            access_type,
            message.from_user.id,
            game_id,
        )
        # Chave determinística da reserva (usuário+ID+dia BRT+acesso):
        # repetir o comando no mesmo dia cai na mesma chave e a kasane
        # deduplica em vez de enviar de novo. Kwarg decidido via
        # inspect ANTES de chamar — except TypeError re-disparava.
        _chave_like2 = (
            f"bottg-like2:{message.from_user.id}:{game_id}:"
            f"{datetime.now(ZoneInfo('America/Sao_Paulo')).date().isoformat()}"
            f":{access_type}"
        )
        _kwargs_like2 = {}
        try:
            _params = inspect.signature(
                kasane500_api.send_paid_likes
            ).parameters
            _aceita_chave = "chave_idempotencia" in _params or any(
                p.kind == p.VAR_KEYWORD for p in _params.values()
            )
        except (TypeError, ValueError):
            _aceita_chave = True
        if _aceita_chave:
            _kwargs_like2["chave_idempotencia"] = _chave_like2
        try:
            result = await asyncio.wait_for(
                kasane500_api.send_paid_likes(game_id, **_kwargs_like2),
                timeout=60,
            )
        except asyncio.TimeoutError:
            await _keep_reservation()
            elapsed = time.perf_counter() - started_at
            logger.error(
                "LIKE2 timeout externo | acesso=%s user=%s uid=%s elapsed=%.2fs",
                access_type,
                message.from_user.id,
                game_id,
                elapsed,
            )
            await status_msg.edit_text(
                "<b>LIKE2 sem resposta do servidor</b>\n\n"
                f"ID: <code>{game_id}</code>\n"
                "A API não respondeu em até <b>60 segundos</b>.\n\n"
                "Não vou repetir automaticamente para evitar envio duplicado.",
                reply_markup=await _add_group_markup(message.bot),
            )
            return
        except Exception as exc:  # noqa: BLE001
            # Exceção pode ter vindo depois do despacho: incerto,
            # não devolve crédito/slot.
            await _keep_reservation()
            logger.exception("Erro inesperado no /like2 uid=%s", game_id)
            await status_msg.edit_text(
                "<b>Erro no LIKE2</b>\n\n"
                f"ID: <code>{game_id}</code>\n"
                "Não foi possível concluir o envio agora. Tente novamente mais tarde.",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        logger.info(
            "LIKE2 fim | acesso=%s user=%s uid=%s status=%s ok=%s elapsed=%.2fs",
            access_type,
            message.from_user.id,
            game_id,
            result.status,
            result.ok,
            time.perf_counter() - started_at,
        )

        data = result.data if isinstance(result.data, dict) else {}

        if not result.ok and not data.get("nao_configurado") and (
            data.get("delivery_unknown")
            or data.get("probably_sent")
            or result.status == 0
            or result.status in (408, 429)
            or result.status >= 500
        ):
            # Incerto: pode ter enviado. Não devolve crédito/slot.
            await _keep_reservation()
            await status_msg.edit_text(
                "<b>LIKE2: resposta incompleta</b>\n\n"
                f"ID: <code>{game_id}</code>\n"
                "O serviço cortou a resposta antes do fim. Os likes podem ter sido "
                "enviados; confira o perfil antes de tentar de novo.",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        if not result.ok:
            await _undo_reservation()
            error = (
                result.error
                or data.get("erro")
                or data.get("error")
                or data.get("mensagem")
                or data.get("message")
                or "Não foi possível concluir o envio."
            )
            await status_msg.edit_text(
                "<b>LIKE2 não enviado</b>\n\n"
                f"ID: <code>{game_id}</code>\n"
                f"{html.escape(str(error))}",
                reply_markup=await _add_group_markup(message.bot),
            )
            return

        if vip2_slot_reserved:
            await db.complete_vip2_slot(message.from_user.id)

        parsed_like = parse_like_delivery(data)
        nick = parsed_like["nickname"]
        before = parsed_like["before"]
        after = parsed_like["after"]
        delta = measured_delta(before, after)
        sent = delta if delta is not None else None
        sent_display = sent if sent is not None else "—"
        elapsed = time.perf_counter() - started_at

        lines = [
            "<b>LIKE2 ENVIADO</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Jogador: <b>{html.escape(str(nick))}</b>",
            f"ID: <code>{game_id}</code>",
        ]
        if before is not None:
            lines.append(f"Likes antes: <b>{html.escape(str(before))}</b>")
        if after is not None:
            lines.append(f"Likes agora: <b>{html.escape(str(after))}</b>")
        lines.extend(
            [
                f"Enviados: <b>+{html.escape(str(sent_display))}</b>",
                f"Tempo: <b>{elapsed:.2f}s</b>",
                "",
                f"Envio concluído via <b>{'DONO' if is_owner else 'VIP2' if vip2_slot_reserved else 'ENVIO LIBERADO'}</b>.",
            ]
        )
        if credit_used:
            lines.append(
                f"Envios restantes: <b>{await db.get_like2_credits(message.from_user.id)}</b>"
            )
        await status_msg.edit_text("\n".join(lines), reply_markup=await _add_group_markup(message.bot))
        try:
            sent_value = int(sent) if sent is not None else 0
            # Aviso no grupo só para envios feitos no privado do bot.
            if sent_value > 0 and message.chat.type == "private":
                await announce_autolike_send(
                    message.bot,
                    db,
                    user_id=message.from_user.id,
                    plan_name="LIKE2",
                    uid=game_id,
                    nickname=str(nick or "Jogador"),
                    likes_sent=sent_value,
                )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao anunciar /like2 uid=%s", game_id)
        return

    # Clientes não usam mais o menu antigo do /like2.
    # O Auto Like 500 está disponível somente no menu principal novo.
    if message.chat.type == "private":
        await message.answer(
            "<b>Auto Like 500</b>\n\n"
            "A loja antiga do /like2 foi removida.\n"
            "Use o menu principal abaixo:",
            reply_markup=main_menu(False, await user_lang(db, message.from_user)),
        )
    else:
        await message.reply(
            "O Auto Like 500 agora é comprado pelo menu privado do bot.\n"
            "Abra o privado e use <code>/start</code>.",
            reply_markup=await _add_group_markup(message.bot),
        )
