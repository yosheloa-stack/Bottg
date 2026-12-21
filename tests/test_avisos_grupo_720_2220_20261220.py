"""Aviso de entrega 720/2.220 no grupo + relatório de hoje (Yosh 20/12)."""
from pathlib import Path

from app.autolike_report import (
    REPORT_TODAY_GROUP_DATE,
    autolike_layout_text,
)

ROOT = Path(__file__).resolve().parents[1]


def test_anuncio_720_2220_total_only():
    for plano, total in (("720 LIKE", 720), ("2.220 LIKE", 2084)):
        texto = autolike_layout_text(
            plan=plano, nickname="JOKER", uid="181968177", region="BR",
            sent=total, before=406080, after=406080 + total,
            done=3, total=10,
        )
        assert f"+{total:,}".replace(",", ".") in texto
        for proibido in ("Reserva", "Scarpe", "FreeFireLikes", "FFHub",
                         "etapa", "userbot"):
            assert proibido.lower() not in texto.lower()


def test_notify_1301_anuncia_no_grupo():
    bot_py = (ROOT / "bot.py").read_text(encoding="utf-8")
    trecho = bot_py.split("async def _notify_1301_client", 1)[1]
    trecho = trecho.split("async def _notify_1301_owner", 1)[0]
    assert "announce_autolike_layout" in trecho
    assert "dia_descontado" in trecho
    assert "notify_chat_id\") is None" in trecho


def test_relatorio_hoje_uma_vez():
    assert REPORT_TODAY_GROUP_DATE == "2026-12-20"
    fonte = (ROOT / "app" / "autolike_report.py").read_text(encoding="utf-8")
    assert "REPORT_TODAY_GROUP_SETTING" in fonte
    assert "(REPORT_HOUR, REPORT_MINUTE)" in fonte
