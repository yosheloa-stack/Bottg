""" /info na info própria kasane (Yosh 18/12): sem legado externo.

Mock total: transport injetado, nenhuma rede. Prova rota
POST /api/bottg/info, timeout curto (8s, era 90s/legado 35s), cache
30s na segunda consulta e tempo_ms medido.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("BOT_TOKEN", "123456:teste-mock")
os.environ.setdefault("LIKES_API_KEY", "teste-mock")

from app.handlers.info import _format_info
from app.services.kasane_etapas import TIMEOUT_INFO_S, InfoResult, KasaneEtapasApi


def test_info_propria_rota_timeout_cache_tempo():
    chamadas = []

    async def transport(url, headers, body, timeout):
        chamadas.append((url, body, timeout))
        return 200, {
            "ok": True, "encontrado": True, "nick": "Joker",
            "regiao": "BR", "nivel": 55, "likes": 1234,
            "bloqueada": False, "indisponivel": False,
        }

    api = KasaneEtapasApi(
        "https://kasane.exemplo", "chave-teste", transport=transport
    )

    async def rodar():
        primeira = await api.info("813856263")
        segunda = await api.info("813856263")
        return primeira, segunda

    primeira, segunda = asyncio.run(rodar())
    assert primeira.encontrado and primeira.nick == "Joker"
    assert primeira.tempo_ms is not None and primeira.tempo_ms >= 0
    assert segunda.encontrado and segunda.tempo_ms is not None
    # Segunda veio do cache: uma chamada só, na rota própria, timeout 8s.
    assert len(chamadas) == 1
    url, body, timeout = chamadas[0]
    assert url.endswith("/api/bottg/info")
    assert body == {"id": "813856263"}
    assert timeout == TIMEOUT_INFO_S == 8.0


def test_format_info_sem_inventar_e_escapa_nick():
    texto = _format_info(
        "813856263",
        InfoResult(encontrado=True, nick="<b>X</b>", regiao="BR",
                   nivel=55, likes=1234),
    )
    assert "&lt;b&gt;X&lt;/b&gt;" in texto
    assert "813856263" in texto and "55" in texto and "1.234" in texto
    assert "Ranking" not in texto and "Clã" not in texto
    vazio = _format_info("813856263", InfoResult(encontrado=True))
    assert "—" in vazio
