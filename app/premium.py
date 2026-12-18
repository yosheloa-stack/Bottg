"""Visual Premium do Bottg (ordem Yosh 17/12 20:00).

Emoji animado (custom emoji) em texto e botão, divisórias bonitas e
ícone SEMPRE igual ao produto/função — ícone trocado não entra (correção
Yosh 17/12 19:40 no Hub). IDs COLORIDOS animados (pack Topics Apple-style + afins, desenho
conferido no catálogo por tag/cor) — outline branco/adaptive NÃO entra
(Yosh 17/12 20:24: "isso aqui é emoji?"). Mesma família no Hub.

Quem assina Premium é o DONO do bot. Se o Telegram recusar custom emoji
(dono sem Premium/ID inválido), o middleware de saída reenvia sem premium
com emoji comum — fluxo nunca quebra. Desligar: BOTTg_PREMIUM_VISUAL=0.
Trocar ID: BOTTG_PREMIUM_EMOJIS JSON {"likes":"123..."}.
"""
from __future__ import annotations

import json
import os
import re

# chave -> (emoji comum fallback, custom_emoji_id validado)
ICONES: dict[str, tuple[str, str]] = {
    "likes": ("❤️", "5312138559556164615"),  # coração vermelho Topics colorido animado
    "conta": ("🪪", "5418115271267197333"),  # cartão ID Topics colorido animado
    "verificar": ("🔎", "5309965701241379366"),  # lupa Topics colorido animado
    "carteira": ("💰", "5350452584119279096"),  # saco dinheiro Topics colorido animado
    "presente": ("🎁", "5449800250032143374"),  # presente vermelho colorido animado
    "historico": ("⏰", "6323499406670693735"),  # despertador vermelho Twemoji colorido animado
    "chave": ("🔑", "5278573677900752088"),  # chave dourada colorido animado
    "ajuda": ("❓", "5377316857231450742"),  # ? vermelho Topics colorido animado
    "dono": ("👑", "5357107601584693888"),  # coroa Topics colorido animado
    "enviar": ("✈️", "5348436127038579546"),  # avião Topics colorido animado
    "autolike": ("🔄", "5017470156276761427"),  # sync azul Various Animations colorido animado
    "raio": ("⚡️", "5312016608254762256"),  # raio Topics colorido animado
    "robo": ("🤖", "5309832892262654231"),  # robô Topics colorido animado
    "menu": ("🏠", "5312486108309757006"),  # casa Topics colorido animado
    "globo": ("🌐", "5447410659077661506"),  # globo News glossy colorido animado
    "livro": ("📚", "5350481781306958339"),  # livros Topics colorido animado
}

# Letras do titulo (Yosh 17/12 20:30 "pra letras nao tem?"): pack
# ABC Emoji, letras latinas bold arredondadas em gradiente azul animado
# (legivel, mesma cor do botao principal). Fallback da tag e o emoji do
# pack (🔤, exigencia Bot API); sem_premium_texto devolve a LETRA.
LETRAS: dict[str, str] = {
    "A": "5226734466315067436",
    "B": "5330453760395191684",
    "C": "5330523098347218561",
    "D": "5361630910816984823",
    "E": "5332587336939084375",
    "F": "5330369145244491360",
    "G": "5361861335812416268",
    "H": "5330133162561380231",
    "I": "5381808177547321132",
    "J": "5330383228442258084",
    "K": "5330026574357996347",
    "L": "5332396623211274002",
    "M": "5332321341024508571",
    "N": "5359736027080565026",
    "O": "5361583176550457135",
    "P": "5361909160273255840",
    "Q": "5361948540828393629",
    "R": "5332514996804918116",
    "S": "5332807088940785741",
    "T": "5332558333024934589",
    "U": "5330069773139059849",
    "V": "5395613572531232916",
    "W": "5332308237079288987",
    "X": "5332575697577714724",
    "Y": "5332648110726323166",
    "Z": "5330309934825351007",
}
_LETRA_POR_ID = {v: k for k, v in LETRAS.items()}

DIVISORIA = "━" * 20
BRILHO = ("✨", "4999015678238262018")  # sparkles Various Animations

# Sonda do boot: True = Telegram reconheceu Premium do dono NESTE bot
# (custom emoji volta na entidade); False = apagou em silêncio, então
# texto/botão saem com emoji comum VISÍVEL igual à função — nunca sem
# emoji (correção Yosh 17/12 20:05). None = sonda ainda não rodou.
_dono_reconhecido: bool | None = None


def dono_reconhecido() -> bool | None:
    return _dono_reconhecido


def definir_dono_reconhecido(valor: bool | None) -> None:
    global _dono_reconhecido
    _dono_reconhecido = valor


def ligado() -> bool:
    return os.environ.get("BOTTG_PREMIUM_VISUAL", "1") != "0"


def _overrides() -> dict:
    try:
        data = json.loads(os.environ.get("BOTTG_PREMIUM_EMOJIS") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def icone(chave: str) -> tuple[str, str] | None:
    base = ICONES.get(chave)
    if not base:
        return None
    emoji, padrao = base
    cid = str(_overrides().get(chave) or padrao)
    return emoji, cid if cid.isdigit() and len(cid) >= 10 else ""


def emoji_premium(chave: str) -> str:
    """Custom emoji animado pro texto; desligado/sem ID = emoji comum."""
    ic = icone(chave)
    if not ic:
        return ""
    emoji, cid = ic
    if ligado() and cid and _dono_reconhecido is not False:
        return f'<tg-emoji emoji-id="{cid}">{emoji}</tg-emoji>'
    return emoji


def titulo_letras(texto: str) -> str:
    """Nome do bot em letras animadas coloridas (so titulo curto).

    Desligado/dono nao reconhecido = nome comum legivel. Caractere fora
    A-Z sai comum. Titulo longo nao vira letra (quebra linha/feio)."""
    limpo = (texto or "").strip()
    if not limpo or len(limpo) > 16 or not ligado() or _dono_reconhecido is False:
        return f"<b>{limpo}</b>" if limpo else ""
    saida = []
    for ch in limpo.upper():
        cid = LETRAS.get(ch)
        saida.append(f'<tg-emoji emoji-id="{cid}">🔤</tg-emoji>' if cid else ch)
    return "".join(saida)


def divisoria(chave: str = "likes") -> str:
    """Traço com sparkles (Various Animations) + ícone do assunto."""
    if ligado() and _dono_reconhecido is not False:
        brilho = f'<tg-emoji emoji-id="{BRILHO[1]}">{BRILHO[0]}</tg-emoji>'
    else:
        brilho = BRILHO[0]
    return f"{'━' * 7} {brilho} {emoji_premium(chave)} {brilho} {'━' * 7}"


# --------------------------------------------------------------- botões
# Cor: principal azul, confirmar verde, cancelar vermelho, resto escuro
# (sem style). Label curta: nada truncando no botão (Yosh 17/12).
_LABEL_CURTA = {
    "adicionar saldo": "Recarregar", "añadir saldo": "Recargar",
    "add balance": "Top up", "minha conta": "Conta", "mi cuenta": "Cuenta",
    "my account": "Account", "meus pedidos": "Pedidos",
    "mis pedidos": "Pedidos", "my orders": "Orders",
    "meus envios": "Envios", "mis envíos": "Envíos", "my sends": "Sends",
    "confirmar compra": "Confirmar", "painel do dono": "Dono",
    "como funciona": "Ajuda", "verificar contas": "Verificar",
}


def label_curta(texto: str) -> str:
    limpo = re.sub(r"<[^>]+>", "", texto or "").strip()
    return _LABEL_CURTA.get(limpo.lower(), texto)


def estilo_botao(texto: str, callback: str | None = None,
                 principal: bool = False) -> str | None:
    t = re.sub(r"<[^>]+>", "", texto or "").strip().lower()
    cb = (callback or "").lower()
    if re.match(r"(cancelar|cancel|excluir|remover|apagar|❌)", t) or "cancel" in cb:
        return "danger"
    if re.match(r"(confirmar|confirm|sim|yes|sí|pagar|ativar|✅)", t) or ":conf" in cb:
        return "success"
    return "primary" if principal else None

# callback -> ícone (função exata do botão)
_POR_CALLBACK: list[tuple[str, str]] = [
    ("shop:auto2220", "raio"),
    ("shop:auto", "autolike"),
    ("menu:autolike", "autolike"),
    ("menu:my_sends", "enviar"),
    ("menu:send", "enviar"),
    ("menu:products", "presente"),
    ("shop:balance", "carteira"),
    ("topup:", "carteira"),
    ("paypix:", "carteira"),
    ("paybnc:", "carteira"),
    ("paybal:", "carteira"),
    ("check:", "verificar"),
    ("usdtchk:", "verificar"),
    ("shop:giftcard", "presente"),
    ("xs:gift", "presente"),
    ("xs:gifts", "presente"),
    ("kp:presentes", "presente"),
    ("kp:itens", "presente"),
    ("kp:msg:", "presente"),
    ("menu:account", "conta"),
    ("menu:orders", "historico"),
    ("menu:support", "ajuda"),
    ("support:", "ajuda"),
    ("menu:lang", "globo"),
    ("lang:", "globo"),
    ("shop:vip", "chave"),
    ("shop:rent", "robo"),
    ("shop:reseller", "conta"),
    ("kp:search", "verificar"),
    ("kp:refresh", "autolike"),
    ("kp:confirm", "enviar"),
    ("kp:dest:id", "conta"),
    ("kp:dest:token", "chave"),
    ("alinfo:", "verificar"),
    ("alrm:", "conta"),
    ("ad:send", "enviar"),
    ("own:", "dono"),
    ("bnc:", "carteira"),
    ("nav:v2:home", "menu"),
    ("menu:home", "menu"),
    ("cancel", "menu"),
]

# texto do botão (pt/es/en) -> ícone; só palavra que diz a função
_POR_TEXTO: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(2220|2\.220)\b"), "raio"),
    (re.compile(r"auto ?like|autolike", re.I), "autolike"),
    (re.compile(r"\blikes?\b|curtidas|me gusta", re.I), "likes"),
    (re.compile(r"saldo|balance|recarreg|adicionar|añadir|pix|binance|usdt|pagar|pagamento|pago", re.I), "carteira"),
    (re.compile(r"gift|presente|regalo|snickers", re.I), "presente"),
    (re.compile(r"hist[oó]rico|pedidos|orders|envios|enviados", re.I), "historico"),
    (re.compile(r"api ?key|chave|clave|token|vip|acesso|acceso", re.I), "chave"),
    (re.compile(r"suporte|soporte|support|ajuda|ayuda|help|como funciona", re.I), "ajuda"),
    (re.compile(r"conta|cuenta|account|perfil|cliente|revend", re.I), "conta"),
    (re.compile(r"verificar|buscar|consultar|conferir|check", re.I), "verificar"),
    (re.compile(r"enviar|send|entregar|confirmar|confirm", re.I), "enviar"),
    (re.compile(r"alugar|rent|bot\b|rob[oô]", re.I), "robo"),
    (re.compile(r"idioma|language|lenguaje|regi[aã]o|región|region", re.I), "globo"),
    (re.compile(r"relat[oó]rio|report|document|docs", re.I), "livro"),
    (re.compile(r"painel|panel|config|dono|owner|admin", re.I), "dono"),
    (re.compile(r"voltar|menu|in[ií]cio|home|atr[aá]s|back|cancelar|cancel", re.I), "menu"),
    (re.compile(r"comprar|buy|loja|tienda|shop|produtos|productos|products", re.I), "presente"),
]


def chave_botao(texto: str, callback: str | None, url: str | None = None) -> str | None:
    cb = callback or ""
    for prefixo, chave in _POR_CALLBACK:
        if cb.startswith(prefixo):
            return chave
    if url:
        return "globo"
    limpo = re.sub(r"<[^>]+>", "", texto or "")
    for padrao, chave in _POR_TEXTO:
        if padrao.search(limpo):
            return chave
    return None


# ---------------------------------------------------------------- texto
# Rótulo no começo da linha -> ícone daquela informação (pt/es/en)
_ROTULOS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^(NAME|NOME|NICK|CLIENTE|CLIENT|USU[AÁ]RIO|CONTA)\b", re.I), "conta"),
    (re.compile(r"^(ID|SERVER|SERVIDOR|REGI[AÃ]O|REGION|REGIÓN)\b", re.I), "conta"),
    (re.compile(r"^(LIKES|CURTIDAS|BEFORE|CURRENT|ANTES|DEPOIS|AGORA|ENVIADOS|TOTAL SENT|GROWTH)\b", re.I), "likes"),
    (re.compile(r"^(PLAN|PLANO|PRODUTO|PRODUCT|QUANTIDADE|PER SEND|FREQUENCY|FREQU[EÊ]NCIA)\b", re.I), "autolike"),
    (re.compile(r"^(TOTAL DAYS|DIAS|DAYS|D[IÍ]AS|PROGRESS|PROGRESSO|TIME|HOR[AÁ]RIO|FIRST SEND|PRIMEIRO ENVIO|NEXT|PR[OÓ]XIMO|VALIDADE|VENCE)\b", re.I), "historico"),
    (re.compile(r"^(VALOR|VALUE|TOTAL|SALDO|BALANCE|PAGAMENTO|PAYMENT|RECEBIDO|PRE[ÇC]O|PRICE)\b", re.I), "carteira"),
    (re.compile(r"^(STATUS|PEDIDO|ORDER|LEVEL|N[IÍ]VEL|NIVEL)\b", re.I), "verificar"),
    (re.compile(r"^(SPEED|VELOCIDADE)\b", re.I), "raio"),
    (re.compile(r"^(COMPRAR|LOJA|TIENDA|SHOP)\b", re.I), "presente"),
    (re.compile(r"^(AUTO ?LIKE)\b", re.I), "autolike"),
    (re.compile(r"^(MEUS ENVIOS|MIS ENVÍOS|MY SENDS|ENVIAR)\b", re.I), "enviar"),
    (re.compile(r"^(ADICIONAR SALDO|AÑADIR SALDO|ADD BALANCE)\b", re.I), "carteira"),
    (re.compile(r"^(MINHA CONTA|MI CUENTA|MY ACCOUNT|JOGADOR|JUGADOR|PLAYER)\b", re.I), "conta"),
    (re.compile(r"^(MEUS PEDIDOS|MIS PEDIDOS|MY ORDERS)\b", re.I), "historico"),
    (re.compile(r"^(SUPORTE|SOPORTE|SUPPORT)\b", re.I), "ajuda"),
]

_TITULOS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"2220|2\.220"), "raio"),
    (re.compile(r"auto ?like|autolike", re.I), "autolike"),
    (re.compile(r"likes?|curtidas", re.I), "likes"),
    (re.compile(r"gift|presente|regalo|loja|tienda|shop|comprar", re.I), "presente"),
    (re.compile(r"pix|binance|pagamento|payment|saldo|balance|compra|purchase|pedido|order", re.I), "carteira"),
    (re.compile(r"cadastro|registered|ativado|activated|conta|account|perfil", re.I), "conta"),
    (re.compile(r"relat[oó]rio|report", re.I), "livro"),
    (re.compile(r"suporte|support|ajuda|help", re.I), "ajuda"),
    (re.compile(r"vip|acesso|access|chave|key", re.I), "chave"),
    (re.compile(r"aviso|an[uú]ncio|announcement|novidade", re.I), "enviar"),
]

_TAG = re.compile(r"<[^>]+>")


def _sem_tags(s: str) -> str:
    return _TAG.sub("", s).strip()


def decorar_texto(texto: str) -> str:
    """Ícone animado no título/rótulos + divisória bonita.

    Não mexe em código Pix/token (linha dentro de <code> longa), não
    duplica ícone e não estoura legenda: texto longo só ganha ícones
    nos rótulos, sem divisória nova.
    """
    if not texto or "<tg-emoji" in texto or len(texto) > 900:
        return texto
    linhas = texto.split("\n")
    titulo_chave = None
    for linha in linhas[:3]:
        limpo = _sem_tags(linha)
        if not limpo or set(limpo) <= set("━─—-=_ "):
            continue
        for padrao, chave in _TITULOS:
            if padrao.search(limpo):
                titulo_chave = chave
                break
        break

    saida: list[str] = []
    titulo_decorado = False
    visto_primeira = False
    for i, linha in enumerate(linhas):
        limpo = _sem_tags(linha)
        # Divisória existente vira traço com ícone do assunto no meio.
        if limpo and set(limpo) <= set("━─—-=_ ") and len(limpo) >= 8:
            saida.append(divisoria(titulo_chave or "likes"))
            continue
        # Rótulo conhecido ganha o ícone da informação.
        if limpo and visto_primeira:
            for padrao, chave in _ROTULOS:
                if padrao.match(limpo):
                    saida.append(f"{emoji_premium(chave)} {linha.lstrip()}")
                    break
            else:
                saida.append(linha)
        else:
            saida.append(linha)
        # Título (1ª linha com texto) ganha ícone + divisória embaixo,
        # se ainda não houver divisória logo depois.
        if limpo and not visto_primeira:
            visto_primeira = True
            primeira = True
        else:
            primeira = False
        if primeira and limpo.lower() == "aurora system":
            saida[-1] = titulo_letras(limpo)
        if (
            primeira
            and not titulo_decorado
            and limpo
            and titulo_chave
            and len(texto) <= 700
            and len(linhas) > 2
        ):
            titulo_decorado = True
            saida[-1] = f"{emoji_premium(titulo_chave)} {saida[-1].lstrip()}"
            proxima = _sem_tags(linhas[i + 1]) if i + 1 < len(linhas) else ""
            if not (proxima and set(proxima) <= set("━─—-=_ ")):
                saida.append(divisoria(titulo_chave))
    return "\n".join(saida)


def sem_premium_texto(texto: str) -> str:
    """Fallback: tg-emoji vira o emoji comum; letra vira a letra."""
    def _troca(m):
        return _LETRA_POR_ID.get(m.group(1), m.group(2))
    return re.sub(r'<tg-emoji emoji-id="(\d+)">(.*?)</tg-emoji>', _troca, texto or "")


def tem_premium(texto: str | None, markup=None) -> bool:
    if texto and "<tg-emoji" in texto:
        return True
    rows = getattr(markup, "inline_keyboard", None) or []
    return any(
        getattr(b, "icon_custom_emoji_id", None) for row in rows for b in row
    )


async def sondar_dono(bot, admin_ids=()) -> bool:
    """Prova definitiva: manda custom emoji pro dono e confere se o
    Telegram devolve a entidade. Apagou = Premium do dono não
    reconhecido neste bot -> emoji comum visível em tudo."""
    import logging

    log = logging.getLogger(__name__)
    if not ligado():
        definir_dono_reconhecido(False)
        return False
    emoji, cid = icone("likes")
    for admin_id in admin_ids or ():
        try:
            from aiogram.types import MessageEntity

            # parse_mode=None EXPLICITO: o bot tem parse_mode=HTML padrao
            # e entities e "instead of parse_mode" (Bot API) — com os dois,
            # o Telegram ignora a entidade e a sonda dava falso negativo
            # (dono Premium, log "nao", Yosh 17/12 20:19).
            msg = await bot.send_message(
                int(admin_id),
                f"{emoji} sonda premium",
                parse_mode=None,
                entities=[MessageEntity(
                    type="custom_emoji", offset=0,
                    length=len(emoji.encode("utf-16-le")) // 2,
                    custom_emoji_id=cid,
                )],
                disable_notification=True,
            )
        except Exception as exc:  # noqa: BLE001 - tenta próximo dono
            log.warning("[premium] sonda dono %s falhou: %s", admin_id, exc)
            continue
        tipos = [str(getattr(e, "type", "")) for e in (getattr(msg, "entities", None) or [])]
        reconhecido = any(t.endswith("custom_emoji") for t in tipos)
        log.info("[premium] sonda chat=%s entidades=%s", admin_id, tipos or "nenhuma")
        try:
            await bot.delete_message(int(admin_id), msg.message_id)
        except Exception:  # noqa: BLE001
            pass
        if reconhecido:
            definir_dono_reconhecido(True)
            log.info("[premium] dono reconhecido sim")
            return True
        # nao conclui no 1o chat: tenta os outros donos antes do "nao"
        continue
    # Sem dono alcançável: garante emoji visível (comum) em vez de
    # ícone animado que pode sumir em silêncio.
    definir_dono_reconhecido(False)
    log.warning("[premium] dono reconhecido nao (sonda em todos os chats); emoji comum visivel")
    return False


async def validar_premium(bot, admin_ids=()) -> dict:
    """Boot: valida IDs via getCustomEmojiStickers e sonda o dono."""
    import logging

    ids = sorted({icone(k)[1] for k in ICONES if icone(k) and icone(k)[1]} | set(LETRAS.values()))
    try:
        stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=ids)
        ok = {str(s.custom_emoji_id) for s in stickers or []}
        faltando = [i for i in ids if i not in ok]
        logging.getLogger(__name__).info(
            "[premium] ids validos %s/%s%s",
            len(ok), len(ids),
            f" invalidos={','.join(faltando)}" if faltando else "",
        )
        dono = await sondar_dono(bot, admin_ids)
        return {"ok": len(ok), "total": len(ids), "faltando": faltando,
                "dono_reconhecido": dono}
    except Exception as exc:  # noqa: BLE001 - diagnóstico nunca trava boot
        logging.getLogger(__name__).warning("[premium] validacao falhou: %s", exc)
        dono = await sondar_dono(bot, admin_ids)
        return {"ok": 0, "total": len(ids), "erro": str(exc),
                "dono_reconhecido": dono}
