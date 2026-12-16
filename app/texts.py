"""Textos das mensagens do bot (centralizados para fácil edição)."""

WELCOME = (
    "<b>{shop_name}</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Olá, <b>{name}</b>! Serviços automáticos para Free Fire.\n"
    "\n"
    "<b>Comprar</b> — likes, passe, diamantes e itens\n"
    "<b>Auto Like</b> — 220, 500, 720 ou 2.220 likes por dia\n"
    "<b>Meus envios</b> — seus planos e o histórico por dia\n"
    "<b>Adicionar saldo</b> — recarregar via Pix\n"
    "<b>Minha conta</b> — saldo, revenda e gift card\n"
    "<b>Meus pedidos</b> — acompanhar suas compras\n"
    "<b>Suporte</b> — ajuda e falar com a equipe\n"
    "\n"
    "Toque em uma opção abaixo:"
)

STORE_HEADER = (
    "<b>LOJA</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Escolha o serviço que deseja comprar:"
)

AUTOLIKE_STORE = (
    "<b>AUTO LIKE 500/1000</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Receba aproximadamente <b>aproximadamente 500 a 1.000 likes por dia</b> "
    "na sua conta do Free Fire.\n\n"
    "1 envio automático por dia\n"
    "Ativação após o pagamento\n"
    "ID solicitado depois do PIX\n"
    "Primeiro envio inicia após ativação\n\n"
    "<b>Escolha seu plano:</b>"
)

MENU_HINT = "Selecione uma opção no menu"

ASK_LIKE_ID = (
    "<b>Enviar Likes</b>\n\n"
    "Envie o <b>ID</b> da conta de Free Fire que vai receber os likes.\n"
    "<i>Apenas números (5 a 20 dígitos).</i>"
)

LIKE_PRIVATE_BLOCKED = (
    "<b>Envio de likes só funciona em grupos!</b>\n\n"
    "Entre no nosso grupo e use o comando:\n"
    "<code>/like SEU_ID</code>\n\n"
    "Por aqui (privado) você tem a <b>Loja</b>, consultas e seus pedidos. "
)

ASK_INFO_ID = (
    "<b>Consultar Jogador</b>\n\n"
    "Envie o <b>ID</b> da conta de Free Fire que deseja consultar.\n"
    "<i>Apenas números.</i>"
)

INVALID_ID = (
    "ID inválido. Envie apenas números (5 a 20 dígitos).\n"
    "Tente novamente ou toque em <b>Cancelar</b>."
)

PRODUCT_DETAIL = (
    "<b>{title}</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "{description}\n\n"
    "Valor: <b>R$ {price}</b>\n"
    "Estoque: <b>{stock}</b>\n\n"
    "Envie o <b>ID</b> da sua conta de Free Fire para continuar.\n"
    "<i>Apenas números (5 a 20 dígitos).</i>"
)

OUT_OF_STOCK = (
    "<b>Produto esgotado no momento.</b>\n\n"
    "Volte mais tarde ou fale com o suporte."
)

CONFIRM_PURCHASE = (
    "<b>Confirme seu pedido</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Produto: <b>{title}</b>\n"
    "ID: <code>{game_id}</code>\n"
    "{nick_line}"
    "Valor: <b>R$ {price}</b>\n\n"
    "Está tudo certo?"
)

PIX_MESSAGE = (
    "<b>PIX gerado com sucesso!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "{title}\n"
    "ID: <code>{game_id}</code>\n"
    "Valor: <b>R$ {price}</b>\n\n"
    "1. Copie o código PIX abaixo\n"
    "2. Pague no app do seu banco\n"
    "3. A entrega é <b>automática</b> \n\n"
    "<code>{qr_code}</code>\n\n"
    "<i>Aguardando pagamento... você será avisado assim que cair.</i>"
)

PAYMENT_APPROVED = "<b>Pagamento aprovado!</b> Preparando sua entrega..."

DELIVERY_SUCCESS_PASSE = (
    "<b>Passe Booyah entregue!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "ID: <code>{game_id}</code>\n"
    "{detail}\n\n"
    "Obrigado pela compra! "
)

DELIVERY_SUCCESS_AUTOLIKE = (
    "<b>Auto-Like ativado!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "ID: <code>{game_id}</code>\n"
    "Likes automáticos por <b>{days} dias</b>.\n"
    "{detail}\n\n"
    "Obrigado pela compra! "
)

DELIVERY_FAILED = (
    "<b>Pagamento confirmado, mas a entrega automática falhou.</b>\n\n"
    "ID: <code>{game_id}</code>\n"
    "Pedido: <code>#{order_id}</code>\n\n"
    "Não se preocupe — nossa equipe foi notificada e vai resolver. "
    "Guarde o número do pedido."
)

LIKE_SUCCESS = (
    "<b>LIKES ENVIADOS</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Jogador: <b>{nick}</b>\n"
    "ID: <code>{game_id}</code>\n"
    "Região: <b>{region}</b>\n\n"
    "Likes antes: <b>{antes}</b>\n"
    "Likes agora: <b>{depois}</b>\n"
    "Enviados: <b>+{enviadas}</b>\n"
    "Tempo: <b>{tempo}s</b>\n\n"
    "Likes confirmados com sucesso."
)

LIKE_ALREADY = (
    "<b>Este jogador não pode receber mais likes no momento.</b>\n\n"
    "ID: <code>{game_id}</code>\n"
    "O perfil atingiu o limite atual. Tente novamente após o próximo reset.\n{cooldown}"
)

LIKE_NOT_FOUND = "Jogador não encontrado. Verifique o ID e tente novamente."

GENERIC_ERROR = (
    "Ocorreu um erro ao processar. Tente novamente em instantes.\n"
    "Se persistir, fale com o suporte."
)

CANCELLED = "Operação cancelada. Use /start para voltar ao menu."


PREMIUM_AUTOLIKE_CONFIRM = (
    "<b>Auto Like 500</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Média diária: <b>aproximadamente 500 a 1.000 likes</b>\n"
    "Duração: <b>{days} dias</b>\n"
    "Valor: <b>R$ {price}</b>\n\n"
    "Após o pagamento:\n"
    "1. você envia seu ID\n"
    "2. o plano é ativado\n"
    "3. os likes começam automaticamente\n\n"
    "Deseja continuar?"
)

PREMIUM_AUTOLIKE_PIX = (
    "<b>PIX gerado com sucesso!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "{title}\n"
    "Plano: <b>{days} dias</b>\n"
    "Valor: <b>R$ {price}</b>\n\n"
    "1. Faça o pagamento pelo PIX abaixo\n"
    "2. A confirmação é automática\n"
    "3. Depois do pagamento eu vou pedir o seu ID\n\n"
    "<code>{qr_code}</code>\n\n"
    "<i>Aguardando confirmação do pagamento...</i>"
)

PREMIUM_AUTOLIKE_ASK_ID = (
    "<b>Pagamento confirmado!</b>\n\n"
    "Seu plano de Auto-Like Premium está liberado.\n"
    "Agora envie somente o <b>ID</b> da conta que vai receber os likes.\n\n"
    "Assim que eu receber o ID, o primeiro envio entra na fila automaticamente."
)

PREMIUM_AUTOLIKE_ACTIVATED = (
    "<b>Auto-Like Premium ativado!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "ID: <code>{game_id}</code>\n"
    "Plano: <b>{days} dias</b>\n"
    "Frequência: <b>1 envio por dia</b>\n\n"
    "O primeiro envio será processado em instantes."
)


LIKE2_SINGLE_CONFIRM = (
    "<b>Like2 • Envio único</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "1 envio pago\n"
    "Valor: <b>R$ {price}</b>\n\n"
    "Após o PIX ser confirmado, eu vou pedir o <b>ID</b> da conta.\n"
    "Depois disso, o envio é feito automaticamente.\n\n"
    "Deseja continuar?"
)

LIKE2_SINGLE_PIX = (
    "<b>PIX gerado com sucesso!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Like2 • Envio único\n"
    "Valor: <b>R$ {price}</b>\n\n"
    "1. Faça o pagamento pelo PIX abaixo\n"
    "2. A confirmação é automática\n"
    "3. Depois do pagamento eu vou pedir o seu ID\n\n"
    "<code>{qr_code}</code>\n\n"
    "<i>Aguardando confirmação do pagamento...</i>"
)

LIKE2_SINGLE_ASK_ID = (
    "<b>Pagamento confirmado!</b>\n\n"
    "Seu envio Like2 está liberado.\n"
    "Agora envie somente o <b>ID</b> da conta que vai receber os likes."
)


WELCOME_ES = (
    "<b>{shop_name}</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "¡Hola, <b>{name}</b>! Servicios automáticos para Free Fire.\n"
    "\n"
    "<b>Comprar</b> — likes, pase, diamantes e ítems\n"
    "<b>Auto Like</b> — 220, 500, 720 o 2.220 likes por día\n"
    "<b>Mis envíos</b> — tus planes y el historial por día\n"
    "<b>Agregar saldo</b> — recargar vía Pix\n"
    "<b>Mi cuenta</b> — saldo, reventa y gift card\n"
    "<b>Mis pedidos</b> — seguir tus compras\n"
    "<b>Soporte</b> — ayuda y hablar con el equipo\n"
    "\n"
    "Toca una opción abajo:"
)

WELCOME_EN = (
    "<b>{shop_name}</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Hi, <b>{name}</b>! Automatic services for Free Fire.\n"
    "\n"
    "<b>Buy</b> — likes, pass, diamonds and items\n"
    "<b>Auto Like</b> — 220, 500, 720 or 2,220 likes per day\n"
    "<b>My sends</b> — your plans and daily history\n"
    "<b>Add balance</b> — top up via Pix\n"
    "<b>My account</b> — balance, reseller and gift card\n"
    "<b>My orders</b> — track your purchases\n"
    "<b>Support</b> — help and talk to the team\n"
    "\n"
    "Tap an option below:"
)
