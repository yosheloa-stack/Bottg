"""Testes mock do redesign sem emoji, do 2K corrigido e do painel do dono.

Sem rede real, sem compra real: banco temporário e provedores falsos.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")
os.environ.setdefault("LIKES_API_KEY", "teste-mock")
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import texts
from app.config import load_config
from app.database import Database
from app.handlers import owner_panel
from app.handlers.extra_shop import more_menu
from app.handlers.paid_autolike import Like2kFailure, deliver_likesystem_2k
from app.i18n import welcome_text
from app.keyboards.inline import main_menu, products_menu
from app.services.likesystem import LikeSystemResult
from app.textfilter import render, strip_emojis

USER = 4242
OWNER = 999
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿←-⇿ℹ‼⁉〰〽㊗㊙©®™️‍⃣]"
)


def make_db(tmp_path):
    db = Database(str(tmp_path / "bot.db"))
    asyncio.run(db.connect())
    return db


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


# ---------------------------------------------------------------------------
# Navegação e visual
# ---------------------------------------------------------------------------
def test_menu_principal_por_intencao():
    labels = [b.text for b in buttons(main_menu(False, "pt"))]
    assert labels == [
        "Comprar",
        "Auto Like",
        "Meus envios",
        "Adicionar saldo",
        "Minha conta",
        "Meus pedidos",
        "Suporte",
        "Idioma",
    ]


def test_comprar_com_preco_no_botao_e_diamante_unico():
    markup = products_menu("pt", {"autolike720": Decimal("14.00"), "autolike220": Decimal("0.60")})
    labels = [b.text for b in buttons(markup)]
    callbacks = [b.callback_data for b in buttons(markup)]
    assert "Auto Like 720 — R$ 14,00/dia" in labels
    assert not any("2000" in label for label in labels)
    assert "shop:likes2k" not in callbacks
    assert "Auto Like 220 — R$ 0,60/dia" in labels
    assert "kp:cat:passe" in callbacks  # passe via Loja kasane
    assert callbacks.count("kp:menu") == 2  # diamantes + presentes, Loja kasane
    assert "xs:dima" not in callbacks
    # menu antigo também não tem segunda entrada de diamantes
    old_callbacks = [b.callback_data for b in buttons(more_menu())]
    assert "xs:dima" not in old_callbacks
    assert old_callbacks.count("kp:menu") == 1


def test_welcome_com_nome_e_saldo(tmp_path):
    db = make_db(tmp_path)
    asyncio.run(db.credit_wallet(USER, 2500, description="teste"))
    text = asyncio.run(welcome_text(db, "AURORA SYSTEM", USER, "pt", "Yosh"))
    assert "Olá, <b>Yosh</b>" in text
    assert "Saldo: <b>R$ 25,00</b>" in text
    assert not EMOJI.search(text)


def test_zero_emoji_nas_strings_do_cliente_e_do_dono():
    files = [
        f for f in glob.glob("app/**/*.py", recursive=True) + ["bot.py"]
        if not f.endswith(("textfilter.py", "premium.py"))  # premium.py: fallback do emoji animado (Yosh 17/12)
    ]
    offenders = []
    for path in files:
        found = EMOJI.findall(open(path, encoding="utf8").read())
        if found:
            offenders.append((path, found[:5]))
    assert offenders == []


def test_filtro_de_saida_continua_sem_emoji():
    assert strip_emojis("Teste simples") == "Teste simples"
    assert not EMOJI.search(render("Pedido entregue", "pt", hide=True))
    # fornecedor escondido do cliente
    assert "FFHub" not in render("Falha na FFHub", "pt", hide=True)


def test_precos_padrao_intactos():
    config = load_config()
    assert config.products["passe"].price == Decimal("4.00")
    assert config.products["autolike220"].price == Decimal("0.60")
    for code in ("likes2k", "autolike500", "vip_access", "bot_rental"):
        assert code in config.products


# ---------------------------------------------------------------------------
# 2K: sucesso, devolução, análise e idempotência
# ---------------------------------------------------------------------------
class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.messages.append((int(chat_id), text))
        return SimpleNamespace(message_id=1)

    async def get_me(self):
        return SimpleNamespace(username="Aurora_systembot")


class FakeLikeSystem:
    def __init__(self, result, configured=True):
        self.result = result
        self.configured = configured
        self.sends = 0

    async def player_info(self, uid):
        return LikeSystemResult(
            ok=True, status=200,
            data={"basicInfo": {"liked": 1000, "nickname": "JogadorX"}},
        )

    async def send_likes(self, uid, amount=2000):
        self.sends += 1
        return self.result


def make_2k_order(db, status="paid", amount="14.00"):
    async def _make():
        order_id = await db.create_order(
            user_id=USER, product_code="likes2k", game_id="123456789",
            amount=amount, paid_with="pix",
        )
        await db.update_order_status(order_id, status)
        return await db.get_order(order_id)

    return asyncio.run(_make())


def test_2k_sucesso_comprovante_limpo(tmp_path):
    db = make_db(tmp_path)
    order = make_2k_order(db)
    api = FakeLikeSystem(LikeSystemResult(
        ok=True, status=200, data={"likes_sent": 2000, "player_nickname": "JogadorX"},
    ))
    receipt = asyncio.run(deliver_likesystem_2k(FakeBot(), db, api, order))
    assert "COMPROVANTE — 2000 LIKES" in receipt
    assert "ID: <code>123456789</code>" in receipt
    assert not EMOJI.search(receipt)
    assert asyncio.run(db.get_order(order["id"]))["status"] == "delivered"
    # segunda chamada não envia de novo
    with pytest.raises(Like2kFailure):
        asyncio.run(deliver_likesystem_2k(FakeBot(), db, api, order))
    assert api.sends == 1


def test_2k_falha_definitiva_devolve_integral_uma_vez(tmp_path):
    db = make_db(tmp_path)
    order = make_2k_order(db)
    api = FakeLikeSystem(LikeSystemResult(
        ok=False, status=402, data={"error": "sem saldo no provedor"},
        error="sem saldo no provedor",
    ))
    with pytest.raises(Like2kFailure) as exc:
        asyncio.run(deliver_likesystem_2k(FakeBot(), db, api, order))
    assert exc.value.kind == "refunded"
    assert "devolvido" in exc.value.client_text
    assert "provedor" not in exc.value.client_text  # não vaza detalhe interno
    assert asyncio.run(db.get_balance_cents(USER)) == 1400
    assert asyncio.run(db.get_order(order["id"]))["status"] == "refunded"
    # repetir não devolve de novo nem reenvia
    with pytest.raises(Like2kFailure):
        asyncio.run(deliver_likesystem_2k(FakeBot(), db, api, order))
    assert asyncio.run(db.get_balance_cents(USER)) == 1400
    assert api.sends == 1


def test_2k_falha_incerta_vai_para_analise_sem_estorno(tmp_path):
    db = make_db(tmp_path)
    order = make_2k_order(db, status="reserved")
    config = SimpleNamespace(admin_ids=[OWNER])
    bot = FakeBot()
    api = FakeLikeSystem(LikeSystemResult(
        ok=False, status=0, data={}, error="timeout",
    ))
    with pytest.raises(Like2kFailure) as exc:
        asyncio.run(deliver_likesystem_2k(bot, db, api, order, config))
    assert exc.value.kind == "review"
    assert "análise" in exc.value.client_text
    assert asyncio.run(db.get_balance_cents(USER)) == 0
    assert asyncio.run(db.get_order(order["id"]))["status"] == "review"
    assert any(chat == OWNER for chat, _ in bot.messages)  # dono avisado


def test_2k_sem_chave_devolve_e_avisa_dono(tmp_path):
    db = make_db(tmp_path)
    order = make_2k_order(db)
    config = SimpleNamespace(admin_ids=[OWNER])
    bot = FakeBot()
    api = FakeLikeSystem(
        LikeSystemResult(ok=False, status=0, data={}, error="não configurada"),
        configured=False,
    )
    # status 0 com chave ausente: o serviço real retorna erro de config;
    # aqui simulamos a recusa definitiva 401 do provedor.
    api.result = LikeSystemResult(ok=False, status=401, data={}, error="unauthorized")
    with pytest.raises(Like2kFailure) as exc:
        asyncio.run(deliver_likesystem_2k(bot, db, api, order, config))
    assert exc.value.kind == "refunded"
    assert asyncio.run(db.get_balance_cents(USER)) == 1400
    assert any("Userbot 2.000 via kasane" in text for _, text in bot.messages)


# ---------------------------------------------------------------------------
# Painel do dono: fluxo de preço por botões
# ---------------------------------------------------------------------------
class FakeMessage:
    def __init__(self, text="", user_id=OWNER):
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, first_name="Dono")
        self.chat = SimpleNamespace(id=user_id, type="private")
        self.answers = []
        self.deleted = False

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        return SimpleNamespace(message_id=1)

    async def reply(self, text, reply_markup=None, **kwargs):
        return await self.answer(text, reply_markup=reply_markup)

    async def delete(self):
        self.deleted = True


class FakeQuery:
    def __init__(self, data, user_id=OWNER):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, first_name="Dono")
        self.message = FakeMessage(user_id=user_id)
        self.message.animation = None
        self.message.photo = None
        self.message.document = None
        self.message.video = None
        self.edited = []

        async def edit_text(text, reply_markup=None, **kwargs):
            self.edited.append((text, reply_markup))
            return self.message

        self.message.edit_text = edit_text

    async def answer(self, text=None, show_alert=False):
        self.answered = text


class FakeState:
    def __init__(self):
        self.data = {}
        self.state = None

    async def set_state(self, state):
        self.state = state

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.data = {}
        self.state = None


def test_painel_fluxo_preco_por_botoes(tmp_path):
    db = make_db(tmp_path)
    config = load_config()
    object.__setattr__(config, "admin_ids", [OWNER])
    asyncio.run(db.init_product_settings(config.products))
    asyncio.run(db.set_price("autolike720", "10.00"))

    # 1) dono toca em "Enviar novo preço" do Auto Like 720
    state = FakeState()
    query = FakeQuery("own:ask:price:autolike720")
    asyncio.run(owner_panel.cb_ask(query, state, config, db, kasane_produtos=None))
    assert state.data["own_action"] == "price:autolike720"
    assert "R$ 10,00" in query.edited[-1][0]
    labels = [b.text for b in buttons(query.edited[-1][1])]
    assert "Cancelar" in labels

    # 2) dono envia o novo valor
    message = FakeMessage("14,00")
    asyncio.run(owner_panel.receive_value(
        message, state, config, db, FakeBot(), kasane_produtos=None,
    ))
    text = message.answers[-1][0]
    assert "Antigo: <b>R$ 10,00</b>" in text
    assert "Novo: <b>R$ 14,00</b>" in text
    setting = asyncio.run(db.get_product_setting("autolike720"))
    assert Decimal(str(setting["price"])) == Decimal("14.00")


def test_painel_chave_mascarada_e_aplicada(tmp_path):
    db = make_db(tmp_path)
    config = load_config()
    object.__setattr__(config, "admin_ids", [OWNER])
    state = FakeState()
    asyncio.run(state.update_data(own_action="key:bottg"))
    api = SimpleNamespace(_key="", set_key=lambda v: setattr(api, "_key", v))
    message = FakeMessage("chave-secreta-123456789")
    asyncio.run(owner_panel.receive_value(
        message, state, config, db, FakeBot(), kasane_produtos=None,
        kasane_etapas=api,
    ))
    text = message.answers[-1][0]
    assert "chave-secreta-123456789" not in text
    assert "chav" not in text and "6789" not in text  # nenhum pedaço do segredo
    assert message.deleted is True
    assert api._key == "chave-secreta-123456789"
    assert asyncio.run(db.get_owner_setting("BOTTG_SERVICE_KEY")) == "chave-secreta-123456789"


def test_painel_so_dono(tmp_path):
    db = make_db(tmp_path)
    config = load_config()
    object.__setattr__(config, "admin_ids", [OWNER])
    query = FakeQuery("own:precos", user_id=USER)
    asyncio.run(owner_panel.cb_precos(query, config, db))
    assert query.edited == []  # cliente não abre o painel


def test_2k_parcial_devolve_proporcional(tmp_path):
    db = make_db(tmp_path)
    order = make_2k_order(db, amount="14.00")
    api = FakeLikeSystem(LikeSystemResult(
        ok=False, status=200, error="limite atingido",
        data={"likes_sent": 1000, "parcial": True, "envios": 3},
    ))
    with pytest.raises(Like2kFailure) as exc:
        asyncio.run(deliver_likesystem_2k(FakeBot(), db, api, order))
    assert exc.value.kind == "refunded"
    assert "+1.000" in exc.value.client_text
    assert "R$ 7,00" in exc.value.client_text
    assert asyncio.run(db.get_order(order["id"]))["status"] == "partial"
    assert asyncio.run(db.get_balance_cents(USER)) == 700
