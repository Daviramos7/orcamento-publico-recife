"""Busca vetorial via linha de comando sobre os chunks indexados no schema rag."""
import argparse
from dataclasses import dataclass

from llama_index.core import VectorStoreIndex
from llama_index.core.base.embeddings.base import BaseEmbedding

from orcamento.rag import DIMENSAO_EMBEDDING, SCHEMA, TABELA
from orcamento.rag.store import criar_embedder, criar_vector_store


@dataclass(frozen=True)
class ResultadoBusca:
    score: float
    documento: str
    titulo: str
    pagina: int
    url: str
    trecho: str


def buscar(
    pergunta: str,
    k: int = 5,
    embed_model: BaseEmbedding | None = None,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_dim: int = DIMENSAO_EMBEDDING,
) -> list[ResultadoBusca]:
    """Busca os k trechos mais próximos da pergunta usando embeddings E5 no pgvector."""
    store = criar_vector_store(
        schema=schema,
        tabela=tabela,
        embed_dim=embed_dim,
        perform_setup=False,
    )
    embedder = embed_model or criar_embedder()
    index = VectorStoreIndex.from_vector_store(vector_store=store, embed_model=embedder)
    retriever = index.as_retriever(similarity_top_k=k)
    nos = retriever.retrieve(pergunta)

    resultados: list[ResultadoBusca] = []
    for item in nos:
        meta = item.node.metadata or {}
        resultados.append(
            ResultadoBusca(
                score=float(item.score or 0.0),
                documento=str(meta.get("documento", "")),
                titulo=str(meta.get("titulo", "")),
                pagina=int(meta.get("pagina", 0)),
                url=str(meta.get("url", "")),
                trecho=item.node.get_content(),
            )
        )
    return resultados


def formatar_trecho(texto: str, limite: int = 200) -> str:
    """Compacta espaços/quebras e devolve até os primeiros 200 caracteres."""
    limpo = " ".join(texto.split())
    return limpo[:limite]


def main() -> None:
    parser = argparse.ArgumentParser(description="Busca trechos da LOA no pgvector.")
    parser.add_argument("pergunta", help="Pergunta em linguagem natural")
    parser.add_argument("-k", "--top-k", type=int, default=5, help="Quantidade de trechos (padrão: 5)")
    args = parser.parse_args()

    resultados = buscar(args.pergunta, k=args.top_k)
    for idx, res in enumerate(resultados, start=1):
        print(
            f"{idx}. score={res.score:.4f} | doc={res.documento} | pag={res.pagina} | "
            f"{formatar_trecho(res.trecho, 200)}"
        )


if __name__ == "__main__":
    main()
