"""Cliente da Reserva 220 via kasane (contrato POST /api/bottg/reserva220).

A Reserva é a API Reserva do plano dos bots (Auto Like System, a mesma do
#like2 VIP do Botnovo) — NÃO é o Hublike. Nenhuma chave da Reserva atravessa
para o Bottg: quem chama a Reserva é a kasane, com a chave já configurada
lá. Daqui só sai o POST autenticado com a mesma service key da loja de
produtos (``x-service-key: BOTTG_SERVICE_KEY``, ver kasane_products.py).

A implementação vive em kasane_etapas.py, junto das outras etapas via
kasane (userbot2000, Scarpe 500 e FreeFireLikes 220), com a mesma classificação
fail-closed. Este módulo mantém os nomes históricos da Reserva.
"""
from __future__ import annotations

from app.services.kasane_etapas import (
    CAMINHO_RESERVA220,
    TIMEOUT_S_PADRAO,
    EtapaResult,
    KasaneEtapasApi,
    ReservaResult,
    Transport,
)

CAMINHO = CAMINHO_RESERVA220

__all__ = [
    "CAMINHO",
    "TIMEOUT_S_PADRAO",
    "EtapaResult",
    "KasaneEtapasApi",
    "ReservaKasaneApi",
    "ReservaResult",
    "Transport",
]


class ReservaKasaneApi(KasaneEtapasApi):
    """POST {kasane_url}/api/bottg/reserva220 com x-service-key."""

    async def enviar220(
        self, game_id: str, chave_idempotencia: str
    ) -> ReservaResult:
        """Pede os 220 da Reserva para ``game_id`` (uma chamada, sem retry).

        Retry aqui seria re-disparo: quem chama registra a tentativa do dia
        antes (UNIQUE assinatura+data) e usa sempre a mesma
        ``chave_idempotencia`` para a kasane deduplicar.
        """
        return await self.reserva220(game_id, chave_idempotencia)
