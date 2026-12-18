"""Presentes igual FFD Shop (Yosh 17/12 21:46) — mock, sem compra real."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app.database import Database
from app.handlers import produtos as prod
from app.produtos_loja import PRODUCT_CODE, executar_compra
from app.services.kasane_products import KasaneProduct

USER = 4242


def item(nome, categoria="Coleção", sub="Emotes", custo=350):
    return KasaneProduct(
        chave=f"item-{nome}", tipo="item", nome=nome, quantidade=None,
        categoria=categoria, subcategoria=sub, custo_centavos=custo,
        divergente=False,
    )


class FakeQuery:
    def __init__(self, data="kp:presentes"):
        self.data = data
        self.from_user = SimpleNamespace(id=USER)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=USER))

    async def answer(self, *a, **k):
        pass


class FakeState:
    def __init__(self):
        self.data = {}

    async def clear(self):
        self.data = {}

    async def set_state(self, s):
        self.data["_state"] = str(s)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return dict(self.data)


def capture(monkeypatch):
    seen = {}

    async def fake_edit(query, text, markup):
        seen["text"] = text
        seen["markup"] = markup

    monkeypatch.setattr(prod, "edit_screen", fake_edit)
    return seen


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def test_menu_presentes_passe_pacote_itens(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "bot.db"))
    asyncio.run(db.connect())
    passe = KasaneProduct("passe", "passe", "Passe de Elite", None, "", "", 300, False)
    ninja = KasaneProduct("ninja-preto", "ninja", "Pacote Ninja Preto", None, "", "", 900, False)

    class Api:
        async def catalog(self, ref, force=False):
            return [passe, ninja, item("Emote - Dab")]

    seen = capture(monkeypatch)
    asyncio.run(prod.cb_presentes(FakeQuery(), FakeState(), db, Api()))
    texts = [b.text for b in buttons(seen["markup"])]
    assert any("PASSE DE ELITE" in t and "R$" in t for t in texts)
    assert any("PACOTE NINJA PRETO" in t for t in texts)
    assert any("Itens da loja" in t for t in texts)
    assert "MENU PRESENTES" in seen["text"]


def test_lista_numerada_preco_item(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "bot.db"))
    asyncio.run(db.connect())
    seen = capture(monkeypatch)
    asyncio.run(prod._show_numbered(
        FakeQuery(), db, title="<b>EMOTES</b>",
        products=[item("Emote - Dab"), item("Emote - LOL")],
        page=0, page_callback="kp:isub:a:b", back_callback="kp:itens",
    ))
    assert "1. R$" in seen["text"] and "EMOTE - DAB" in seen["text"]
    assert "2. R$" in seen["text"]
    assert [b.text for b in buttons(seen["markup"])][:2] == ["1", "2"]


def test_sucesso_presente_sem_mensagem_e_correio(tmp_path):
    db = Database(str(tmp_path / "bot.db"))
    asyncio.run(db.connect())
    asyncio.run(db.credit_wallet(USER, 10000, description="seed"))

    async def make():
        oid = await db.create_order(
            user_id=USER, product_code=PRODUCT_CODE, game_id="12345678",
            amount="5.90",
            metadata=json.dumps({
                "chave": "item-x", "tipo": "item", "nome": "Emote - Dab",
                "tipo_destino": "id", "nick": "JogadorX", "regiao": "BR",
                "custo_centavos": 350,
            }),
            paid_with="balance",
        )
        await db.transition_order_status(oid, "pending", "sending")
        await db.spend_wallet_once(USER, 590, order_id=oid)
        return await db.get_order(oid)

    order = asyncio.run(make())
    calls = []

    class Api:
        async def executar(self, **kw):
            calls.append(kw)
            return 200, {"status": "concluido", "produto_nome": "Emote - Dab"}

    class Bot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, reply_markup=None, **kw):
            self.messages.append(text)

    bot = Bot()
    result = asyncio.run(executar_compra(
        db=db, api=Api(), bot=bot, config=SimpleNamespace(admin_ids=[]),
        order=order, destino="12345678", tipo_destino="id",
        max_attempts=3, poll_delay=0,
        sleep=lambda _: asyncio.sleep(0),
    ))
    assert result == "delivered"
    assert "mensagem_presente" not in calls[0]
    joined = "\n".join(bot.messages)
    assert "entregue com sucesso" in joined
    assert "JogadorX" in joined and "BR" in joined
    assert "coletar no correio" in joined


def test_sem_mensagem_presente_em_lugar_nenhum():
    """Yosh 17/12: sem mensagem de presente em lugar nenhum do Bottg."""
    from pathlib import Path

    app = Path(__file__).resolve().parent.parent / "app"
    proibidos = ("mensagem_presente", "kp:msg", "customizar a mensagem",
                 "waiting_msg", "cb_msg_choice")
    for py in app.rglob("*.py"):
        texto = py.read_text(encoding="utf-8")
        for termo in proibidos:
            assert termo not in texto, f"{termo} ainda em {py}"
