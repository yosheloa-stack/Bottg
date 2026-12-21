"""Manutenção do /like2 no Bottg (Yosh, 2026-12-20).

O handler responde manutenção e retorna antes de qualquer consulta de
acesso, consumo de crédito/slot VIP2, cobrança ou envio. Mocks apenas:
nenhum envio real.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.handlers import likes as likes_handler
from app.handlers.likes import cmd_like2


class _MensagemFake:
    def __init__(self):
        self.from_user = SimpleNamespace(id=123456789)
        self.bot = SimpleNamespace()
        self.respostas = []

    async def reply(self, texto, **kwargs):
        self.respostas.append((texto, kwargs))


class _DbFake:
    """Qualquer acesso ao banco é registrado e falha o teste."""

    def __init__(self):
        self.chamadas = []

    def __getattr__(self, nome):
        async def _registra(*args, **kwargs):
            self.chamadas.append(nome)
            raise AssertionError(f"db.{nome} não deveria ser chamado")

        return _registra


class _ApiFake:
    """Qualquer acesso à API de envio é registrado e falha o teste."""

    def __init__(self):
        self.chamadas = []

    def __getattr__(self, nome):
        self.chamadas.append(nome)
        raise AssertionError(f"api.{nome} não deveria ser acessado")


@pytest.mark.parametrize("args", ["12345678", "", None])
def test_like2_manutencao_sem_consumo_nem_envio(monkeypatch, args):
    async def _owner_nao_deveria_rodar(*a, **kw):
        raise AssertionError("resolve_owner_id não deveria ser chamado")

    monkeypatch.setattr(
        likes_handler, "resolve_owner_id", _owner_nao_deveria_rodar
    )
    mensagem = _MensagemFake()
    db = _DbFake()
    api = _ApiFake()

    asyncio.run(
        cmd_like2(
            mensagem,
            SimpleNamespace(args=args),
            db,
            SimpleNamespace(),
            api,
            SimpleNamespace(),
        )
    )

    assert len(mensagem.respostas) == 1
    texto, _kwargs = mensagem.respostas[0]
    assert "like2 está em manutenção" in texto
    assert "Nenhum like foi enviado" in texto
    assert "nada foi descontado" in texto
    # Zero consulta/consumo de crédito ou slot VIP2 e zero envio.
    assert db.chamadas == []
    assert api.chamadas == []
