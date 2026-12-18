"""Scarpe 2K (porte da kasane): login, envio, fila serial e devolução."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.services.likesystem import LikeSystemScarpe


class PainelFake:
    """Painel Like System falso: login, check_player e send_likes."""

    def __init__(self, *, login_ok=True, send=None, check_likes=1000):
        self.login_ok = login_ok
        self.send = send or (200, {"success": True, "real_likes_sent": 2131,
                                   "report_url": "https://x/report/1?token=abc"})
        self.check_likes = check_likes
        self.calls: list[tuple[str, str]] = []
        self.ativos = 0
        self.max_ativos = 0

    async def __call__(self, metodo, caminho, form, ajax, cookies):
        self.calls.append((metodo, caminho))
        if caminho == "/login" and metodo == "GET":
            return 200, '<form id="loginForm">', None, ["session=ini; Path=/"]
        if caminho == "/login":
            if self.login_ok:
                return 302, "", "/user", ["session=abc; Path=/"]
            return 200, '<input name="password">', None, []
        if caminho == "/user/check_player":
            return 200, json.dumps({"basicInfo": {
                "accountId": form["uid"], "nickname": "JogadorX",
                "liked": self.check_likes, "level": 60,
            }}), None, []
        if caminho == "/user/send_likes":
            self.ativos += 1
            self.max_ativos = max(self.max_ativos, self.ativos)
            await asyncio.sleep(0.02)
            self.ativos -= 1
            status, corpo = self.send
            texto = corpo if isinstance(corpo, str) else json.dumps(corpo)
            return status, texto, None, []
        return 404, "{}", None, []


def cliente(painel, usuario="dono", senha="segredo"):
    return LikeSystemScarpe("https://likesystem.squareweb.app",
                            usuario, senha, transport=painel)


def test_sem_credencial_nao_configurado():
    api = cliente(PainelFake(), usuario="", senha="")
    assert not api.configured
    r = asyncio.run(api.send_likes("123456789"))
    assert not r.ok and r.nao_configurado and not r.incerto


def test_login_recusado_e_credencial():
    api = cliente(PainelFake(login_ok=False))
    r = asyncio.run(api.send_likes("123456789"))
    assert not r.ok and r.credencial and not r.incerto


def test_envio_sucesso_numero_confirmado():
    painel = PainelFake()
    api = cliente(painel)
    r = asyncio.run(api.send_likes("123456789", amount=2000))
    assert r.ok and r.data["likes_sent"] == 2131
    assert ("POST", "/login") in painel.calls
    assert painel.calls[-1] == ("POST", "/user/send_likes")


def test_envio_recusado_definitivo():
    painel = PainelFake(send=(200, {"success": False, "message": "sem saldo"}))
    r = asyncio.run(cliente(painel).send_likes("123456789"))
    assert not r.ok and not r.incerto and r.error == "sem saldo"


def test_envio_524_incerto():
    painel = PainelFake(send=(524, "<html>timeout</html>"))
    r = asyncio.run(cliente(painel).send_likes("123456789"))
    assert not r.ok and r.incerto


def test_perfil_antes_depois():
    api = cliente(PainelFake(check_likes=5000))
    r = asyncio.run(api.player_info("123456789"))
    assert r.ok and r.data["basicInfo"]["liked"] == 5000
    assert r.data["basicInfo"]["nickname"] == "JogadorX"


def test_fila_serial_um_por_vez():
    painel = PainelFake()
    api = cliente(painel)

    async def tres():
        return await asyncio.gather(
            api.send_likes("111111111"),
            api.send_likes("222222222"),
            api.send_likes("333333333"),
        )

    resultados = asyncio.run(tres())
    assert all(r.ok for r in resultados)
    assert painel.max_ativos == 1


def test_sessao_vencida_reentra_uma_vez():
    painel = PainelFake()
    original = painel.__call__
    estado = {"venceu": False}

    async def transport(metodo, caminho, form, ajax, cookies):
        if caminho == "/user/send_likes" and not estado["venceu"]:
            estado["venceu"] = True
            painel.calls.append((metodo, caminho))
            return 200, '<input name="password">', None, []
        return await original(metodo, caminho, form, ajax, cookies)

    api = LikeSystemScarpe("https://likesystem.squareweb.app",
                           "dono", "segredo", transport=transport)
    r = asyncio.run(api.send_likes("123456789"))
    # Sessão vencida no POST de envio: NÃO repete o envio (pode ter
    # processado) — devolve incerto e reentra só pra próxima chamada.
    assert not r.ok and r.incerto
    envios = [c for c in painel.calls if c == ("POST", "/user/send_likes")]
    assert len(envios) == 1


class PainelSequencia(PainelFake):
    """Respostas de send_likes em sequência; registra amount pedido."""

    def __init__(self, respostas):
        super().__init__()
        self.respostas = list(respostas)
        self.amounts: list[int] = []

    async def __call__(self, metodo, caminho, form, ajax, cookies):
        if caminho == "/user/send_likes":
            self.calls.append((metodo, caminho))
            self.amounts.append(int(form["amount"]))
            status, corpo = self.respostas.pop(0)
            texto = corpo if isinstance(corpo, str) else json.dumps(corpo)
            return status, texto, None, []
        return await super().__call__(metodo, caminho, form, ajax, cookies)


def _ok500():
    return 200, {"success": True, "real_likes_sent": 500}


def test_2k_fecha_em_quatro_envios_de_500():
    painel = PainelSequencia([_ok500(), _ok500(), _ok500(), _ok500()])
    r = asyncio.run(cliente(painel).send_likes("123456789", amount=2000))
    assert r.ok and r.data["likes_sent"] == 2000 and r.data["envios"] == 4
    assert painel.amounts == [500, 500, 500, 500]


def test_2k_bloqueio_no_meio_devolve_parcial():
    painel = PainelSequencia([
        _ok500(), _ok500(),
        (200, {"success": False, "message": "limite atingido"}),
    ])
    r = asyncio.run(cliente(painel).send_likes("123456789", amount=2000))
    assert not r.ok and not r.incerto
    assert r.data["likes_sent"] == 1000 and r.data["parcial"] is True
    assert painel.amounts == [500, 500, 500]  # parou no bloqueio


def test_2k_incerto_no_meio_para_sem_reenviar():
    painel = PainelSequencia([_ok500(), (524, "<html>timeout</html>")])
    r = asyncio.run(cliente(painel).send_likes("123456789", amount=2000))
    assert not r.ok and r.incerto
    assert r.data["likes_sent"] == 500 and r.data["parcial"] is True
    assert len(painel.amounts) == 2


def test_2k_confirmando_menos_repete_ate_fechar():
    painel = PainelSequencia([
        (200, {"success": True, "real_likes_sent": 480}),
        _ok500(), _ok500(), _ok500(),
        (200, {"success": True, "real_likes_sent": 20}),
    ])
    r = asyncio.run(cliente(painel).send_likes("123456789", amount=2000))
    assert r.ok and r.data["likes_sent"] == 2000
    assert painel.amounts == [500, 500, 500, 500, 20]
