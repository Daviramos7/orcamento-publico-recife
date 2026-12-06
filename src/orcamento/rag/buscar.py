"""Busca híbrida (vetorial + full-text em português via RRF) sobre os chunks do schema rag."""
import argparse
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, replace
import re
from typing import Literal, TypeVar

from llama_index.core import VectorStoreIndex
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.schema import BaseNode
from llama_index.core.vector_stores.types import VectorStoreQuery, VectorStoreQueryMode
from llama_index.vector_stores.postgres import PGVectorStore

from orcamento.rag import DIMENSAO_EMBEDDING, SCHEMA, TABELA
from orcamento.rag.store import criar_embedder, criar_vector_store

MODOS_BUSCA = ("hibrido", "vetor", "texto")
ModoBusca = Literal["hibrido", "vetor", "texto"]
RRF_K_PADRAO = 60

T = TypeVar("T", bound=Hashable)


@dataclass(frozen=True)
class ResultadoBusca:
    score: float
    documento: str
    titulo: str
    pagina: int
    url: str
    trecho: str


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
    store: PGVectorStore,
    pergunta: str,
    k: int,
) -> list[tuple[str, ResultadoBusca]]:
    if not re.search(r"\w", pergunta):
        return []
    consulta = VectorStoreQuery(
        query_str=pergunta,
        mode=VectorStoreQueryMode.SPARSE,
        sparse_top_k=k,
    )
    resposta = store.query(consulta)
    nodes = resposta.nodes or []
    similarities = resposta.similarities or [0.0] * len(nodes)
    ids = resposta.ids or [node.node_id for node in nodes]
    return [
        (str(node_id), _node_para_resultado(node, float(score or 0.0)))
        for node_id, node, score in zip(ids, nodes, similarities)
    ]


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

    store = criar_vector_store(
        schema=schema,
        tabela=tabela,
        embed_dim=embed_dim,
        perform_setup=False,
    )

    if modo == "texto":
        return [res for _, res in _buscar_texto(store, pergunta, k)]

    embedder = embed_model or criar_embedder()
    if modo == "vetor":
        return [res for _, res in _buscar_vetor(store, pergunta, k, embedder)]

    limite_candidatos = max(k * 4, 20)
    res_vetor = _buscar_vetor(store, pergunta, limite_candidatos, embedder)
    res_texto = _buscar_texto(store, pergunta, limite_candidatos)

    por_id: dict[str, ResultadoBusca] = {nid: res for nid, res in res_texto}
    por_id.update({nid: res for nid, res in res_vetor})

    fundidos = rrf(
        [[nid for nid, _ in res_vetor], [nid for nid, _ in res_texto]],
        k=RRF_K_PADRAO,
    )
    return [replace(por_id[nid], score=score) for nid, score in fundidos[:k]]


def formatar_trecho(texto: str, limite: int = 200) -> str:
    """Compacta espaços/quebras e devolve até os primeiros 200 caracteres."""
    limpo = " ".join(texto.split())
    return limpo[:limite]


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
            f"{idx}. score={res.score:.4f} | doc={res.documento} | pag={res.pagina} | "
            f"{formatar_trecho(res.trecho, 200)}"
        )


if __name__ == "__main__":
    main()
