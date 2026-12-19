"""Yosh 19/12: recibo um item por linha, aviso 2220 com dias, relatório
com 220/500/720/2.220."""
import asyncio
from datetime import datetime

from app.autolike_report import BRAZIL_TZ, autolike_layout_text, build_daily_report
from app.services.autolike2220 import Resultado2220, texto_aviso_dono


def test_recibo_like_um_item_por_linha():
    t = autolike_layout_text(
        title="LIKE SEND SUCCESS", nickname="JOKER", uid="181968177",
        region="BR", sent=185, before=1000, after=1185, done=1, total=1,
    )
    linhas = t.splitlines()
    assert any("Nick:" in l and "JOKER" in l for l in linhas)
    assert any("ID:" in l and "181968177" in l for l in linhas)
    assert any(l.strip().endswith("Antes: <b>1.000</b>") or "Antes: <b>1.000</b>" in l for l in linhas)
    assert any("Depois: <b>1.185</b>" in l for l in linhas)
    assert any("Total recebido: <b>+185</b>" in l for l in linhas)
    # Antes e depois nunca na mesma linha.
    assert not any("Antes" in l and "Depois" in l for l in linhas)


def test_aviso_dono_2220_com_dias_e_motivo_claro():
    contratado = int(datetime(2026, 12, 10, 12, 0, tzinfo=BRAZIL_TZ).timestamp())
    r = Resultado2220(
        status="parcial", subscription_id=120, data_brt="2026-12-19",
        game_id="250764137", nick="RUBICON", antes=50392,
        reserva_entrou=220, scarpe_entrou=1859, total=2079, depois=52471,
        dias_restantes=4, dia_descontado=True,
        motivo="parcial_1859_de_2000",
        contratado_em=contratado, dias_contratados=10, dias_descontados=6,
    )
    t = texto_aviso_dono(r)
    assert "Contratado em: <b>10/12/2026</b>" in t
    assert "Dias contratados: <b>10</b>" in t
    assert "Dias já descontados: <b>6</b>" in t
    assert "Dias restantes: <b>4</b>" in t
    assert "Vencimento estimado: <b>23/12/2026</b>" in t
    assert "parcial_1859" not in t
    assert "Entrega parcial: entraram 1.859 de 2.000" in t


class _DbFake:
    async def autolike_daily_summary(self, start, end):
        return {
            "autosystem": {"sends": 2, "uids": 2, "likes": 440},
            "ffhub": {"sends": 1, "uids": 1, "likes": 500},
            "kasane720": {"sends": 3, "uids": 3, "likes": 2160},
            "reserva2220": {"sends": 8, "uids": 8, "likes": 16640},
        }


def test_relatorio_todas_modalidades():
    dia = datetime(2026, 12, 18, 12, 0, tzinfo=BRAZIL_TZ)
    t = asyncio.run(build_daily_report(_DbFake(), dia))
    for rotulo in ("AUTO LIKE 220", "AUTO LIKE 500", "AUTO LIKE 720",
                   "AUTO LIKE 2.220"):
        assert rotulo in t
    assert "TOTAL ENVIOS 14" in t
    assert "+19.740" in t
