"""Auto Like 720, 2220 via userbot2000 e remoção do 2000 avulso.

Tudo mock: nenhum envio real, nenhum pagamento, nenhuma rede.
Contratos kasane: reserva220 / userbot2000 / scarpe(500) /
freefirelikes220, auth BOTTG_SERVICE_KEY, resposta sanitizada.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import aiosqlite
import pytest

os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("LIKES_API_KEY", "x")

from app.services.autolike2220 import (
    STATUS_ANALISE as STATUS_ANALISE_2220,
    STATUS_ENTREGUE as STATUS_ENTREGUE_2220,
    STATUS_GATE_FALHOU,
    STATUS_NAO_CONFIGURADO as STATUS_NC_2220,
    TZ_BRT,
    Orquestrador2220,
)
from app.services.autolike720 import (
    STATUS_ANALISE,
    STATUS_ENTREGUE,
    STATUS_FALHA,
    STATUS_NAO_CONFIGURADO,
    STATUS_PARCIAL,
    Orquestrador720,
    criar_tentativa,
    ensure_schema,
    montar_resumo,
    obter_tentativa,
    recuperar_processando,
    texto_aviso_cliente,
    texto_resumo,
)
from app.services.kasane_etapas import EtapaResult, KasaneEtapasApi

AGORA = datetime(2026, 12, 15, 13, 1, tzinfo=TZ_BRT)
DATA = "2026-12-15"


def assinatura720(**extra):
    base = {
        "id": 11, "order_id": 99, "user_id": 4242,
        "game_id": "123456789", "days_total": 30, "sends_done": 2,
        "status": "active", "provider": "kasane720",
        "next_send_at": int(AGORA.timestamp()),
        "notify_chat_id": 4242, "notify_thread_id": None,
    }
    base.update(extra)
    return base


def etapa_ok(entrou, antes):
    return EtapaResult(
        ok=True, status=200, antes=antes, depois=antes + entrou,
        entrou=entrou, nick="JogadorX",
    )


class Cenario720:
    def __init__(self, scarpe, ffl):
        self.eventos: list[str] = []
        self.cliente: list[str] = []
        self.dono: list[str] = []
        self.aplicados: list[tuple[int, str]] = []
        self._scarpe = scarpe
        self._ffl = ffl

    async def scarpe_fn(self, game_id, quantidade, chave):
        self.eventos.append(f"scarpe:{game_id}:{quantidade}:{chave}")
        await asyncio.sleep(0)
        return self._scarpe

    async def ffl_fn(self, game_id, chave):
        self.eventos.append(f"ffl:{game_id}:{chave}")
        await asyncio.sleep(0)
        return self._ffl

    async def notify_client(self, sub, texto, resultado):
        self.cliente.append(texto)

    async def notify_owner(self, texto, resultado):
        self.dono.append(texto)

    async def aplicar_dia(self, sub, resultado):
        self.aplicados.append((resultado.subscription_id, resultado.data_brt))
        return resultado.dias_restantes


async def _roda720(cenario, sub=None, data=DATA):
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    await ensure_schema(conn)
    orq = Orquestrador720(
        conn,
        scarpe_fn=cenario.scarpe_fn,
        ffl_fn=cenario.ffl_fn,
        notify_client=cenario.notify_client,
        notify_owner=cenario.notify_owner,
        aplicar_dia=cenario.aplicar_dia,
        clock=lambda: AGORA,
    )
    resultado = await orq.executar_dia(sub or assinatura720(), data)
    tentativa = await obter_tentativa(conn, (sub or assinatura720())["id"], data)
    return resultado, tentativa, orq, conn


def roda720(cenario, sub=None, data=DATA):
    async def _main():
        resultado, tentativa, _orq, conn = await _roda720(cenario, sub, data)
        await conn.close()
        return resultado, tentativa

    return asyncio.run(_main())


# ── 720: serial, medido, desconto ─────────────────────────────────────

def test_720_scarpe500_uma_vez_depois_ffl220_serial_total_medido():
    cenario = Cenario720(etapa_ok(500, 1000), etapa_ok(220, 1500))
    resultado, tentativa = roda720(cenario)
    assert resultado.status == STATUS_ENTREGUE
    assert resultado.antes == 1000
    assert resultado.scarpe_entrou == 500
    assert resultado.ffl_entrou == 220
    assert resultado.total == 720
    assert resultado.depois == 1720
    assert resultado.dia_descontado is True
    assert resultado.dias_restantes == 27
    # Ordem provada e Scarpe chamado uma vez só, com 500.
    assert [e.split(":")[0] for e in cenario.eventos] == ["scarpe", "ffl"]
    assert cenario.eventos[0].startswith("scarpe:123456789:500:")
    assert cenario.eventos[0].endswith(":scarpe500")
    assert cenario.eventos[1].endswith(":ffl220")
    assert cenario.aplicados == [(11, DATA)]
    assert tentativa["status"] == STATUS_ENTREGUE
    assert tentativa["dia_descontado"] == 1
    assert tentativa["total_entrou"] == 720
    assert cenario.dono == []
    texto = cenario.cliente[0]
    assert "Auto Like ativo" in texto  # Modelo 3
    assert "<b>+720 hoje</b>" in texto
    assert "etapa" not in texto.lower()
    for proibido in ("Scarpe", "FreeFireLikes", "kasane", "Userbot", "FFD"):
        assert proibido not in texto


def test_720_parcial_ambas_etapas_desconta_e_avisa_dono():
    # Regra: as duas etapas > 0 confirmado = dia descontado (parcial).
    cenario = Cenario720(etapa_ok(480, 1000), etapa_ok(200, 1480))
    resultado, tentativa = roda720(cenario)
    assert resultado.status == STATUS_PARCIAL
    assert resultado.total == 680
    assert resultado.dia_descontado is True
    assert tentativa["dia_descontado"] == 1
    assert len(cenario.dono) == 1
    assert "parcial" in cenario.cliente[0].lower()
    assert "descontado pela entrega confirmada" in cenario.cliente[0]


def test_720_scarpe_falha_provada_ainda_tenta_ffl_sem_descontar():
    falha = EtapaResult(ok=False, status=400, antes=1000, depois=1000,
                        entrou=0, erro="recusou")
    cenario = Cenario720(falha, etapa_ok(220, 1000))
    resultado, tentativa = roda720(cenario)
    assert [e.split(":")[0] for e in cenario.eventos] == ["scarpe", "ffl"]
    assert resultado.status == STATUS_FALHA
    assert resultado.ffl_entrou == 220
    assert resultado.dia_descontado is False
    assert tentativa["dia_descontado"] == 0
    assert cenario.aplicados == []
    assert len(cenario.dono) == 1  # falha de etapa nunca silenciosa
    assert "não foi descontado" in cenario.cliente[0]


def test_720_ffl_falha_provada_sem_descontar_e_alerta():
    falha = EtapaResult(ok=False, status=400, antes=1500, depois=1500,
                        entrou=0, erro="limite")
    cenario = Cenario720(etapa_ok(500, 1000), falha)
    resultado, _tentativa = roda720(cenario)
    assert resultado.status == STATUS_FALHA
    assert resultado.scarpe_entrou == 500
    assert resultado.dia_descontado is False
    assert len(cenario.dono) == 1
    assert "não foi entregue por completo" in cenario.cliente[0]
    assert "etapa" not in cenario.cliente[0].lower()
    assert "Nick:" not in cenario.cliente[0]


def test_720_incerto_scarpe_nao_chama_ffl_analise_sem_retry():
    incerto = EtapaResult(ok=False, status=0, incerto=True, erro="timeout")
    cenario = Cenario720(incerto, etapa_ok(220, 1000))

    async def main():
        resultado, tentativa, orq, conn = await _roda720(cenario)
        de_novo = await orq.executar_dia(assinatura720(), DATA)
        await conn.close()
        return resultado, tentativa, de_novo

    resultado, tentativa, de_novo = asyncio.run(main())
    assert resultado.status == STATUS_ANALISE
    assert resultado.dia_descontado is False
    assert [e.split(":")[0] for e in cenario.eventos] == ["scarpe"]
    assert de_novo.ja_existia is True
    assert len(cenario.cliente) == 1  # não avisa de novo
    assert len(cenario.dono) == 1


def test_720_incerto_ffl_analise_sem_descontar():
    incerto = EtapaResult(ok=False, status=0, incerto=True, erro="timeout")
    cenario = Cenario720(etapa_ok(500, 1000), incerto)
    resultado, _tentativa = roda720(cenario)
    assert resultado.status == STATUS_ANALISE
    assert resultado.dia_descontado is False
    assert cenario.aplicados == []
    assert len(cenario.dono) == 1


@pytest.mark.parametrize("etapa_falha", ["scarpe", "ffl"])
def test_720_nao_configurado_indisponivel_sem_descontar_com_alerta(etapa_falha):
    nc = EtapaResult(ok=False, status=401, nao_configurado=True,
                     erro="não configurado na kasane")
    if etapa_falha == "scarpe":
        cenario = Cenario720(nc, etapa_ok(220, 1000))
    else:
        cenario = Cenario720(etapa_ok(500, 1000), nc)
    resultado, _tentativa = roda720(cenario)
    assert resultado.status == STATUS_NAO_CONFIGURADO
    assert resultado.dia_descontado is False
    assert cenario.aplicados == []
    assert len(cenario.dono) == 1
    if etapa_falha == "scarpe":
        assert [e.split(":")[0] for e in cenario.eventos] == ["scarpe"]


def test_720_restart_processando_vira_analise_e_nao_redispara():
    cenario = Cenario720(etapa_ok(500, 1000), etapa_ok(220, 1500))

    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        await ensure_schema(conn)
        # Tentativa interrompida por restart no meio do envio.
        await criar_tentativa(
            conn, subscription_id=11, data_brt=DATA,
            game_id="123456789", user_id=4242,
            chave_idempotencia="bottg720:11:2026-12-15",
            agora_ts=int(AGORA.timestamp()),
        )
        afetadas = await recuperar_processando(
            conn, agora_ts=int(AGORA.timestamp())
        )
        orq = Orquestrador720(
            conn, scarpe_fn=cenario.scarpe_fn, ffl_fn=cenario.ffl_fn,
            notify_client=cenario.notify_client,
            notify_owner=cenario.notify_owner,
            aplicar_dia=cenario.aplicar_dia, clock=lambda: AGORA,
        )
        resultado = await orq.executar_dia(assinatura720(), DATA)
        await conn.close()
        return afetadas, resultado

    afetadas, resultado = asyncio.run(main())
    assert len(afetadas) == 1
    assert resultado.status == STATUS_ANALISE
    assert resultado.ja_existia is True
    assert resultado.dia_descontado is False
    assert cenario.eventos == []  # restart nunca re-dispara


def test_720_resumo_meus_envios_com_etapas():
    resumo = montar_resumo(
        assinatura720(),
        [{
            "data_brt": DATA, "status": "entregue", "nick": "JogadorX",
            "scarpe_antes": 1000, "scarpe_depois": 1500,
            "scarpe_entrou": 500, "ffl_depois": 1720, "ffl_entrou": 220,
            "total_entrou": 720, "dia_descontado": 1,
        }],
        agora=AGORA,
    )
    texto = texto_resumo(resumo)
    assert "AUTO LIKE 720" in texto
    assert "primeira etapa +500" in texto
    assert "segunda etapa +220" in texto
    assert "Dias restantes: <b>28</b>" in texto


# ── cliente kasane: contratos ─────────────────────────────────────────

def cliente_kasane(resposta):
    chamadas = []

    async def transport(url, headers, body, timeout_s):
        chamadas.append((url, headers, body))
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    api = KasaneEtapasApi(
        "https://kasane.exemplo", "chave-servico", transport=transport
    )
    return api, chamadas


def test_kasane_scarpe500_e_ffl220_contratos():
    payload = {"ok": True, "antes": 1000, "depois": 1500, "entrou": 500,
               "nick": "JogadorX", "erro": None, "incerto": False,
               "nao_configurado": False}
    api, chamadas = cliente_kasane((200, payload))
    r = asyncio.run(api.scarpe("123456789", 500, "bottg720:11:2026-12-15:scarpe500"))
    assert r.ok and r.entrou == 500
    url, headers, body = chamadas[0]
    assert url.endswith("/api/bottg/scarpe")
    assert headers["x-service-key"] == "chave-servico"
    assert body == {
        "id": "123456789", "quantidade": 500,
        "chave_idempotencia": "bottg720:11:2026-12-15:scarpe500",
    }
    r = asyncio.run(api.freefirelikes220("123456789", "chave-ffl"))
    assert r.ok
    url, _headers, body = chamadas[1]
    assert url.endswith("/api/bottg/freefirelikes220")
    assert body == {"id": "123456789", "chave_idempotencia": "chave-ffl"}


def test_kasane_userbot2000_contrato_e_scarpe2000_recusado_sem_chamar():
    payload = {"ok": True, "antes": 1220, "depois": 3220, "entrou": 2000,
               "nick": "JogadorX", "erro": None, "incerto": False,
               "nao_configurado": False}
    api, chamadas = cliente_kasane((200, payload))
    r = asyncio.run(api.userbot2000("123456789", "bottg2220:7:2026-12-15:userbot2000"))
    assert r.ok and r.entrou == 2000
    url, headers, body = chamadas[0]
    assert url.endswith("/api/bottg/userbot2000")
    assert headers["x-service-key"] == "chave-servico"
    assert body == {
        "id": "123456789",
        "chave_idempotencia": "bottg2220:7:2026-12-15:userbot2000",
    }
    # Scarpe 2000 não existe em nenhum produto do Bottg: recusa local.
    r = asyncio.run(api.scarpe("123456789", 2000, "qualquer"))
    assert not r.ok and r.falha_provada
    assert len(chamadas) == 1  # nenhuma chamada nova


@pytest.mark.parametrize("resposta,esperado", [
    ((401, {"ok": False}), "nao_configurado"),
    ((404, None), "nao_configurado"),
    ((200, {"ok": False, "nao_configurado": True, "incerto": False,
            "erro": "userbot não configurado"}), "nao_configurado"),
    ((500, {"ok": False}), "incerto"),
    ((200, {"ok": False, "incerto": True}), "incerto"),
    ((400, {"ok": False, "incerto": False, "entrou": 0}), "falha"),
])
def test_kasane_classificacao_fail_closed(resposta, esperado):
    api, _chamadas = cliente_kasane(resposta)
    r = asyncio.run(api.userbot2000("123456789", "chave"))
    if esperado == "nao_configurado":
        assert r.nao_configurado and not r.incerto
    elif esperado == "incerto":
        assert r.incerto and not r.falha_provada
    else:
        assert r.falha_provada


def test_kasane_sem_service_key_nao_configurado_sem_chamar():
    chamadas = []

    async def transport(url, headers, body, timeout_s):
        chamadas.append(url)
        return 200, {"ok": True}

    api = KasaneEtapasApi("https://kasane.exemplo", "", transport=transport)
    assert api.configured is False
    r = asyncio.run(api.scarpe("123456789", 500, "chave"))
    assert r.nao_configurado
    assert chamadas == []


# ── 2220: gate -> userbot2000, nunca Scarpe ───────────────────────────

def test_2220_gate_199_nao_chama_userbot_e_200_e_220_chamam_userbot2000():
    eventos = []

    async def reserva_fn(game_id, chave):
        eventos.append(f"reserva:{chave}")
        return EtapaResult(ok=True, status=200, antes=1000, depois=1199,
                           entrou=199, nick="JogadorX")

    async def userbot_fn(game_id, chave):
        eventos.append(f"userbot:{chave}")
        return etapa_ok(2000, 1220)

    async def main(reserva):
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        from app.services.autolike2220 import ensure_schema as ensure2220
        await ensure2220(conn)
        orq = Orquestrador2220(
            conn, reserva_fn=reserva, userbot_fn=userbot_fn,
            clock=lambda: AGORA,
        )
        sub = assinatura720(id=7, provider="reserva2220")
        resultado = await orq.executar_dia(sub, DATA)
        await conn.close()
        return resultado

    # Sem gate (Yosh 26/12): Reserva 199 continua pro 2.000 e desconta.
    resultado = asyncio.run(main(reserva_fn))
    assert resultado.status == "parcial"
    assert resultado.userbot_entrou == 2000
    assert resultado.total == 2199
    assert resultado.dia_descontado is True
    assert eventos == [
        "reserva:bottg2220:7:2026-12-15",
        "userbot:bottg2220:7:2026-12-15:userbot2000",
    ]

    eventos.clear()

    async def reserva200(game_id, chave):
        eventos.append(f"reserva:{chave}")
        return EtapaResult(ok=True, status=200, antes=1000, depois=1200,
                           entrou=200, nick="JogadorX")

    resultado = asyncio.run(main(reserva200))
    assert resultado.status == STATUS_ENTREGUE_2220
    assert resultado.userbot_entrou == 2000
    assert resultado.total == 2200
    assert eventos == [
        "reserva:bottg2220:7:2026-12-15",
        "userbot:bottg2220:7:2026-12-15:userbot2000",
    ]

    eventos.clear()

    async def reserva220(game_id, chave):
        eventos.append(f"reserva:{chave}")
        return EtapaResult(ok=True, status=200, antes=1000, depois=1220,
                           entrou=220, nick="JogadorX")

    resultado = asyncio.run(main(reserva220))
    assert resultado.status == STATUS_ENTREGUE_2220
    assert resultado.userbot_entrou == 2000
    assert resultado.total == 2220
    assert eventos == [
        "reserva:bottg2220:7:2026-12-15",
        "userbot:bottg2220:7:2026-12-15:userbot2000",
    ]
    assert not any("scarpe" in e for e in eventos)


def test_2220_userbot_nao_configurado_indisponivel_sem_descontar():
    dono = []

    async def reserva_fn(game_id, chave):
        return EtapaResult(ok=True, status=200, antes=1000, depois=1220,
                           entrou=220, nick="JogadorX")

    async def userbot_fn(game_id, chave):
        return EtapaResult(ok=False, status=200, nao_configurado=True,
                           erro="userbot não configurado")

    async def notify_owner(texto, resultado):
        dono.append(texto)

    async def main():
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        from app.services.autolike2220 import ensure_schema as ensure2220
        await ensure2220(conn)
        orq = Orquestrador2220(
            conn, reserva_fn=reserva_fn, userbot_fn=userbot_fn,
            notify_owner=notify_owner, clock=lambda: AGORA,
        )
        resultado = await orq.executar_dia(
            assinatura720(id=7, provider="reserva2220"), DATA
        )
        await conn.close()
        return resultado

    resultado = asyncio.run(main())
    assert resultado.status == STATUS_NC_2220
    assert resultado.dia_descontado is False
    assert len(dono) == 1


# ── menu / catálogo / checkout: 2000 fora, 720 dentro ─────────────────

def test_menu_comprar_720_2220_destaque_sem_2000_pt_es_en():
    from app.keyboards.inline import autolike_menu, products_menu

    for lang in ("pt", "es", "en"):
        for markup in (products_menu(lang), autolike_menu(lang)):
            callbacks = [b.callback_data for r in markup.inline_keyboard for b in r]
            labels = [b.text for r in markup.inline_keyboard for b in r]
            assert "shop:auto720" in callbacks
            assert "shop:auto2220" in callbacks
            assert "shop:likes2k" not in callbacks
            assert not any("2000" in label for label in labels)
    # Comprar mantém Passe/Diamantes, Presentes, VIP/Alugar, Revenda.
    callbacks = [
        b.callback_data
        for r in products_menu("pt").inline_keyboard for b in r
    ]
    for esperado in ("kp:cat:passe", "kp:menu",
                     "shop:vip", "shop:rent", "shop:reseller"):
        assert esperado in callbacks


def test_catalogo_720_preco14_disponibilidade_kasane_e_2000_removido(tmp_path):
    from app.catalog import resolve_products
    from app.config import load_config
    from app.database.db import Database

    async def main():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        config = load_config()
        await db.init_product_settings(config.products)
        sem_chave = await resolve_products(config, db)
        await db.set_owner_setting("BOTTG_SERVICE_KEY", "chave-teste")
        com_chave = await resolve_products(config, db)
        await db.close()
        return config, sem_chave, com_chave

    config, sem_chave, com_chave = asyncio.run(main())
    assert config.products["autolike720"].price == Decimal("14.00")
    assert config.products["autolike720"].delivery == "autolike720"
    # Sem BOTTG_SERVICE_KEY: 720/2220 indisponíveis (não vende).
    assert sem_chave["autolike720"].service_ready is False
    assert sem_chave["autolike2220"].service_ready is False
    # Com a chave: disponíveis mesmo sem LS_USUARIO/LS_SENHA
    # (campos do painel são opcionais; vazios = Scarpe via kasane).
    assert com_chave["autolike720"].service_ready is True
    assert com_chave["autolike2220"].service_ready is True
    # 2000 avulso: nunca vendável, mesmo com chave.
    assert com_chave["likes2k"].service_ready is False
    assert com_chave["likes2k"].available is False
    assert config.ls_usuario == ""
    assert config.ls_senha == ""


def test_checkout_720_dias_revendedor_e_likes2k_none(tmp_path):
    from app.config import load_config
    from app.database.db import Database
    from app.handlers import store

    async def main():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        config = load_config()
        await db.init_product_settings(config.products)
        await db.set_owner_setting("BOTTG_SERVICE_KEY", "chave-teste")
        normal = await store._checkout_details(db, config, 111, "autolike720", "7")
        await db.activate_reseller(222)
        revendedor = await store._checkout_details(db, config, 222, "autolike720", "7")
        removido = await store._checkout_details(db, config, 111, "likes2k", "")
        await db.close()
        return normal, revendedor, removido

    normal, revendedor, removido = asyncio.run(main())
    assert normal[0] == Decimal("98.00") and normal[3] == 7
    # Revendedor: desconto global existente (20%) sobre R$ 14/dia.
    assert revendedor[0] == Decimal("78.40")
    assert removido is None


def test_callback_antigo_2000_responde_removido_sem_cobrar(tmp_path):
    from app.config import load_config
    from app.database.db import Database
    from app.handlers import store

    class FakeMessage:
        animation = photo = document = video = None

        def __init__(self):
            self.edited = []
            self.answered = []

        async def edit_text(self, text, reply_markup=None, **kwargs):
            self.edited.append(text)
            return self

        async def answer(self, text, reply_markup=None, **kwargs):
            self.answered.append(text)
            return self

    class FakeQuery:
        def __init__(self, data):
            self.data = data
            self.from_user = SimpleNamespace(id=111, first_name="Cliente")
            self.message = FakeMessage()

        async def answer(self, text=None, show_alert=False):
            return None

    async def main():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        config = load_config()
        await db.init_product_settings(config.products)
        await db.credit_wallet(111, 5000, description="teste")
        q1 = FakeQuery("shop:likes2k")
        await store.shop_likes2k(q1, db, config)
        q2 = FakeQuery("paybal:likes2k")
        await store.checkout_balance(q2, db, config, delivery=None, ffhub_shop=None)
        saldo = await db.get_balance_cents(111)
        pedidos = await db.count_orders()
        await db.close()
        return q1, q2, saldo, pedidos

    q1, q2, saldo, pedidos = asyncio.run(main())
    assert "removido" in q1.message.edited[0]
    assert "removido" in q2.message.answered[0]
    assert saldo == 5000  # nada cobrado
    assert pedidos == 0


def test_preco_720_editavel_e_2000_removido_no_admin():
    from app.handlers.admin import PRODUCT_ALIASES

    assert PRODUCT_ALIASES["720"] == "autolike720"
    assert PRODUCT_ALIASES["2220"] == "autolike2220"


def test_ls_api_key_zero_no_codigo():
    import glob

    offenders = []
    for path in glob.glob("app/**/*.py", recursive=True) + ["bot.py"]:
        texto = open(path, encoding="utf8").read()
        if "LS_API_KEY" in texto:
            offenders.append(path)
    assert offenders == []


# ── banco: assinatura 720, recompra soma, boot remarca pra janela 06:10 ──

def test_db_720_recompra_soma_dias_e_boot_janela_0610(tmp_path):
    from app.database.db import BRAZIL_TZ, Database

    path = str(tmp_path / "bot.db")

    async def main():
        db = Database(path)
        await db.connect()
        sub1, merged1 = await db.create_autolike720_subscription(101, 7, "123456789", 7)
        sub2, merged2 = await db.create_autolike720_subscription(102, 7, "123456789", 3)
        sub3, merged3 = await db.create_autolike720_subscription(102, 7, "123456789", 3)
        row = await db.get_autolike_subscription(sub1)
        antes = row["next_send_at"]
        await db.close()
        db2 = Database(path)
        await db2.connect()
        depois = (await db2.get_autolike_subscription(sub1))["next_send_at"]
        await db2.close()
        return sub1, merged1, sub2, merged2, sub3, merged3, row, antes, depois

    sub1, merged1, sub2, merged2, sub3, merged3, row, antes, depois = asyncio.run(main())
    assert merged1 is False
    assert sub2 == sub1 and merged2 is True
    assert sub3 == sub1 and merged3 is False
    assert row["days_total"] == 10
    assert row["provider"] == "kasane720"
    assert depois == antes
    hora = datetime.fromtimestamp(depois, BRAZIL_TZ)
    assert (hora.hour, hora.minute) == (6, 10)


def test_meus_envios_720_plano_e_historico_etapas():
    from app.handlers.common import autolike_plan_label, format_my_sends, format_send_detail

    sub = assinatura720(nickname="JogadorX")
    assert autolike_plan_label(sub) == "Auto Like 720"
    texto, _markup = format_my_sends([sub], "pt", 0)
    assert "Auto Like 720" in texto
    assert "JogadorX" in texto
    history = [{
        "sent_at": int(AGORA.timestamp()), "likes_before": 1000,
        "likes_after": 1720, "likes_sent": 720,
        "stage1_sent": 500, "stage2_sent": 220,
    }]
    detalhe, _markup = format_send_detail(sub, history, "pt", 0)
    assert "AUTO LIKE 720" in detalhe
    assert "Primeira etapa: <b>+500</b>" in detalhe
    assert "Segunda etapa: <b>+220</b>" in detalhe
    assert "Total: <b>+720</b>" in detalhe


def test_owner_autolike_enxerga_720():
    from app.handlers.owner_autolike import PLAN_LABEL, _plan_label

    assert PLAN_LABEL["kasane720"] == "720"
    assert _plan_label({"provider": "kasane720"}) == "720"
    assert _plan_label({"provider": "reserva2220"}) == "2220"


# ── pedido antigo 2000 pago pendente: entrega via userbot2000 ─────────

def test_legado_2000_pago_pendente_entrega_userbot2000_sem_duplicar(tmp_path):
    from app.database.db import Database
    from app.handlers.paid_autolike import Like2kFailure, deliver_likesystem_2k

    class FakeBot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, reply_markup=None, **kw):
            self.messages.append((int(chat_id), text))
            return SimpleNamespace(message_id=1)

    class FakeKasane:
        configured = True

        def __init__(self):
            self.chamadas = []

        async def userbot2000(self, game_id, chave):
            self.chamadas.append((game_id, chave))
            return EtapaResult(
                ok=True, status=200, antes=1000, depois=3000,
                entrou=2000, nick="JogadorX",
            )

        async def scarpe(self, *args):  # nunca pode ser chamado
            raise AssertionError("scarpe não entrega o legado 2000")

    async def main():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        order_id = await db.create_order(
            user_id=111, product_code="likes2k", game_id="123456789",
            amount="14.00", paid_with="pix",
        )
        await db.update_order_status(order_id, "reserved")
        order = await db.get_order(order_id)
        kasane = FakeKasane()
        receipt = await deliver_likesystem_2k(FakeBot(), db, kasane, order)
        status = (await db.get_order(order_id))["status"]
        with pytest.raises(Like2kFailure):
            await deliver_likesystem_2k(FakeBot(), db, kasane, order)
        await db.close()
        return receipt, status, kasane.chamadas

    receipt, status, chamadas = asyncio.run(main())
    assert "COMPROVANTE — 2000 LIKES" in receipt
    assert status == "delivered"
    assert chamadas == [("123456789", f"bottg2k-legado:{chamadas[0][1].split(':')[-1]}")]
    assert len(chamadas) == 1  # segunda chamada não reenvia
