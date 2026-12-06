"""Busca híbrida (vetorial + full-text em português via RRF) sobre os chunks do schema rag."""
import argparse
from collections.abc import Hashable, Sequence
from dataclasses import replace
from typing import Literal, TypeVar

from llama_index.core import VectorStoreIndex
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.schema import BaseNode
from llama_index.vector_stores.postgres import PGVectorStore
import psycopg

from orcamento.config import dsn
from orcamento.rag import DIMENSAO_EMBEDDING, SCHEMA, TABELA
from orcamento.rag.store import criar_embedder, criar_vector_store
from orcamento.rag.texto import buscar_texto_com_ids
from orcamento.rag.tipos import ResultadoBusca, citar, formatar_trecho

MODOS_BUSCA = ("hibrido", "vetor", "texto")
ModoBusca = Literal["hibrido", "vetor", "texto"]
RRF_K_PADRAO = 60

T = TypeVar("T", bound=Hashable)

__all__ = [
    "MODOS_BUSCA",
    "ModoBusca",
    "RRF_K_PADRAO",
    "ResultadoBusca",
    "buscar",
    "citar",
    "formatar_trecho",
    "rrf",
]


def rrf(listas: Sequence[Sequence[T]], k: int = RRF_K_PADRAO) -> list[tuple[T, float]]:
    """Combina listas ranqueadas via Reciprocal Rank Fusion (soma de 1 / (k + pos), pos 1-based).

    Retorna lista de (item, score_rrf) em ordem decrescente de score. Em empates exatos,
    preserva a ordem determinística da primeira aparição nas listas de entrada.
    """
    if k <= 0:
        raise ValueError(f"k deve ser positivo (recebido: {k})")

    scores: dict[T, float] = {}
    primeira_aparicao: dict[T, int] = {}
    for lista in listas:
        vistos_na_lista: set[T] = set()
        for pos, item in enumerate(lista, start=1):
            if item in vistos_na_lista:
                continue
            vistos_na_lista.add(item)
            if item not in primeira_aparicao:
                primeira_aparicao[item] = len(primeira_aparicao)
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + pos)

    ordenados = sorted(
        scores.items(),
        key=lambda par: (-par[1], primeira_aparicao[par[0]]),
    )
    return ordenados


def _node_para_resultado(node: BaseNode, score: float) -> ResultadoBusca:
    meta = node.metadata or {}
    return ResultadoBusca(
        score=float(score),
        documento=str(meta.get("documento", "")),
        titulo=str(meta.get("titulo", "")),
        pagina=int(meta.get("pagina", 0)),
        url=str(meta.get("url", "")),
        trecho=node.get_content(),
    )


def _buscar_vetor(
    store: PGVectorStore,
    pergunta: str,
    k: int,
    embedder: BaseEmbedding,
) -> list[tuple[str, ResultadoBusca]]:
    index = VectorStoreIndex.from_vector_store(vector_store=store, embed_model=embedder)
    retriever = index.as_retriever(similarity_top_k=k)
    nos = retriever.retrieve(pergunta)
    return [
        (item.node.node_id, _node_para_resultado(item.node, float(item.score or 0.0)))
        for item in nos
    ]


def _buscar_texto(
    pergunta: str,
    k: int,
    *,
    schema: str = SCHEMA,
    tabela: str = TABELA,
) -> list[tuple[str, ResultadoBusca]]:
    with psycopg.connect(dsn()) as conn:
        return buscar_texto_com_ids(conn, pergunta, k, schema=schema, tabela=tabela)


def buscar(
    pergunta: str,
    k: int = 5,
    embed_model: BaseEmbedding | None = None,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_dim: int = DIMENSAO_EMBEDDING,
    modo: ModoBusca = "hibrido",
) -> list[ResultadoBusca]:
    """Busca os k trechos mais relevantes usando modo híbrido (RRF), vetorial ou textual (PT)."""
    if modo not in MODOS_BUSCA:
        raise ValueError(
            f"Modo de busca inválido: {modo!r}. Use um de: {', '.join(MODOS_BUSCA)}"
        )
    if k <= 0:
        return []

    if modo == "texto":
        return [res for _, res in _buscar_texto(pergunta, k, schema=schema, tabela=tabela)]

    store = criar_vector_store(
        schema=schema,
        tabela=tabela,
        embed_dim=embed_dim,
        perform_setup=False,
    )
    embedder = embed_model or criar_embedder()
    if modo == "vetor":
        return [res for _, res in _buscar_vetor(store, pergunta, k, embedder)]

    limite_candidatos = max(k * 4, 20)
    res_vetor = _buscar_vetor(store, pergunta, limite_candidatos, embedder)
    res_texto = _buscar_texto(pergunta, limite_candidatos, schema=schema, tabela=tabela)

    por_id: dict[str, ResultadoBusca] = {nid: res for nid, res in res_texto}
    por_id.update({nid: res for nid, res in res_vetor})

    fundidos = rrf(
        [[nid for nid, _ in res_vetor], [nid for nid, _ in res_texto]],
        k=RRF_K_PADRAO,
    )
    return [replace(por_id[nid], score=score) for nid, score in fundidos[:k]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Busca trechos da LOA no pgvector.")
    parser.add_argument("pergunta", help="Pergunta em linguagem natural")
    parser.add_argument("-k", "--top-k", type=int, default=5, help="Quantidade de trechos (padrão: 5)")
    parser.add_argument(
        "--modo",
        choices=MODOS_BUSCA,
        default="hibrido",
        help="Modo de busca: hibrido, vetor ou texto (padrão: hibrido)",
    )
    args = parser.parse_args()

    resultados = buscar(args.pergunta, k=args.top_k, modo=args.modo)
    for idx, res in enumerate(resultados, start=1):
        print(
            f"{idx}. score={res.score:.4f} | {citar(res.documento, res.pagina)} | "
            f"{formatar_trecho(res.trecho, 200)}"
        )


if __name__ == "__main__":
    main()
