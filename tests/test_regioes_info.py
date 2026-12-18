"""Regiões + verificação de ID (Yosh 2026-12-17).

Todas as regiões menos Rússia e Índia; confirmação com nick/região/
nível/likes pela info própria via kasane; comprovante de ativação com
nick, nível, ID e total de dias. Mock total: sem rede/envio real.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")
os.environ.setdefault("LIKES_API_KEY", "teste-mock")

from app.autolike_report import activation_text
from app.handlers.paid_autolike import (
    REGIOES_DECLARAVEIS,
    _confirmacao_ativacao,
)
from app.services.kasane_etapas import (
    InfoResult,
    KasaneEtapasApi,
    regiao_bloqueada,
)


def _info(regiao, **kw):
    return InfoResult(
        encontrado=True, nick="Joker", regiao=regiao, nivel=55,
        likes=1234, bloqueada=regiao_bloqueada(regiao), **kw,
    )


def _callbacks(markup):
    return [
        b.callback_data
        for row in markup.inline_keyboard
        for b in row
        if b.callback_data
    ]


def test_br_e_estrangeira_confirmam_com_nick_regiao_nivel_likes():
    for regiao in ("BR", "SAC", "NA", "ME", "EU"):
        texto, markup = _confirmacao_ativacao(10, "639569352", _info(regiao), "pt")
        assert "Joker" in texto
        assert "639569352" in texto
        assert regiao in texto
        assert "55" in texto
        assert "1.234" in texto
        assert "menos Rússia e Índia" in texto
        assert f"alreg:10:{regiao}" in _callbacks(markup)


def test_russia_e_india_bloqueiam_sem_ativar():
    for regiao in ("RU", "CIS", "IND", "IN"):
        texto, markup = _confirmacao_ativacao(10, "639569352", _info(regiao), "pt")
        assert "Região não atendida" in texto
        assert not any(c.startswith("alreg:") for c in _callbacks(markup))


def test_id_inexistente_sem_ativar():
    texto, markup = _confirmacao_ativacao(
        10, "639569352", InfoResult(encontrado=False), "es"
    )
    assert "ID no encontrado" in texto
    assert not any(c.startswith("alreg:") for c in _callbacks(markup))


def test_info_fora_do_ar_tentar_de_novo_ou_declarar_regiao():
    texto, markup = _confirmacao_ativacao(
        10, "639569352", InfoResult(indisponivel=True), "en"
    )
    assert "Could not check" in texto
    callbacks = _callbacks(markup)
    assert "alinfo:10" in callbacks
    for regiao in REGIOES_DECLARAVEIS:
        assert f"alreg:10:{regiao}:manual" in callbacks
    assert not any(
        c.endswith(":manual") and c.split(":")[2] in {"RU", "CIS", "IND", "IN"}
        for c in callbacks
    )


def test_comprovante_ativacao_completo_e_sem_inventar():
    texto = activation_text(
        plan="2220 LIKE", uid="639569352", region="SAC", days=8,
        per_send="2.220 likes", nickname="Joker", level=55,
        likes_before=1234,
    )
    for trecho in (
        "2.220 likes/dia", "Joker", "639569352", "Nível: <b>55</b>", "SAC",
        "<b>8 dias</b> restantes", "Likes agora: <b>1.234</b>",
    ):
        assert trecho in texto
    sem_info = activation_text(
        plan="220 LIKE", uid="639569352", region="BR", days=7,
        per_send="220 likes",
    )
    assert "Nível" not in sem_info
    assert "Likes agora" not in sem_info
    assert "<b>7 dias</b> restantes" in sem_info


def test_info_via_kasane_e_regiao_nas_etapas():
    chamadas = []

    async def transport(url, headers, body, timeout):
        chamadas.append((url, body))
        if url.endswith("/api/bottg/info"):
            return 200, {
                "ok": True, "encontrado": True, "nick": "Joker",
                "regiao": "SAC", "nivel": 55, "likes": 1234,
                "bloqueada": False, "indisponivel": False,
            }
        return 200, {
            "ok": True, "antes": 100, "depois": 320, "entrou": 220,
            "nick": "Joker", "incerto": False, "nao_configurado": False,
        }

    api = KasaneEtapasApi(
        "https://kasane.exemplo", "chave-teste", transport=transport
    )

    async def rodar():
        info = await api.info("639569352")
        assert info.encontrado and info.regiao == "SAC"
        assert info.nick == "Joker" and info.nivel == 55
        etapa = await api.freefirelikes220("639569352", "k1", region="SAC")
        assert etapa.ok
        scarpe = await api.scarpe("639569352", 500, "k2", region="SAC")
        assert scarpe.ok

    asyncio.run(rodar())
    corpos = [body for _url, body in chamadas]
    assert corpos[0] == {"id": "639569352"}
    assert corpos[1]["regiao"] == "SAC"
    assert corpos[2]["regiao"] == "SAC"
    assert corpos[2]["quantidade"] == 500


def test_info_kasane_antiga_404_vira_indisponivel():
    async def transport(url, headers, body, timeout):
        return 404, {"ok": False}

    api = KasaneEtapasApi(
        "https://kasane.exemplo", "chave-teste", transport=transport
    )
    info = asyncio.run(api.info("639569352"))
    assert info.indisponivel and not info.encontrado
