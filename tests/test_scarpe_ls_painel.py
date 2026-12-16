"""Scarpe/Like System no Painel do dono (Yosh 2026-12-16).

Campos LS_USUARIO/LS_SENHA em Chaves e URLs, mascarados, mensagem
apagada; preenchidos a etapa Scarpe 500 do 720 roda direto no painel
Like System, vazios cai pra kasane (zero-config). Sem envio real.
"""
import asyncio

from app.handlers import owner_panel
from app.services.kasane_etapas import EtapaResult
from app.services.likesystem import LikeSystemResult
from app.services.scarpe720 import Scarpe720Api


def test_campos_ls_no_painel_com_scarpe_visivel():
    assert owner_panel.KEYS["ls_usuario"][0] == "LS_USUARIO"
    assert owner_panel.KEYS["ls_senha"][0] == "LS_SENHA"
    assert "Scarpe" in owner_panel.KEYS["ls_usuario"][1]
    assert "Scarpe" in owner_panel.KEYS["ls_senha"][1]
    assert "Like System" in owner_panel.KEYS["ls_usuario"][1]
    # Ajuda do 720 cita a fonte e os campos do painel.
    ajuda = owner_panel.MAIN_HELP["autolike720"]
    assert "Scarpe 500" in ajuda and "Chaves e URLs" in ajuda
    # Máscara nunca mostra pedaço do valor.
    assert owner_panel._mask("segredo-teste") == "definida"
    assert owner_panel._mask("") == "não definida"


class _LocalFake:
    def __init__(self, *, configured=True, resultado=None, perfis=None):
        self._configured = configured
        self.resultado = resultado
        self.perfis = list(perfis or [])
        self.envios = []
        self.usuario = None
        self.senha = None

    @property
    def configured(self):
        return self._configured

    def set_usuario(self, value):
        self.usuario = value
        self._configured = bool(value and self.senha)

    def set_senha(self, value):
        self.senha = value
        self._configured = bool(self.usuario and value)

    async def player_info(self, uid, region="BR"):
        liked, nick = self.perfis.pop(0) if self.perfis else (None, None)
        if liked is None:
            return LikeSystemResult(ok=False, status=0, error="sem perfil")
        return LikeSystemResult(
            ok=True, status=200,
            data={"basicInfo": {"liked": liked, "nickname": nick}},
        )

    async def send_likes(self, uid, *, amount=2000, region="BR"):
        self.envios.append((uid, amount))
        return self.resultado


class _KasaneFake:
    configured = True

    def __init__(self):
        self.chamadas = []

    async def scarpe(self, game_id, quantidade, chave):
        self.chamadas.append((game_id, quantidade, chave))
        return EtapaResult(
            ok=True, status=200, antes=1000, depois=1500, entrou=500,
            nick="Kasane",
        )


def test_vazio_cai_pra_kasane_zero_config():
    local = _LocalFake(configured=False)
    kasane = _KasaneFake()
    api = Scarpe720Api(local, kasane)
    r = asyncio.run(api.scarpe("123456789", 500, "chave-1"))
    assert r.ok and r.entrou == 500
    assert kasane.chamadas == [("123456789", 500, "chave-1")]
    assert local.envios == []


def test_preenchido_usa_painel_local_medido():
    local = _LocalFake(
        resultado=LikeSystemResult(
            ok=True, status=200,
            data={"likes_sent": 500, "player_nickname": "Nick"},
        ),
        perfis=[(1000, "Nick"), (1500, "Nick")],
    )
    kasane = _KasaneFake()
    api = Scarpe720Api(local, kasane)
    r = asyncio.run(api.scarpe("123456789", 500, "chave-2"))
    assert r.ok and (r.antes, r.depois, r.entrou) == (1000, 1500, 500)
    assert r.nick == "Nick"
    assert local.envios == [("123456789", 500)]
    assert kasane.chamadas == []


def test_login_recusado_nao_cai_pra_kasane():
    local = _LocalFake(
        resultado=LikeSystemResult(
            ok=False, status=200, credencial=True,
            error="O painel recusou o login (HTTP 200).",
        ),
        perfis=[(None, None), (None, None)],
    )
    kasane = _KasaneFake()
    api = Scarpe720Api(local, kasane)
    r = asyncio.run(api.scarpe("123456789", 500, "chave-3"))
    assert not r.ok and not r.incerto and not r.nao_configurado
    assert "Chaves e URLs" in (r.erro or "")
    assert kasane.chamadas == []


def test_incerto_local_nao_redispara_na_kasane():
    local = _LocalFake(
        resultado=LikeSystemResult(
            ok=False, status=0, incerto=True,
            data={"likes_sent": 0},
            error="não confirmou",
        ),
        perfis=[(1000, "Nick"), (1000, "Nick")],
    )
    kasane = _KasaneFake()
    api = Scarpe720Api(local, kasane)
    r = asyncio.run(api.scarpe("123456789", 500, "chave-4"))
    assert not r.ok and r.incerto
    assert kasane.chamadas == []


def test_apply_key_live_ls_sem_expor_valor():
    local = _LocalFake(configured=False)
    api = Scarpe720Api(local, _KasaneFake())
    asyncio.run(owner_panel._apply_key_live(
        "ls_usuario", "usuario-teste", {"scarpe720": api}
    ))
    asyncio.run(owner_panel._apply_key_live(
        "ls_senha", "senha-teste", {"scarpe720": api}
    ))
    assert api.local_configurado
    asyncio.run(owner_panel._apply_key_live(
        "ls_senha", "", {"scarpe720": api}
    ))
    assert not api.local_configurado
