"""Idiomas do menu principal (português, espanhol e inglês)."""
from __future__ import annotations

from app import texts
from app.utils import format_price

DEFAULT_LANG = "pt"

# Ordem de exibição no seletor de idioma.
LANGUAGES: dict[str, str] = {
    "pt": "Português",
    "es": "Español",
    "en": "English",
}

WELCOME: dict[str, str] = {
    "pt": texts.WELCOME,
    "es": texts.WELCOME_ES,
    "en": texts.WELCOME_EN,
}

# Pergunta mostrada no primeiro /start, antes de o usuário escolher.
LANGUAGE_FIRST = (
    "<b>Escolha seu idioma</b>\n"
    "<b>Elige tu idioma</b>\n"
    "<b>Choose your language</b>"
)

STRINGS: dict[str, dict[str, str]] = {
    "pt": {
        "balance": "Saldo: <b>R$ {balance}</b>",
        "reseller": "Revenda: <b>{status}</b>",
        "reseller_on": "ativa",
        "reseller_off": "não ativa",
        "btn_products": "Comprar",
        "products_title": ("<b>COMPRAR</b>\n━━━━━━━━━━━━━━━━━━━━\nEscolha o que você quer. O preço aparece no botão e você confirma antes de pagar:"),
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
                "btn_passe": "Passe de Elite",
        "btn_reseller": "Revenda",
        "btn_balance": "Meu saldo",
        "btn_rent": "Alugar bot",
        "btn_vip": "Adquirir VIP",
        "btn_giftcard": "Resgatar Gift Card",
        "btn_more": "Presentes e Snickers",
        "btn_orders": "Meus pedidos",
        "btn_support": "Ajuda e suporte",
        "btn_language": "Idioma",
        "btn_autolike": "Auto Like",
        "btn_my_sends": "Meus envios",
        "btn_add_balance": "Adicionar saldo",
        "btn_account": "Minha conta",
        "btn_support_short": "Suporte",
        "btn_auto720": "Auto Like 720",
        "btn_auto2220": "Auto Like 2220",
        "btn_diamonds": "Diamantes e itens",
        "btn_vip_short": "VIP",
        "btn_back_plain": "‹ Voltar",
        "btn_home": "‹ Menu",
        "per_day": "/dia",
        "btn_prev": "‹ Anterior",
        "btn_next": "Próxima ›",
        "btn_choose_days_custom": "Escolher outro período",
        "btn_pay_pix": "Pagar com Pix",
        "btn_pay_balance": "Pagar com saldo",
        "btn_cancel": "Cancelar",
        "days_word": "dias",
        "autolike_title": "<b>AUTO LIKE</b>\n━━━━━━━━━━━━━━━━━━━━\nLikes automáticos todo dia no seu ID. Escolha o plano (o preço aparece no botão e você confirma antes de pagar):",
        "my_sends_title": "<b>MEUS ENVIOS</b>\n━━━━━━━━━━━━━━━━━━━━\nSeus planos de Auto Like por ID. Toque em um plano para ver o histórico por dia:",
        "my_sends_empty": "<b>MEUS ENVIOS</b>\n━━━━━━━━━━━━━━━━━━━━\nVocê ainda não tem envios de Auto Like.\n\nToque em <b>Auto Like</b> para contratar o primeiro plano.",
        "lbl_nick": "Nick",
        "lbl_days_done": "Dias feitos",
        "lbl_days_left": "restantes",
        "lbl_next_send": "Próximo envio",
        "lbl_status": "Status",
        "status_active": "Ativo",
        "status_completed": "Concluído",
        "status_cancelled": "Cancelado",
        "btn_remove_id": "Remover ID",
        "remove_title": "<b>REMOVER ID</b>\n━━━━━━━━━━━━━━━━━━━━",
        "remove_body": "Plano: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDias restantes: <b>{days_left}</b>\nEstorno pro seu saldo: <b>R$ {refund}</b>\n\nAo confirmar, os envios param na hora e o valor dos dias restantes pagos volta pro seu saldo.",
        "btn_remove_yes": "Sim, remover e estornar",
        "removed_receipt": "<b>ID removido</b>\n━━━━━━━━━━━━━━━━━━━━\nPlano: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDias restantes estornados: <b>{refund_days}</b>\nEstorno no saldo: <b>R$ {refund}</b>\nSaldo atual: <b>R$ {balance}</b>\n\nEsse ID não recebe mais likes automáticos.",
        "removed_by_owner_notice": "<b>Seu Auto Like foi removido</b>\n━━━━━━━━━━━━━━━━━━━━\nPlano: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDias restantes estornados: <b>{refund_days}</b>\nEstorno no seu saldo: <b>R$ {refund}</b>\nSaldo atual: <b>R$ {balance}</b>",
        "already_removed": "Esse ID já estava removido. Nenhum estorno novo foi feito.",
        "lbl_refund": "Estorno",
        "history_empty": "Nenhum envio registrado ainda. O primeiro envio aparece aqui depois de acontecer.",
        "lbl_before": "Antes",
        "lbl_sent": "Enviados",
        "lbl_after": "Depois",
        "lbl_stage1": "Primeira etapa",
        "lbl_stage2": "Segunda etapa",
        "lbl_total": "Total",
        "page_line": "Página {page} de {pages}",
        "account_title": "<b>MINHA CONTA</b>\n━━━━━━━━━━━━━━━━━━━━\nSaldo: <b>R$ {balance}</b>\nRevenda: <b>{reseller}</b>\nSeu ID do Telegram: <code>{telegram_id}</code>",
        "auto2220_unavailable": "<b>Auto Like 2220 temporariamente indisponível.</b>\n\nVolte em alguns minutos ou fale com o suporte. Nada foi cobrado.",
        "auto720_unavailable": "<b>Auto Like 720 temporariamente indisponível.</b>\n\nVolte em alguns minutos ou fale com o suporte. Nada foi cobrado.",
        "confirm_title": "<b>CONFIRMAR PLANO</b>",
        "confirm_2220_body": "Serviço: <b>Auto Like 2220</b>\nEntrega: <b>2.220 likes/dia às 13:01</b> (horário de Brasília)\nPeríodo: <b>{days} dias</b>\nValor/dia: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nSeu saldo: <b>R$ {balance}</b>",
        "confirm_720_body": "Serviço: <b>Auto Like 720</b>\nEntrega: <b>720 likes/dia às 13:01</b> (horário de Brasília)\nPeríodo: <b>{days} dias</b>\nValor/dia: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nSeu saldo: <b>R$ {balance}</b>",
        "missing_balance": "Saldo insuficiente para pagar com saldo: faltam <b>R$ {amount}</b>. Você pode adicionar saldo ou pagar o total no Pix.",
        "choose_period_title": "<b>ESCOLHER PERÍODO</b>\n━━━━━━━━━━━━━━━━━━━━\nDigite quantos dias você quer contratar.\nPode ser qualquer número entre <b>1 e 90</b>, por exemplo: <code>33</code> ou <code>46</code>.",
        "invalid_days": "Envie somente um número de <b>1 a 90</b>.",
        "orders_title": "<b>MEUS PEDIDOS</b>",
        "orders_empty": "<b>MEUS PEDIDOS</b>\n━━━━━━━━━━━━━━━━━━━━\nVocê ainda não tem pedidos.\n\nToque em <b>Comprar</b> no menu para fazer o primeiro.",
        "region_br_only": "Os envios de Auto Like funcionam somente para contas da região <b>BR</b> (Brasil) no momento.",
        "btn_back": "‹ Menu",
        "language_title": (
            "<b>IDIOMA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Escolha o idioma do menu:"
        ),
        "language_saved": "Idioma alterado para Português.",
        "menu_private_only": "O menu de compras funciona no privado do bot.",
        "cancelled": "Cancelado",
    },
    "es": {
        "balance": "Saldo: <b>R$ {balance}</b>",
        "reseller": "Reventa: <b>{status}</b>",
        "reseller_on": "activa",
        "reseller_off": "no activa",
        "btn_products": "Comprar",
        "products_title": "<b>COMPRAR</b>\n━━━━━━━━━━━━━━━━━━━━\nElige lo que quieres. El precio aparece en el botón y confirmas antes de pagar:",
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
                "btn_passe": "Pase Élite",
        "btn_reseller": "Reventa",
        "btn_balance": "Mi saldo",
        "btn_rent": "Alquilar bot",
        "btn_vip": "Adquirir VIP",
        "btn_giftcard": "Canjear Gift Card",
        "btn_more": "Regalos y Snickers",
        "btn_orders": "Mis pedidos",
        "btn_support": "Ayuda y soporte",
        "btn_language": "Idioma",
        "btn_autolike": "Auto Like",
        "btn_my_sends": "Mis envíos",
        "btn_add_balance": "Agregar saldo",
        "btn_account": "Mi cuenta",
        "btn_support_short": "Soporte",
        "btn_auto720": "Auto Like 720",
        "btn_auto2220": "Auto Like 2220",
        "btn_diamonds": "Diamantes e ítems",
        "btn_vip_short": "VIP",
        "btn_back_plain": "‹ Volver",
        "btn_home": "‹ Menú",
        "per_day": "/día",
        "btn_prev": "‹ Anterior",
        "btn_next": "Siguiente ›",
        "btn_choose_days_custom": "Elegir otro período",
        "btn_pay_pix": "Pagar con Pix",
        "btn_pay_balance": "Pagar con saldo",
        "btn_cancel": "Cancelar",
        "days_word": "días",
        "autolike_title": "<b>AUTO LIKE</b>\n━━━━━━━━━━━━━━━━━━━━\nLikes automáticos cada día en tu ID. Elige el plan (el precio aparece en el botón y confirmas antes de pagar):",
        "my_sends_title": "<b>MIS ENVÍOS</b>\n━━━━━━━━━━━━━━━━━━━━\nTus planes de Auto Like por ID. Toca un plan para ver el historial por día:",
        "my_sends_empty": "<b>MIS ENVÍOS</b>\n━━━━━━━━━━━━━━━━━━━━\nAún no tienes envíos de Auto Like.\n\nToca <b>Auto Like</b> para contratar el primer plan.",
        "lbl_nick": "Nick",
        "lbl_days_done": "Días hechos",
        "lbl_days_left": "restantes",
        "lbl_next_send": "Próximo envío",
        "lbl_status": "Estado",
        "status_active": "Activo",
        "status_completed": "Completado",
        "status_cancelled": "Cancelado",
        "btn_remove_id": "Quitar ID",
        "remove_title": "<b>QUITAR ID</b>\n━━━━━━━━━━━━━━━━━━━━",
        "remove_body": "Plan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDías restantes: <b>{days_left}</b>\nReembolso a tu saldo: <b>R$ {refund}</b>\n\nAl confirmar, los envíos paran al instante y el valor de los días restantes pagados vuelve a tu saldo.",
        "btn_remove_yes": "Sí, quitar y reembolsar",
        "removed_receipt": "<b>ID quitado</b>\n━━━━━━━━━━━━━━━━━━━━\nPlan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDías restantes reembolsados: <b>{refund_days}</b>\nReembolso en tu saldo: <b>R$ {refund}</b>\nSaldo actual: <b>R$ {balance}</b>\n\nEste ID ya no recibe likes automáticos.",
        "removed_by_owner_notice": "<b>Tu Auto Like fue quitado</b>\n━━━━━━━━━━━━━━━━━━━━\nPlan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDías restantes reembolsados: <b>{refund_days}</b>\nReembolso en tu saldo: <b>R$ {refund}</b>\nSaldo actual: <b>R$ {balance}</b>",
        "already_removed": "Este ID ya estaba quitado. No se hizo ningún reembolso nuevo.",
        "lbl_refund": "Reembolso",
        "history_empty": "Aún no hay envíos registrados. El primer envío aparece aquí después de ocurrir.",
        "lbl_before": "Antes",
        "lbl_sent": "Enviados",
        "lbl_after": "Después",
        "lbl_stage1": "Primera etapa",
        "lbl_stage2": "Segunda etapa",
        "lbl_total": "Total",
        "page_line": "Página {page} de {pages}",
        "account_title": "<b>MI CUENTA</b>\n━━━━━━━━━━━━━━━━━━━━\nSaldo: <b>R$ {balance}</b>\nReventa: <b>{reseller}</b>\nTu ID de Telegram: <code>{telegram_id}</code>",
        "auto2220_unavailable": "<b>Auto Like 2220 temporalmente no disponible.</b>\n\nVuelve en unos minutos o habla con soporte. No se cobró nada.",
        "auto720_unavailable": "<b>Auto Like 720 temporalmente no disponible.</b>\n\nVuelve en unos minutos o habla con soporte. No se cobró nada.",
        "confirm_title": "<b>CONFIRMAR PLAN</b>",
        "confirm_2220_body": "Servicio: <b>Auto Like 2220</b>\nEntrega: <b>2.220 likes/día a las 13:01</b> (hora de Brasilia)\nPeríodo: <b>{days} días</b>\nValor/día: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nTu saldo: <b>R$ {balance}</b>",
        "confirm_720_body": "Servicio: <b>Auto Like 720</b>\nEntrega: <b>720 likes/día a las 13:01</b> (hora de Brasilia)\nPeríodo: <b>{days} días</b>\nValor/día: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nTu saldo: <b>R$ {balance}</b>",
        "missing_balance": "Saldo insuficiente para pagar con saldo: faltan <b>R$ {amount}</b>. Puedes agregar saldo o pagar el total con Pix.",
        "choose_period_title": "<b>ELEGIR PERÍODO</b>\n━━━━━━━━━━━━━━━━━━━━\nEscribe cuántos días quieres contratar.\nPuede ser cualquier número entre <b>1 y 90</b>, por ejemplo: <code>33</code> o <code>46</code>.",
        "invalid_days": "Envía solo un número de <b>1 a 90</b>.",
        "orders_title": "<b>MIS PEDIDOS</b>",
        "orders_empty": "<b>MIS PEDIDOS</b>\n━━━━━━━━━━━━━━━━━━━━\nAún no tienes pedidos.\n\nToca <b>Comprar</b> en el menú para hacer el primero.",
        "region_br_only": "Los envíos de Auto Like funcionan solo para cuentas de la región <b>BR</b> (Brasil) por el momento.",
        "btn_back": "‹ Menú",
        "language_title": (
            "<b>IDIOMA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Elige el idioma del menú:"
        ),
        "language_saved": "Idioma cambiado a Español.",
        "menu_private_only": "El menú de compras funciona en el chat privado del bot.",
        "cancelled": "Cancelado",
    },
    "en": {
        "balance": "Balance: <b>R$ {balance}</b>",
        "reseller": "Reseller: <b>{status}</b>",
        "reseller_on": "active",
        "reseller_off": "not active",
        "btn_products": "Buy",
        "products_title": "<b>BUY</b>\n━━━━━━━━━━━━━━━━━━━━\nChoose what you want. The price is on the button and you confirm before paying:",
        "btn_auto220": "Auto Like 220",
        "btn_auto500": "Auto Like 500",
                "btn_passe": "Elite Pass",
        "btn_reseller": "Reseller",
        "btn_balance": "My balance",
        "btn_rent": "Rent bot",
        "btn_vip": "Get VIP",
        "btn_giftcard": "Redeem Gift Card",
        "btn_more": "Gifts & Snickers",
        "btn_orders": "My orders",
        "btn_support": "Help & support",
        "btn_language": "Language",
        "btn_autolike": "Auto Like",
        "btn_my_sends": "My sends",
        "btn_add_balance": "Add balance",
        "btn_account": "My account",
        "btn_support_short": "Support",
        "btn_auto720": "Auto Like 720",
        "btn_auto2220": "Auto Like 2220",
        "btn_diamonds": "Diamonds & items",
        "btn_vip_short": "VIP",
        "btn_back_plain": "‹ Back",
        "btn_home": "‹ Menu",
        "per_day": "/day",
        "btn_prev": "‹ Previous",
        "btn_next": "Next ›",
        "btn_choose_days_custom": "Choose another period",
        "btn_pay_pix": "Pay with Pix",
        "btn_pay_balance": "Pay with balance",
        "btn_cancel": "Cancel",
        "days_word": "days",
        "autolike_title": "<b>AUTO LIKE</b>\n━━━━━━━━━━━━━━━━━━━━\nAutomatic likes every day on your ID. Choose a plan (the price is on the button and you confirm before paying):",
        "my_sends_title": "<b>MY SENDS</b>\n━━━━━━━━━━━━━━━━━━━━\nYour Auto Like plans by ID. Tap a plan to see the daily history:",
        "my_sends_empty": "<b>MY SENDS</b>\n━━━━━━━━━━━━━━━━━━━━\nYou don't have any Auto Like sends yet.\n\nTap <b>Auto Like</b> to get your first plan.",
        "lbl_nick": "Nick",
        "lbl_days_done": "Days done",
        "lbl_days_left": "left",
        "lbl_next_send": "Next send",
        "lbl_status": "Status",
        "status_active": "Active",
        "status_completed": "Completed",
        "status_cancelled": "Cancelled",
        "btn_remove_id": "Remove ID",
        "remove_title": "<b>REMOVE ID</b>\n━━━━━━━━━━━━━━━━━━━━",
        "remove_body": "Plan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nDays left: <b>{days_left}</b>\nRefund to your balance: <b>R$ {refund}</b>\n\nWhen you confirm, sends stop right away and the paid remaining days go back to your balance.",
        "btn_remove_yes": "Yes, remove and refund",
        "removed_receipt": "<b>ID removed</b>\n━━━━━━━━━━━━━━━━━━━━\nPlan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nRemaining days refunded: <b>{refund_days}</b>\nRefund to your balance: <b>R$ {refund}</b>\nCurrent balance: <b>R$ {balance}</b>\n\nThis ID no longer receives automatic likes.",
        "removed_by_owner_notice": "<b>Your Auto Like was removed</b>\n━━━━━━━━━━━━━━━━━━━━\nPlan: <b>{plan}</b>{nick_line}\nID: <code>{game_id}</code>\nRemaining days refunded: <b>{refund_days}</b>\nRefund to your balance: <b>R$ {refund}</b>\nCurrent balance: <b>R$ {balance}</b>",
        "already_removed": "This ID was already removed. No new refund was made.",
        "lbl_refund": "Refund",
        "history_empty": "No sends recorded yet. The first send shows up here after it happens.",
        "lbl_before": "Before",
        "lbl_sent": "Sent",
        "lbl_after": "After",
        "lbl_stage1": "First stage",
        "lbl_stage2": "Second stage",
        "lbl_total": "Total",
        "page_line": "Page {page} of {pages}",
        "account_title": "<b>MY ACCOUNT</b>\n━━━━━━━━━━━━━━━━━━━━\nBalance: <b>R$ {balance}</b>\nReseller: <b>{reseller}</b>\nYour Telegram ID: <code>{telegram_id}</code>",
        "auto2220_unavailable": "<b>Auto Like 2220 is temporarily unavailable.</b>\n\nCome back in a few minutes or contact support. Nothing was charged.",
        "auto720_unavailable": "<b>Auto Like 720 is temporarily unavailable.</b>\n\nCome back in a few minutes or contact support. Nothing was charged.",
        "confirm_title": "<b>CONFIRM PLAN</b>",
        "confirm_2220_body": "Service: <b>Auto Like 2220</b>\nDelivery: <b>2,220 likes/day at 13:01</b> (Brasília time)\nPeriod: <b>{days} days</b>\nPrice/day: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nYour balance: <b>R$ {balance}</b>",
        "confirm_720_body": "Service: <b>Auto Like 720</b>\nDelivery: <b>720 likes/day at 13:01</b> (Brasília time)\nPeriod: <b>{days} days</b>\nPrice/day: <b>R$ {unit}</b>\nTotal: <b>R$ {total}</b>\nYour balance: <b>R$ {balance}</b>",
        "missing_balance": "Not enough balance to pay with balance: you need <b>R$ {amount}</b> more. You can add balance or pay the full amount with Pix.",
        "choose_period_title": "<b>CHOOSE PERIOD</b>\n━━━━━━━━━━━━━━━━━━━━\nType how many days you want.\nAny number between <b>1 and 90</b>, for example: <code>33</code> or <code>46</code>.",
        "invalid_days": "Send only a number from <b>1 to 90</b>.",
        "orders_title": "<b>MY ORDERS</b>",
        "orders_empty": "<b>MY ORDERS</b>\n━━━━━━━━━━━━━━━━━━━━\nYou don't have any orders yet.\n\nTap <b>Buy</b> in the menu to place your first one.",
        "region_br_only": "Auto Like sends currently work only for <b>BR</b> (Brazil) region accounts.",
        "btn_back": "‹ Menu",
        "language_title": (
            "<b>LANGUAGE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Choose the menu language:"
        ),
        "language_saved": "Language changed to English.",
        "menu_private_only": "The shopping menu works in the bot's private chat.",
        "cancelled": "Cancelled",
    },
}


def normalize_lang(code: str | None) -> str:
    """Converte 'pt-br', 'es-419', 'en-US' etc. para pt/es/en."""
    base = (code or "").strip().lower().replace("_", "-").split("-", 1)[0]
    return base if base in LANGUAGES else DEFAULT_LANG


def t(lang: str, key: str, **kwargs) -> str:
    value = STRINGS.get(lang, STRINGS[DEFAULT_LANG]).get(key)
    if value is None:
        value = STRINGS[DEFAULT_LANG][key]
    return value.format(**kwargs) if kwargs else value


async def user_lang(db, user) -> str:
    """Idioma escolhido pelo usuário; sem escolha, segue o idioma do Telegram."""
    if user is None:
        return DEFAULT_LANG
    saved = await db.get_user_language(user.id)
    if saved in LANGUAGES:
        return saved
    return normalize_lang(getattr(user, "language_code", None))


async def welcome_text(
    db, shop_name: str, user_id: int, lang: str, name: str = ""
) -> str:
    """Tela inicial do cliente: nome, saldo e revenda, no idioma dele."""
    import html as _html

    balance_cents = await db.get_balance_cents(user_id)
    reseller = await db.is_reseller(user_id)
    status = t(lang, "reseller_on") if reseller else t(lang, "reseller_off")
    safe_name = _html.escape((name or "").strip()) or {
        "pt": "jogador",
        "es": "jugador",
        "en": "player",
    }.get(lang, "jogador")
    return (
        WELCOME.get(lang, WELCOME[DEFAULT_LANG]).format(
            shop_name=shop_name, name=safe_name
        )
        + "\n\n"
        + t(lang, "balance", balance=format_price(balance_cents / 100))
        + " · "
        + t(lang, "reseller", status=status)
    )
