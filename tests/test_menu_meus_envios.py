"""Menu novo, Meus envios, Auto Like 2220 e recibo medido (mock, sem rede)."""
from __future__ import annotations

import asyncio
import os
from decimal import Decimal
from types import SimpleNamespace

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")

from app.handlers import common, likes as likes_handler, owner_autolike
from app.handlers.paid_autolike import autolike_failure_text
from app.i18n import STRINGS, t
from app.keyboards.inline import (
    account_menu,
    autolike_days_menu,
    autolike_menu,
    checkout_menu,
    main_menu,
    products_menu,
)
from app.services.likes import LIKE_QUANTITY, LikesApi, measured_delta
from app.translations import LINES

USER = 4242


def rows(markup):
    return [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


# ---------------------------------------------------------------------------
# Menu home / Comprar / Auto Like / Minha conta
# ---------------------------------------------------------------------------
def test_menu_home_estrutura_e_callbacks():
    assert rows(main_menu(False, "pt")) == [
        [("Comprar", "menu:products")],
        [("Auto Like", "menu:autolike"), ("Meus envios", "menu:my_sends")],
        [("Adicionar saldo", "shop:balance"), ("Minha conta", "menu:account")],
        [("Meus pedidos", "menu:orders"), ("Suporte", "menu:support")],
        [("Idioma", "menu:lang")],
    ]
    assert [b.text for row in main_menu(False, "es").inline_keyboard for b in row] == [
        "Comprar", "Auto Like", "Mis envíos", "Agregar saldo", "Mi cuenta",
        "Mis pedidos", "Soporte", "Idioma",
    ]
    assert [b.text for row in main_menu(False, "en").inline_keyboard for b in row] == [
        "Buy", "Auto Like", "My sends", "Add balance", "My account",
        "My orders", "Support", "Language",
    ]


def test_menu_comprar_estrutura_2220_destaque_e_voltar():
    markup = products_menu(
        "pt",
        {
            "autolike220": Decimal("0.60"),
            "autolike500": Decimal("2.00"),
            "autolike720": Decimal("14.00"),
            "autolike2220": Decimal("14.00"),
            "passe": Decimal("4.00"),
        },
    )
    structure = [[cb for _, cb in row] for row in rows(markup)]
    assert structure == [
        ["shop:auto220", "shop:auto500"],
        ["shop:auto720", "shop:auto2220"],
        ["kp:cat:passe", "kp:menu"],
        ["kp:menu"],
        ["shop:vip", "shop:rent"],
        ["shop:reseller"],
        ["nav:v2:home"],
    ]
    labels = [text for row in rows(markup) for text, _ in row]
    assert "Auto Like 720 — R$ 14,00/dia" in labels
    assert "Auto Like 2220 — R$ 14,00/dia" in labels
    assert not any("2000" in label for label in labels)
    assert "Auto Like 220 — R$ 0,60/dia" in labels
    assert "Diamantes e itens" in labels
    assert "Presentes e Snickers" in labels
    assert "VIP" in labels
    assert labels[-1] == "‹ Menu"


def test_preco_fallback_por_item_nao_apaga_os_outros():
    markup = products_menu(
        "pt",
        {
            "autolike220": "preço-quebrado",
            "autolike720": None,
            "autolike2220": Decimal("14.00"),
            "passe": Decimal("4.00"),
        },
    )
    labels = [text for row in rows(markup) for text, _ in row]
    assert "Auto Like 220" in labels  # sem preço, mas o botão continua
    assert "Auto Like 2220 — R$ 14,00/dia" in labels
    assert "Auto Like 720" in labels  # sem preço, mas o botão continua
    assert not any("2000" in label for label in labels)
    assert "Passe de Elite — R$ 4,00" in labels
    # Sem dict de preços também monta.
    assert "shop:auto2220" in callbacks(products_menu("pt", None))
    assert "shop:auto2220" in callbacks(products_menu("pt", {}))


def test_hub_autolike_e_minha_conta_com_voltar():
    hub = autolike_menu("pt", {"autolike720": Decimal("14.00"), "autolike2220": Decimal("14.00")})
    assert [[cb for _, cb in row] for row in rows(hub)] == [
        ["shop:auto220", "shop:auto500"],
        ["shop:auto720", "shop:auto2220"],
        ["menu:my_sends"],
        ["nav:v2:home"],
    ]
    account = account_menu("pt")
    assert "shop:giftcard" in callbacks(account)  # gift card preservado
    assert "shop:balance" in callbacks(account)
    assert callbacks(account)[-1] == "nav:v2:home"


def test_dias_1_a_90_voltar_e_menu():
    markup = autolike_days_menu("autolike2220", "pt")
    cbs = callbacks(markup)
    assert "days:autolike2220:7" in cbs
    assert "days:autolike2220:90" in cbs
    assert "dayscustom:autolike2220" in cbs
    assert "menu:autolike" in cbs  # voltar
    assert "nav:v2:home" in cbs  # início


def test_checkout_saldo_insuficiente_tem_botao_adicionar_saldo():
    markup = checkout_menu(
        "autolike2220",
        ref_value="2",
        back_callback="shop:auto2220",
        lang="pt",
        add_balance=True,
    )
    cbs = callbacks(markup)
    assert "paypix:autolike2220:2" in cbs
    assert "paybal:autolike2220:2" in cbs
    assert "shop:balance" in cbs
    assert "shop:auto2220" in cbs  # voltar
    assert "cancel" in cbs


# ---------------------------------------------------------------------------
# /like 220 e recibo só com delta medido
# ---------------------------------------------------------------------------
def test_like_quantity_220():
    assert LIKE_QUANTITY == 220
    assert LikesApi("https://exemplo.invalid", "chave-teste")._quantity == 220
    assert LikesApi("https://exemplo.invalid", "chave-teste", 999)._quantity == 220


def test_recibo_usa_delta_medido_nunca_reportado():
    assert measured_delta(1000, 1150) == 150
    assert measured_delta(1000, 1000) == 0
    assert measured_delta(None, 1150) is None
    assert measured_delta(1150, 1000) is None

    sub = {
        "id": 1, "provider": "autosystem", "game_id": "123456789",
        "nickname": "Nick", "sends_done": 1, "days_total": 7,
        "next_send_at": 1765800000, "status": "active",
    }
    history = [{
        "sent_at": 1765800000, "likes_before": 1000, "likes_after": 1150,
        "likes_sent": 220,  # reportado inflado não pode aparecer
    }]
    text, _ = common.format_send_detail(sub, history, "pt")
    assert "Antes: <b>1.000</b>" in text
    assert "Enviados: <b>+150</b>" in text
    assert "Depois: <b>1.150</b>" in text
    assert "+220" not in text


class _FakeBot:
    async def get_me(self):
        return SimpleNamespace(username="Aurora_systembot")


class _FakeStatus:
    def __init__(self):
        self.text = ""

    async def edit_text(self, text, reply_markup=None):
        self.text = text


class _FakeMessage:
    def __init__(self):
        self.chat = SimpleNamespace(type="group", id=-100)
        self.from_user = SimpleNamespace(id=USER)
        self.bot = _FakeBot()
        self.status = _FakeStatus()

    async def reply(self, text, reply_markup=None):
        return self.status


class _FakeDb:
    async def complete_like_slot(self, user_id):
        return None

    async def release_like_slot(self, user_id):
        return None


def test_do_send_like_pede_220_e_recibo_medido():
    captured = {}

    class FakeApi:
        enabled = True

        async def send_like(self, uid, quantity=None):
            captured["uid"] = uid
            captured["quantity"] = quantity
            return SimpleNamespace(
                ok=True,
                status=200,
                error=None,
                data={
                    "nickname": "Nick",
                    "likes_before": 1000,
                    "likes_after": 1150,
                    "likes_sent": 220,
                    "likes_confirmed": 220,
                    "region": "BR",
                },
            )

    message = _FakeMessage()
    asyncio.run(
        likes_handler._do_send_like(
            message, "123456789", FakeApi(), _FakeDb(), use_cooldown=True
        )
    )
    assert captured == {"uid": "123456789", "quantity": 220}
    assert "+150" in message.status.text
    assert "+220" not in message.status.text


# ---------------------------------------------------------------------------
# Meus envios: lista, vazio, detalhe 2220 paginado
# ---------------------------------------------------------------------------
def _subs():
    return [
        {
            "id": 3, "provider": "reserva2220", "game_id": "123456789",
            "nickname": "Nick2220", "sends_done": 2, "days_total": 7,
            "next_send_at": 1765800000, "status": "active",
        },
        {
            "id": 2, "provider": "ffhub", "game_id": "987654321",
            "nickname": "Nick500", "sends_done": 1, "days_total": 30,
            "next_send_at": 1765800000, "status": "active",
        },
        {
            "id": 1, "provider": "autosystem", "game_id": "555444333",
            "nickname": "Nick220", "sends_done": 7, "days_total": 7,
            "next_send_at": 0, "status": "completed",
        },
    ]


def test_meus_envios_lista_220_500_2220():
    text, markup = common.format_my_sends(_subs(), "pt")
    assert "Auto Like 2220" in text and "Nick2220" in text
    assert "Auto Like 500" in text and "Auto Like 220" in text
    assert "Dias feitos: <b>2/7</b> (5 restantes)" in text
    assert "Próximo envio:" in text
    cbs = callbacks(markup)
    assert "menu:send:3:0" in cbs
    assert "menu:autolike" in cbs
    assert "nav:v2:home" in cbs


def test_meus_envios_vazio_nao_crasha():
    for empty in ([], None):
        text, markup = common.format_my_sends(empty, "pt")
        assert "ainda não tem envios" in text
        assert "menu:autolike" in callbacks(markup)
        assert "nav:v2:home" in callbacks(markup)
    text, markup = common.format_send_detail(_subs()[0], [], "pt")
    assert "Nenhum envio registrado ainda" in text
    assert "menu:my_sends" in callbacks(markup)


def test_detalhe_2220_etapas_e_paginacao():
    history = [
        {
            "sent_at": 1765800000 - i * 86400,
            "likes_before": 1000 + i * 2000,
            "likes_after": 1000 + i * 2000 + 2168,
            "likes_sent": 2220,
            "stage1_sent": 220,
            "stage2_sent": 1948,
        }
        for i in range(9)
    ]
    text, markup = common.format_send_detail(_subs()[0], history, "pt", page=0)
    assert "Primeira etapa: <b>+220</b>" in text
    assert "Segunda etapa: <b>+1.948</b>" in text
    assert "Total: <b>+2.168</b>" in text  # delta medido, não o prometido
    assert "Página 1 de 2" in text
    assert "menu:send:3:1" in callbacks(markup)
    text2, markup2 = common.format_send_detail(_subs()[0], history, "pt", page=1)
    assert "Página 2 de 2" in text2
    assert "menu:send:3:0" in callbacks(markup2)
    assert "menu:my_sends" in callbacks(markup2)
    assert "nav:v2:home" in callbacks(markup2)


def test_detalhe_2220_etapas_do_raw_result():
    history = [{
        "sent_at": 1765800000,
        "likes_before": 500,
        "likes_after": 2668,
        "likes_sent": 2168,
        "raw_result": '{"primeira_etapa": 220, "segunda_etapa": 1948}',
    }]
    text, _ = common.format_send_detail(_subs()[0], history, "pt")
    assert "Primeira etapa: <b>+220</b>" in text
    assert "Segunda etapa: <b>+1.948</b>" in text


# ---------------------------------------------------------------------------
# i18n es/en das telas novas
# ---------------------------------------------------------------------------
NEW_KEYS = [
    "btn_autolike", "btn_my_sends", "btn_add_balance", "btn_account",
    "btn_support_short", "btn_auto2220", "btn_diamonds", "btn_back_plain",
    "per_day", "autolike_title", "my_sends_title", "my_sends_empty",
    "account_title", "auto2220_unavailable", "confirm_2220_body",
    "missing_balance", "choose_period_title", "orders_empty",
    "region_br_only", "history_empty", "lbl_stage1", "lbl_stage2",
]


def test_textos_es_en_das_telas_novas_existem():
    for lang in ("pt", "es", "en"):
        for key in NEW_KEYS:
            assert key in STRINGS[lang], (lang, key)
            assert STRINGS[lang][key].strip()
    assert t("es", "btn_my_sends") == "Mis envíos"
    assert t("en", "btn_my_sends") == "My sends"
    assert "13:01" in t("es", "confirm_2220_body", days=1, unit="14,00",
                        total="14,00", balance="0,00")
    pt_lines = {line[0] for line in LINES}
    for expected in ("Meus envios", "Minha conta", "Diamantes e itens"):
        assert expected in pt_lines


# ---------------------------------------------------------------------------
# Confirmação 2220: saldo insuficiente e indisponível sem cobrar
# ---------------------------------------------------------------------------
class _FakeCatalogDb:
    def __init__(self, balance_cents=500):
        self.balance_cents = balance_cents

    async def all_product_settings(self):
        return {}

    async def get_owner_setting(self, key):
        return None

    async def is_reseller(self, user_id):
        return False

    async def get_balance_cents(self, user_id):
        return self.balance_cents

    async def get_user_language(self, user_id):
        return "pt"


def _fake_config(ready=True):
    product = SimpleNamespace(
        code="autolike2220", title="Auto Like 2220", description="",
        price=Decimal("14.00"), delivery="autolike2220", days=0,
    )
    return SimpleNamespace(
        products={"autolike2220": product},
        ffhub_api_key="x" if ready else "",
        autosystem_api_key="x" if ready else "",
        passe_api_key="x" if ready else "",
        ls_usuario="u" if ready else "",
        ls_senha="s" if ready else "",
        bottg_service_key="k" if ready else "",
    )


class _FakeTarget:
    def __init__(self):
        self.from_user = SimpleNamespace(id=USER, language_code="pt")
        self.text = ""
        self.markup = None

    async def answer(self, text, reply_markup=None):
        self.text = text
        self.markup = reply_markup


def test_confirmacao_2220_quanto_falta_e_botao_saldo():
    target = _FakeTarget()
    asyncio.run(
        common._show_2220_confirmation(
            target, _FakeCatalogDb(balance_cents=500), _fake_config(True), days=2
        )
    )
    assert "2.220 likes/dia às 13:01" in target.text
    assert "Total: <b>R$ 28,00</b>" in target.text
    assert "faltam <b>R$ 23,00</b>" in target.text
    cbs = callbacks(target.markup)
    assert "paypix:autolike2220:2" in cbs
    assert "shop:balance" in cbs


def test_confirmacao_2220_indisponivel_sem_cobrar():
    target = _FakeTarget()
    asyncio.run(
        common._show_2220_confirmation(
            target, _FakeCatalogDb(), _fake_config(ready=False), days=2
        )
    )
    assert "indisponível" in target.text
    assert "Nada foi cobrado" in target.text
    assert not any(cb.startswith("pay") for cb in callbacks(target.markup))


# ---------------------------------------------------------------------------
# Meus pedidos filtra por usuário; falha avisa sem provedor; dono vê 2220
# ---------------------------------------------------------------------------
def test_meus_pedidos_usa_orders_by_user(monkeypatch):
    captured = {}

    async def fake_edit_screen(query, text, markup):
        captured["text"] = text
        captured["markup"] = markup

    monkeypatch.setattr(common, "edit_screen", fake_edit_screen)

    class Db:
        async def get_user_language(self, user_id):
            return "pt"

        async def orders_by_user(self, user_id, limit=15):
            assert user_id == USER
            return [{
                "id": 9, "user_id": USER, "product_code": "autolike2220",
                "status": "active", "game_id": "123456789", "plan_days": 7,
                "amount": "98.00", "paid_with": "pix", "metadata": "{}",
            }]

        async def recent_orders(self, limit=100):
            raise AssertionError("não deve varrer pedidos de todos")

    class Query:
        data = "menu:orders"
        from_user = SimpleNamespace(id=USER, language_code="pt")

        async def answer(self, *args, **kwargs):
            return None

    config = SimpleNamespace(products={})
    asyncio.run(common.cb_orders(Query(), Db(), config))
    assert "#9" in captured["text"]
    assert "nav:v2:home" in callbacks(captured["markup"])


def test_falha_autolike_avisa_cliente_sem_nome_de_provedor():
    text = autolike_failure_text(
        plan_label="Auto Like 2220",
        game_id="123456789",
        nickname="Nick",
        next_at=1765800000,
        done=2,
        total=7,
    )
    assert "não foi descontado" in text
    assert "Nova tentativa automática" in text
    for provider in ("FFHub", "AutoSystem", "Reserva", "Like System"):
        assert provider not in text


def test_dono_enxerga_planos_220_500_2220():
    assert owner_autolike._plan_label({"provider": "autosystem"}) == "220"
    assert owner_autolike._plan_label({"provider": "ffhub"}) == "500"
    assert owner_autolike._plan_label({"provider": "reserva2220"}) == "2220"
    assert common.autolike_plan_label({"provider": "reserva2220"}) == "Auto Like 2220"
