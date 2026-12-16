"""Mocks globais: nenhum teste bate na rede.

O status da kasane (POST /api/bottg/status) é mockado como tudo
configurado; testes de indisponibilidade sobrescrevem o fetch.
"""
import pytest

from app import catalog


@pytest.fixture(autouse=True)
def _kasane_status_mock(monkeypatch):
    async def _tudo_configurado(base_url, service_key):
        return {
            "reserva": True,
            "scarpe": True,
            "freefirelikes": True,
            "userbot": True,
            "ffhub": True,
            "produtos": True,
        }

    monkeypatch.setattr(catalog, "_fetch_kasane_status", _tudo_configurado)
    catalog._status_cache.clear()
    yield
    catalog._status_cache.clear()
