"""Cliente da venda de produtos da kasane (contrato /api/bottg/*).

Regras:
- O custo (custo_centavos) é interno: nunca aparece em texto para o cliente.
- O token de destino nunca é logado nem guardado; só viaja no corpo do POST.
- Timeout/erro de rede na execução NÃO é falha: quem chama repete a MESMA
  chave_idempotencia (a kasane deduplica por cliente_ref + chave).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

TIPOS = ("dima", "passe", "ninja", "item", "pacote")
CATALOG_TTL_SECONDS = 300
# Refresh manual (botão Atualizar) no máximo a cada 30 s.
CATALOG_FORCE_MIN_INTERVAL = 30
EXECUTE_TIMEOUT_SECONDS = 120
CATALOG_TIMEOUT_SECONDS = 30


class KasaneUnavailable(Exception):
    """Catálogo indisponível (503, rede, auth, não configurado)."""

    def __init__(self, status: int = 0, code: str = "") -> None:
        super().__init__(f"kasane indisponível status={status} code={code}")
        self.status = status
        self.code = code


class KasaneNetworkError(Exception):
    """Timeout/erro de rede na execução: repetir a mesma chave_idempotencia."""


@dataclass(frozen=True)
class KasaneProduct:
    chave: str
    tipo: str
    nome: str
    quantidade: int | None
    categoria: str
    subcategoria: str
    custo_centavos: int | None
    divergente: bool

    @property
    def vendavel(self) -> bool:
        return (
            not self.divergente
            and self.custo_centavos is not None
            and self.custo_centavos > 0
            and self.tipo in TIPOS
        )

    @property
    def ref(self) -> str:
        """Referência curta e estável p/ callback_data (limite de 64 bytes)."""
        return hashlib.sha1(self.chave.encode("utf-8")).hexdigest()[:12]


def _parse_product(raw: Any) -> KasaneProduct | None:
    if not isinstance(raw, dict):
        return None
    chave = str(raw.get("chave") or "").strip()
    tipo = str(raw.get("tipo") or "").strip().lower()
    if not chave or tipo not in TIPOS:
        return None
    custo = raw.get("custo_centavos")
    try:
        custo_centavos = int(custo) if custo is not None else None
    except (TypeError, ValueError):
        custo_centavos = None
    if custo_centavos is not None and custo_centavos <= 0:
        custo_centavos = None
    quantidade = raw.get("quantidade")
    try:
        quantidade_int = int(quantidade) if quantidade is not None else None
    except (TypeError, ValueError):
        quantidade_int = None
    return KasaneProduct(
        chave=chave,
        tipo=tipo,
        nome=str(raw.get("nome") or chave).strip(),
        quantidade=quantidade_int,
        categoria=str(raw.get("categoria") or "").strip(),
        subcategoria=str(raw.get("subcategoria") or "").strip(),
        custo_centavos=custo_centavos,
        divergente=bool(raw.get("divergente")),
    )


class KasaneProductsApi:
    def __init__(self, base_url: str, service_key: str) -> None:
        self._base = (base_url or "").rstrip("/")
        self._key = (service_key or "").strip()
        self._cache: list[KasaneProduct] = []
        self._cache_at: float = 0.0
        self._last_fetch_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    @property
    def base_url(self) -> str:
        return self._base

    def _headers(self) -> dict[str, str]:
        return {"x-service-key": self._key, "Content-Type": "application/json"}

    async def catalog(
        self, cliente_ref: str, *, force: bool = False
    ) -> list[KasaneProduct]:
        """Catálogo com cache de 5 min; force respeita o intervalo mínimo."""
        if not self.configured:
            raise KasaneUnavailable(0, "nao_configurado")
        now = time.monotonic()
        if self._cache and now - self._cache_at < CATALOG_TTL_SECONDS:
            if not force or now - self._last_fetch_at < CATALOG_FORCE_MIN_INTERVAL:
                return list(self._cache)
        async with self._lock:
            now = time.monotonic()
            if self._cache and now - self._cache_at < CATALOG_TTL_SECONDS:
                if not force or now - self._last_fetch_at < CATALOG_FORCE_MIN_INTERVAL:
                    return list(self._cache)
            products = await self._fetch_catalog(cliente_ref)
            self._cache = products
            self._cache_at = time.monotonic()
            self._last_fetch_at = self._cache_at
            return list(products)

    async def _fetch_catalog(self, cliente_ref: str) -> list[KasaneProduct]:
        url = f"{self._base}/api/bottg/produtos/catalogo"
        try:
            timeout = aiohttp.ClientTimeout(total=CATALOG_TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    json={"cliente_ref": cliente_ref},
                    headers=self._headers(),
                ) as resp:
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = {}
                    if resp.status != 200 or not isinstance(payload, dict):
                        code = ""
                        if isinstance(payload, dict):
                            code = str(
                                payload.get("status") or payload.get("erro") or ""
                            )
                        logger.warning(
                            "Catálogo kasane indisponível status=%s code=%s",
                            resp.status,
                            code,
                        )
                        raise KasaneUnavailable(resp.status, code)
        except KasaneUnavailable:
            raise
        except Exception as exc:  # rede/timeout: loja indisponível, bot segue
            logger.warning("Catálogo kasane sem resposta: %s", type(exc).__name__)
            raise KasaneUnavailable(0, "rede") from exc
        products = []
        for raw in payload.get("produtos") or []:
            product = _parse_product(raw)
            if product:
                products.append(product)
        logger.info("Catálogo kasane carregado: %s produtos", len(products))
        return products

    async def find_by_ref(
        self, cliente_ref: str, ref: str
    ) -> KasaneProduct | None:
        for product in await self.catalog(cliente_ref):
            if product.ref == ref:
                return product
        return None

    async def executar(
        self,
        *,
        cliente_ref: str,
        chave_produto: str,
        destino: str,
        tipo_destino: str,
        chave_idempotencia: str,
        custo_esperado_centavos: int,
        mensagem_presente: str = "",
    ) -> tuple[int, dict[str, Any]]:
        """Uma tentativa de execução. Retorna (http_status, payload).

        Timeout/erro de rede levanta KasaneNetworkError: o chamador repete
        com a MESMA chave_idempotencia, nunca uma nova. O destino (token)
        nunca entra em log.
        """
        if not self.configured:
            raise KasaneNetworkError("kasane não configurada")
        url = f"{self._base}/api/bottg/produtos/executar"
        body = {
            "cliente_ref": cliente_ref,
            "chave_produto": chave_produto,
            "destino": destino,
            "tipo_destino": tipo_destino,
            "chave_idempotencia": chave_idempotencia,
            "custo_esperado_centavos": int(custo_esperado_centavos),
        }
        if mensagem_presente:
            # Mensagem customizada do presente (FFD Shop Sim/Não).
            body["mensagem_presente"] = str(mensagem_presente)[:100]
        try:
            timeout = aiohttp.ClientTimeout(total=EXECUTE_TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url, json=body, headers=self._headers()
                ) as resp:
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    return resp.status, payload
        except Exception as exc:  # noqa: BLE001 - vira retry com a mesma chave
            logger.warning(
                "Execução kasane sem resposta produto=%s erro=%s",
                chave_produto,
                type(exc).__name__,
            )
            raise KasaneNetworkError(type(exc).__name__) from exc
