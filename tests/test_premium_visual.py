"""Visual Premium Bottg: ícone = função, divisória, fallback."""
from app.autolike_report import activation_text, autolike_layout_text
from app.premium import chave_botao, decorar_texto, sem_premium_texto
from app.texts import WELCOME


def test_like_grupo_layout_premium():
    t = decorar_texto(autolike_layout_text(
        plan="220 LIKE", title="LIKE SEND SUCCESS", nickname="Yosh",
        uid="12345678", region="BR", sent=220, before=100, after=320,
        done=1, total=1, elapsed=3.2))
    assert "<tg-emoji" in t
    assert "━" in t and t.count("━") >= 18  # divisória com ícone no meio
    # coração nos likes, usuário no ID/nome, relógio no tempo
    assert "❤️" in t and "🪪" in t and "⏰" in t


def test_cadastro_id_premium():
    t = decorar_texto(activation_text(
        plan="220 LIKE", uid="12345678", region="BR", days=30,
        per_send="220", nickname="Yosh", level=40, likes_before=100))
    assert "<tg-emoji" in t and "AUTOLIKE REGISTERED" in t
    assert "TOTAL DAYS" in t


def test_menu_welcome_icones_por_funcao():
    t = decorar_texto(WELCOME.format(shop_name="LOJA", name="Yosh"))
    assert "🎁" in t  # Comprar
    assert "🔄" in t  # Auto Like
    assert "💰" in t  # Adicionar saldo
    assert "❓" in t  # Suporte


def test_botao_icone_igual_funcao():
    assert chave_botao("Auto Like 2220", "shop:auto2220") == "raio"
    assert chave_botao("Auto Like 220", "shop:auto220") == "autolike"
    assert chave_botao("Adicionar saldo", "shop:balance") == "carteira"
    assert chave_botao("Suporte", "menu:support") == "ajuda"
    assert chave_botao("Minha conta", "menu:account") == "conta"
    assert chave_botao("Voltar", "nav:v2:home") == "menu"
    assert chave_botao("Qualquer", "xyz:123") is None


def test_fallback_sem_premium():
    t = decorar_texto("<b>LIKES ENVIADOS</b>\nID: <code>123</code>\nEnviados: <b>+220</b>")
    limpo = sem_premium_texto(t)
    assert "<tg-emoji" not in limpo and "❤️" in limpo


def test_pix_codigo_intacto():
    codigo = "00020126580014BR.GOV.BCB.PIX" + "x" * 80
    t = decorar_texto(f"<b>PIX gerado</b>\nValor: <b>R$ 10,00</b>\n<code>{codigo}</code>")
    assert codigo in t


def test_dono_nao_reconhecido_emoji_comum_visivel():
    from app import premium
    from app.outgoing import _icone_botao, _sem_premium_markup
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    premium.definir_dono_reconhecido(False)
    try:
        t = decorar_texto("<b>LIKES ENVIADOS</b>\nID: <code>123</code>\nEnviados: <b>+220</b>")
        assert "<tg-emoji" not in t and "❤️" in t  # comum visível, igual função
        b = InlineKeyboardButton(text="Auto Like 220", callback_data="shop:auto220")
        assert _icone_botao(b) == {"text": "🔄 Auto Like 220"}
        # recusa: ícone animado vira emoji comum no botão, nunca some
        b2 = InlineKeyboardButton(text="Adicionar saldo", callback_data="shop:balance",
                                  icon_custom_emoji_id="5350452584119279096")
        m = _sem_premium_markup(InlineKeyboardMarkup(inline_keyboard=[[b2]]))
        assert m.inline_keyboard[0][0].text == "💰 Adicionar saldo"
        assert m.inline_keyboard[0][0].icon_custom_emoji_id is None
    finally:
        premium.definir_dono_reconhecido(None)


def test_sonda_dono_reconhecido_e_nao():
    import asyncio
    from types import SimpleNamespace
    from app import premium

    class BotFake:
        def __init__(self, entidades):
            self.entidades = entidades
            self.apagou = False

        async def send_message(self, chat_id, text, entities=None, **kw):
            assert kw.get("parse_mode") is None  # senao Telegram ignora entidade
            return SimpleNamespace(message_id=1, entities=self.entidades)

        async def delete_message(self, chat_id, message_id):
            self.apagou = True

    try:
        bot = BotFake([SimpleNamespace(type="custom_emoji")])
        assert asyncio.run(premium.sondar_dono(bot, [111])) is True
        assert premium.dono_reconhecido() is True and bot.apagou
        bot = BotFake([])  # Telegram apagou em silêncio
        assert asyncio.run(premium.sondar_dono(bot, [111])) is False
        assert premium.dono_reconhecido() is False
        assert asyncio.run(premium.sondar_dono(bot, [])) is False
    finally:
        premium.definir_dono_reconhecido(None)

def test_cores_e_label_curta():
    from app.premium import estilo_botao, label_curta
    assert estilo_botao("Comprar", principal=True) == "primary"
    assert estilo_botao("Confirmar") == "success"
    assert estilo_botao("Cancelar") == "danger"
    assert estilo_botao("Suporte") is None
    assert label_curta("Adicionar saldo") == "Recarregar"
    assert label_curta("Minha conta") == "Conta"


def test_titulo_letras_aurora_e_fallback():
    from app.premium import titulo_letras
    t = titulo_letras("Aurora System")
    assert t.count("<tg-emoji") == 12 and "5226734466315067436" in t  # A
    assert sem_premium_texto(t) == "AURORA SYSTEM"  # fallback legivel
    w = decorar_texto(WELCOME.format(shop_name="Aurora System", name="Yosh"))
    assert w.split("\n")[0].count("<tg-emoji") == 12


def test_previewlike_3_modelos_animados():
    from app.preview_like import modelos_preview
    modelos = modelos_preview()
    assert len(modelos) == 6  # 3 modelos x (/like + Auto Like)
    for titulo, texto, markup in modelos:
        assert texto.count("<tg-emoji") >= 6, titulo
        assert "━" not in texto  # sem traço/divisória feia
        assert "YoshGGX" in texto and "1234567890" in texto
        botao = markup.inline_keyboard[0][0]
        assert botao.callback_data.startswith("previewlike:escolher:")
    textos = "\n".join(t for _, t, _ in modelos)
    assert "<blockquote>" in textos and "<blockquote expandable>" in textos
    assert "<tg-spoiler>" in textos
    assert "220 likes por dia" in textos and "29" in textos


def test_saida_preserva_tg_emoji_montado():
    # Outgoing nao pode desmontar tg-emoji ja montado (matava animacao).
    import inspect
    from app import outgoing
    fonte = inspect.getsource(outgoing.OutgoingTextMiddleware.__call__)
    assert '"<tg-emoji" not in method.text' in fonte
    assert '"<tg-emoji" not in method.caption' in fonte
