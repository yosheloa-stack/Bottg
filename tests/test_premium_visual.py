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
    assert "❤️" in t and "👤" in t and "🕔" in t


def test_cadastro_id_premium():
    t = decorar_texto(activation_text(
        plan="220 LIKE", uid="12345678", region="BR", days=30,
        per_send="220", nickname="Yosh", level=40, likes_before=100))
    assert "<tg-emoji" in t and "AUTOLIKE REGISTERED" in t
    assert "TOTAL DAYS" in t


def test_menu_welcome_icones_por_funcao():
    t = decorar_texto(WELCOME.format(shop_name="LOJA", name="Yosh"))
    assert "🎁" in t  # Comprar
    assert "🔁" in t  # Auto Like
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
