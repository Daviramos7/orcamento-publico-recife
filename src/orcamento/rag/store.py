"""Conexão com pgvector e wrapper de embeddings com prefixos do modelo multilingual-e5."""
import os
from typing import Any

from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from llama_index.vector_stores.postgres import PGVectorStore
import psycopg
from pydantic import PrivateAttr

from orcamento.config import dsn
from orcamento.rag import CONFIG_FTS, DIMENSAO_EMBEDDING, MODELO_EMBEDDING, SCHEMA, TABELA

PREFIXO_PASSAGEM = "passage: "
PREFIXO_CONSULTA = "query: "


def prefixar_passagem(texto: str) -> str:
    """Aplica o prefixo exigido pelos modelos E5 para trechos/documentos."""
    return texto if texto.startswith(PREFIXO_PASSAGEM) else f"{PREFIXO_PASSAGEM}{texto}"


def prefixar_consulta(texto: str) -> str:
    """Aplica o prefixo exigido pelos modelos E5 para consultas/perguntas."""
    return texto if texto.startswith(PREFIXO_CONSULTA) else f"{PREFIXO_CONSULTA}{texto}"


class E5Embedding(BaseEmbedding):
    """Envolve um BaseEmbedding garantindo prefixos 'passage: ' na ingestão e 'query: ' na busca.

    Mantém o texto dos chunks limpo no banco vetorial e permite testar a aplicação dos prefixos
    com MockEmbedding sem baixar o modelo real.
    """

    _base: BaseEmbedding = PrivateAttr()

    def __init__(self, base: BaseEmbedding, **kwargs: Any) -> None:
        super().__init__(
            model_name=getattr(base, "model_name", MODELO_EMBEDDING),
            embed_batch_size=getattr(base, "embed_batch_size", 32),
            **kwargs,
        )
        self._base = base

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._base._get_query_embedding(prefixar_consulta(query))

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return await self._base._aget_query_embedding(prefixar_consulta(query))

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._base._get_text_embedding(prefixar_passagem(text))

    async def _aget_text_embedding(self, text: str) -> list[float]:
        return await self._base._aget_text_embedding(prefixar_passagem(text))

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return self._base._get_text_embeddings([prefixar_passagem(t) for t in texts])

    async def _aget_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return await self._base._aget_text_embeddings([prefixar_passagem(t) for t in texts])


def criar_embedder(modelo: str = MODELO_EMBEDDING, batch_size: int = 32) -> E5Embedding:
    """Cria o embedder local intfloat/multilingual-e5-small com prefixos E5."""
    base = HuggingFaceEmbedding(
        model_name=modelo,
        query_instruction="",
        text_instruction="",
        normalize=True,
        embed_batch_size=batch_size,
        cache_folder=os.getenv("HF_HOME"),
        show_progress_bar=False,
    )
    return E5Embedding(base)


def parametros_pg() -> dict[str, str]:
    """Lê os parâmetros de conexão Postgres a partir de orcamento.config.dsn()."""
    info = psycopg.conninfo.conninfo_to_dict(dsn())
    return {
        "host": str(info["host"]),
        "port": str(info["port"]),
        "database": str(info["dbname"]),
        "user": str(info["user"]),
        "password": str(info["password"]),
    }


def criar_vector_store(
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_dim: int = DIMENSAO_EMBEDDING,
    perform_setup: bool = True,
    hybrid_search: bool = True,
    text_search_config: str = CONFIG_FTS,
) -> PGVectorStore:
    """Cria o PGVectorStore no schema rag usando a mesma configuração PG* do projeto."""
    params = parametros_pg()
    return PGVectorStore.from_params(
        host=params["host"],
        port=params["port"],
        database=params["database"],
        user=params["user"],
        password=params["password"],
        schema_name=schema,
        table_name=tabela,
        embed_dim=embed_dim,
        use_jsonb=True,
        hybrid_search=hybrid_search,
        text_search_config=text_search_config,
        perform_setup=perform_setup,
    )
