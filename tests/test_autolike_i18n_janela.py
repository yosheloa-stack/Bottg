"""Localização das telas de Auto Like (janela + 'Meus envios') em ES/EN.

Regressão do bug em que a linha do horário / acompanhamento do 2220/720
saía em português pra cliente estrangeira: o store.py concatenava as duas
frases numa linha só e o tradutor (linha-a-linha, ancorado) nunca casava.
Agora cada frase fica em sua própria linha e tem entrada de tradução.
"""
from __future__ import annotations

from pathlib import Path

from app.textfilter import translate

# Linhas exatas que as telas de Auto Like mandam pro cliente (store.py e
# paid_autolike.py), uma por linha.
LINHAS_CLIENTE = [
    "Envio diário automático às <b>04:10</b> (horário de Brasília).",
    "Envio diário automático às <b>06:10</b> (horário de Brasília).",
    "Envio diário às <b>04:10</b> (horário de Brasília).",
    "Envio diário às <b>06:10</b> (horário de Brasília).",
    "Acompanhe cada envio, com antes e depois, em <b>Meus envios</b>.",
    "Acompanhe cada envio em <b>Meus envios</b>.",
]


def test_linhas_das_telas_autolike_traduzem_es_en():
    for linha in LINHAS_CLIENTE:
        for lang in ("es", "en"):
            out = translate(linha, lang)
            assert out != linha, f"sem tradução {lang}: {linha!r}"
            assert "horário de Brasília" not in out, (lang, linha)
            assert "Acompanhe" not in out, (lang, linha)


def test_store_e_paid_quebram_a_linha_do_horario():
    # Guarda contra re-concatenar as duas frases: se voltarem pra mesma
    # linha, o tradutor ancorado não casa e a cliente ES/EN vê PT.
    store = Path("app/handlers/store.py").read_text(encoding="utf8")
    paid = Path("app/handlers/paid_autolike.py").read_text(encoding="utf8")
    assert '(horário de Brasília). "' not in store
    assert '(horário de Brasília). "' not in paid
