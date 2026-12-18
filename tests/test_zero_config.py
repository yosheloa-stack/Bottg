"""Zero-configuração (Yosh 2026-12-15 20:28/20:31): produto nenhum nasce
indisponível por chave local faltando nem preço/estoque 0.

Fontes finais: 220 = kasane freefirelikes220 (Auto Like System);
500 = kasane ffhub500 (~500-1.000 medido); 720 = Scarpe 500 +
FreeFireLikes 220; 2220 = Reserva 220 + userbot FFD 2.000;
Passe/Diamantes/Presentes/Snickers = Loja kasane; 2000 avulso removido.
Sem envio real: status e etapas são mocks.
"""
import asyncio
from decimal import Decimal

from app import catalog
from app.catalog import resolve_products
from app.config import load_config
from app.database.db import Database
from app.services.kasane_etapas import (
    EtapaResult,
    Kasane220Api,
    Kasane500Api,
    KasaneEtapasApi,
)

TUDO_TRUE = {
    "reserva": True, "scarpe": True, "freefirelikes": True,
    "userbot": True, "ffhub": True, "produtos": True,
}


def _status(monkeypatch, configurado):
    async def fake(base_url, service_key):
        return configurado

    monkeypatch.setattr(catalog, "_fetch_kasane_status", fake)
    catalog._status_cache.clear()


def _resolve(tmp_path, *, com_chave=True, ajustes=None):
    async def main():
        db = Database(str(tmp_path / "bot.db"))
        await db.connect()
        config = load_config()
        await db.init_product_settings(config.products)
        if com_chave:
            await db.set_owner_setting("BOTTG_SERVICE_KEY", "chave-teste")
        for coro in (ajustes or []):
            await coro(db)
        resolved = await resolve_products(config, db)
        await db.close()
        return config, resolved

    return asyncio.run(main())


def test_precos_padrao_maior_que_zero():
    config = load_config()
    esperado = {
        "autolike220": "0.60", "autolike500": "2.00",
        "autolike720": "14.00", "autolike2220": "14.00",
        "vip_access": "15.00", "bot_rental": "20.00",
        "reseller_access": "50.00", "snickers": "5.00",
        "dima_200": "8.50", "dima_620": "20.00", "dima_22400": "595.00",
    }
    for code, preco in esperado.items():
        assert config.products[code].price == Decimal(preco), code
    # Texto honesto do 500: 500 a 1.000, nunca 500 exato.
    assert "500 a 1.000" in config.products["autolike500"].description


def test_tudo_disponivel_sem_chave_local(tmp_path, monkeypatch):
    _status(monkeypatch, dict(TUDO_TRUE))
    _, r = _resolve(tmp_path)
    for code in ("autolike220", "autolike500", "autolike720",
                 "autolike2220", "vip_access", "bot_rental",
                 "reseller_access", "balance_topup"):
        assert r[code].available, (code, r[code].motivo_indisponivel)
        assert r[code].motivo_indisponivel == ""
    # Legado fora da venda com motivo exato; venda é a Loja kasane.
    for code in ("passe", "gift", "snickers", "dima_200", "like2_single"):
        assert not r[code].available
        assert "Loja de produtos" in r[code].motivo_indisponivel, code
    assert r["likes2k"].motivo_indisponivel == "Produto removido da venda"


def test_status_kasane_bloqueia_so_a_etapa_certa(tmp_path, monkeypatch):
    _status(monkeypatch, {**TUDO_TRUE, "ffhub": False})
    _, r = _resolve(tmp_path)
    assert not r["autolike500"].available
    assert "kasane nao_configurado: FFHub 500" in r["autolike500"].motivo_indisponivel
    assert r["autolike220"].available and r["autolike2220"].available

    _status(monkeypatch, {**TUDO_TRUE, "freefirelikes": False})
    _, r = _resolve(tmp_path)
    assert not r["autolike220"].available
    assert not r["autolike720"].available
    assert "FreeFireLikes 220" in r["autolike220"].motivo_indisponivel
    assert r["autolike500"].available and r["autolike2220"].available

    _status(monkeypatch, {**TUDO_TRUE, "userbot": False})
    _, r = _resolve(tmp_path)
    assert not r["autolike2220"].available
    assert "Userbot 2.000" in r["autolike2220"].motivo_indisponivel
    assert r["autolike720"].available


def test_sem_bottg_key_motivo_exato_e_vip_livre(tmp_path, monkeypatch):
    _status(monkeypatch, dict(TUDO_TRUE))
    _, r = _resolve(tmp_path, com_chave=False)
    for code in ("autolike220", "autolike500", "autolike720", "autolike2220"):
        assert not r[code].available
        assert "BOTTG_SERVICE_KEY" in r[code].motivo_indisponivel, code
    for code in ("vip_access", "bot_rental", "reseller_access"):
        assert r[code].available, code


def test_preco_banco_preservado_zero_cai_no_padrao_estoque_motivo(
    tmp_path, monkeypatch
):
    _status(monkeypatch, dict(TUDO_TRUE))

    async def preco_definido(db):
        await db.set_price("autolike500", "9.99")

    _, r = _resolve(tmp_path, ajustes=[preco_definido])
    assert r["autolike500"].price == Decimal("9.99")
    assert r["autolike500"].available

    async def preco_zero(db):
        await db.set_price("autolike500", "0.00")
        await db.set_price("vip_access", "0.00")

    _, r = _resolve(tmp_path, ajustes=[preco_zero])
    assert r["autolike500"].price == Decimal("2.00")
    assert r["vip_access"].price == Decimal("15.00")
    assert r["autolike500"].available and r["vip_access"].available

    async def estoque_zero(db):
        await db.set_stock("vip_access", 0)

    _, r = _resolve(tmp_path, ajustes=[estoque_zero])
    assert not r["vip_access"].available
    assert "estoque 0" in r["vip_access"].motivo_indisponivel


def test_status_desconhecido_nao_bloqueia(tmp_path, monkeypatch):
    _status(monkeypatch, None)
    _, r = _resolve(tmp_path)
    assert r["autolike220"].available
    assert r["autolike500"].available
    assert r["autolike2220"].available


def test_status_client_parse_booleanos():
    chamadas = []

    async def transport(url, headers, body, timeout):
        chamadas.append((url, body))
        return 200, {"ok": True, "configurado": {**TUDO_TRUE, "ffhub": False}}

    api = KasaneEtapasApi("https://kasane.exemplo", "chave", transport=transport)
    status = asyncio.run(api.status())
    assert status["ffhub"] is False
    assert status["freefirelikes"] is True
    assert chamadas[0][0].endswith("/api/bottg/status")
    assert chamadas[0][1] == {}


class _EtapasFake:
    configured = True

    def __init__(self, resultado):
        self.resultado = resultado
        self.chamadas = []

    async def freefirelikes220(self, game_id, chave):
        self.chamadas.append(("freefirelikes220", game_id, chave))
        return self.resultado

    async def ffhub500(self, game_id, chave):
        self.chamadas.append(("ffhub500", game_id, chave))
        return self.resultado


def test_adapter220_freefirelikes_medido_e_chave():
    fake = _EtapasFake(EtapaResult(
        ok=True, status=200, antes=1000, depois=1215, entrou=220, nick="Yosh",
    ))
    api = Kasane220Api(fake)
    assert api.enabled
    result = asyncio.run(api.send_like(
        "12345678", quantity=220, region="BR",
        chave_idempotencia="bottg220:7:2026-12-15",
    ))
    assert fake.chamadas == [("freefirelikes220", "12345678", "bottg220:7:2026-12-15")]
    assert result.ok
    # Recibo só medido: menor entre entrou (220) e delta (215).
    assert result.data["likes_sent"] == 215
    assert result.data["likes_before"] == 1000
    assert result.data["likes_after"] == 1215


def test_adapter500_ffhub_medido_899_nunca_500_exato():
    fake = _EtapasFake(EtapaResult(
        ok=True, status=200, antes=5000, depois=5899, entrou=899, nick="Yosh",
    ))
    api = Kasane500Api(fake)
    result = asyncio.run(api.send_paid_likes(
        "12345678", chave_idempotencia="bottg500:7:2026-12-15",
    ))
    assert fake.chamadas == [("ffhub500", "12345678", "bottg500:7:2026-12-15")]
    assert result.ok and result.data["likes_sent"] == 899


def test_adapter_incerto_status0_e_nao_configurado_503():
    incerto = Kasane220Api(_EtapasFake(EtapaResult(
        ok=False, status=0, incerto=True, erro="timeout",
    )))
    result = asyncio.run(incerto.send_like("12345678"))
    assert not result.ok and result.status == 0
    assert result.data["probably_sent"] is True

    sem_config = Kasane500Api(_EtapasFake(EtapaResult(
        ok=False, status=200, nao_configurado=True, erro="sem chave",
    )))
    result = asyncio.run(sem_config.send_paid_likes("12345678"))
    assert not result.ok and result.status == 503
    assert result.data["nao_configurado"] is True

    # ok sem contador não prova entrega: incerto, sem retry.
    sem_contador = Kasane500Api(_EtapasFake(EtapaResult(ok=True, status=200)))
    result = asyncio.run(sem_contador.send_paid_likes("12345678"))
    assert not result.ok and result.status == 0


def test_menu_passe_presentes_loja_kasane():
    from app.handlers.extra_shop import more_menu
    from app.keyboards.inline import products_menu

    callbacks = [
        b.callback_data
        for row in products_menu("pt").inline_keyboard for b in row
    ]
    assert "kp:cat:passe" in callbacks
    assert "kp:menu" in callbacks
    assert "nav:v2:passe" not in callbacks
    assert "shop:more" not in callbacks
    old = [b.callback_data for row in more_menu().inline_keyboard for b in row]
    assert not any(cb.startswith("xs:") for cb in old)
    assert "kp:presentes" in old
