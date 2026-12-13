"""Ingestão idempotente de PDFs públicos da LOA em pgvector (schema rag)."""
import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import time

import fitz
from llama_index.core import Document, StorageContext, VectorStoreIndex
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import BaseNode
import psycopg
from psycopg import sql

from orcamento.config import dsn
from orcamento.rag import (
    DIMENSAO_EMBEDDING,
    MIN_CARACTERES_ALFANUMERICOS,
    SCHEMA,
    TABELA,
)
from orcamento.rag.cabecalho import (
    FAIXA_CABECALHO_RODAPE,
    LIMIAR_REPETICAO_PAGINAS,
    LinhaPagina,
    LinhaRemovida,
    remover_cabecalhos_rodapes,
)
from orcamento.rag.corpus import (
    CORPUS_PADRAO,
    PASTA_DOCS_PADRAO,
    DocumentoCorpus,
    carregar_corpus,
)
from orcamento.rag.store import criar_embedder, criar_vector_store

CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
METADADOS_FORA_DO_EMBED = ["documento", "titulo", "pagina", "url"]


@dataclass(frozen=True)
class ResumoDocumento:
    documento: str
    paginas_total: int
    paginas_com_texto: int
    paginas_sem_texto: int
    chunks: int
    chunks_descartados: int = 0
    linhas_removidas: tuple[LinhaRemovida, ...] = ()


def _extrair_linhas_pagina(pagina: fitz.Page) -> list[LinhaPagina]:
    """Extrai linhas de texto com coordenadas verticais normalizadas (0..1) via PyMuPDF."""
    altura = float(pagina.rect.height) or 1.0
    linhas: list[LinhaPagina] = []
    dados = pagina.get_text("dict")
    for bloco in dados.get("blocks", []):
        if bloco.get("type") != 0:
            continue
        for linha in bloco.get("lines", []):
            texto = "".join(span.get("text", "") for span in linha.get("spans", [])).replace(
                "\x00", ""
            )
            _, y0, _, y1 = linha["bbox"]
            linhas.append(LinhaPagina(texto=texto, y0_rel=y0 / altura, y1_rel=y1 / altura))
    return linhas


def _extrair_documentos_pdf_com_relatorio(
    doc: DocumentoCorpus,
    *,
    limiar_paginas: float = LIMIAR_REPETICAO_PAGINAS,
    faixa: float = FAIXA_CABECALHO_RODAPE,
) -> tuple[list[Document], int, int, list[LinhaRemovida]]:
    """Lê o PDF página a página (1-based), remove cabeçalhos/rodapés repetidos e retorna relatório."""
    with fitz.open(doc.caminho) as pdf:
        total_paginas = len(pdf)
        linhas_por_pagina = [_extrair_linhas_pagina(pagina) for pagina in pdf]

    textos_limpos, removidas = remover_cabecalhos_rodapes(
        linhas_por_pagina,
        limiar_paginas=limiar_paginas,
        faixa=faixa,
    )

    documentos: list[Document] = []
    paginas_sem_texto = 0
    for num_pagina, texto in enumerate(textos_limpos, start=1):
        if not texto:
            paginas_sem_texto += 1
            continue
        documentos.append(
            Document(
                text=texto,
                metadata={
                    "documento": doc.id,
                    "titulo": doc.titulo,
                    "pagina": num_pagina,
                    "url": doc.url,
                },
                excluded_embed_metadata_keys=METADADOS_FORA_DO_EMBED,
                excluded_llm_metadata_keys=["url"],
            )
        )
    return documentos, total_paginas, paginas_sem_texto, removidas


def extrair_documentos_pdf(
    doc: DocumentoCorpus,
    *,
    limiar_paginas: float = LIMIAR_REPETICAO_PAGINAS,
    faixa: float = FAIXA_CABECALHO_RODAPE,
) -> tuple[list[Document], int, int]:
    """Lê o PDF página a página (1-based) via PyMuPDF removendo cabeçalhos/rodapés repetidos."""
    documentos, total_paginas, paginas_sem_texto, _ = _extrair_documentos_pdf_com_relatorio(
        doc,
        limiar_paginas=limiar_paginas,
        faixa=faixa,
    )
    return documentos, total_paginas, paginas_sem_texto


def gerar_nos(
    documentos: list[Document],
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
) -> list[BaseNode]:
    """Divide os documentos de página em chunks preservando os metadados de documento e página."""
    splitter = SentenceSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    return splitter.get_nodes_from_documents(documentos)


def contar_alfanumericos(texto: str) -> int:
    """Conta o número de caracteres alfanuméricos no texto."""
    return sum(1 for c in texto if c.isalnum())


def filtrar_nos_curtos(
    nos: Sequence[BaseNode],
    min_caracteres: int = MIN_CARACTERES_ALFANUMERICOS,
) -> tuple[list[BaseNode], int]:
    """Descarta chunks com menos de `min_caracteres` alfanuméricos e retorna (mantidos, descartados)."""
    mantidos: list[BaseNode] = []
    descartados = 0
    for no in nos:
        if contar_alfanumericos(no.get_content()) < min_caracteres:
            descartados += 1
        else:
            mantidos.append(no)
    return mantidos, descartados


def recriar_tabela(schema: str = SCHEMA, tabela: str = TABELA) -> None:
    """Garante extensão vector e schema rag, derrubando a tabela anterior para idempotência."""
    tabela_fisica = f"data_{tabela.lower()}"
    with psycopg.connect(dsn()) as conn:
        conn.execute("create extension if not exists vector")
        conn.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(schema)))
        conn.execute(
            sql.SQL("drop table if exists {}.{}").format(
                sql.Identifier(schema),
                sql.Identifier(tabela_fisica),
            )
        )
        conn.commit()


def ingerir(
    caminho_yaml: Path = CORPUS_PADRAO,
    pasta_docs: Path = PASTA_DOCS_PADRAO,
    embed_model: BaseEmbedding | None = None,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_dim: int = DIMENSAO_EMBEDDING,
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
    min_caracteres: int = MIN_CARACTERES_ALFANUMERICOS,
    limiar_paginas: float = LIMIAR_REPETICAO_PAGINAS,
    faixa: float = FAIXA_CABECALHO_RODAPE,
) -> list[ResumoDocumento]:
    """Executa a ingestão completa e idempotente do corpus no pgvector."""
    inicio = time.perf_counter()
    corpus = carregar_corpus(caminho_yaml=caminho_yaml, pasta_docs=pasta_docs, validar_hash=True)

    todos_nos: list[BaseNode] = []
    resumos: list[ResumoDocumento] = []
    for doc in corpus:
        docs_pagina, total_paginas, sem_texto, removidas = _extrair_documentos_pdf_com_relatorio(
            doc,
            limiar_paginas=limiar_paginas,
            faixa=faixa,
        )
        nos_doc = gerar_nos(docs_pagina, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        nos_filtrados, descartados = filtrar_nos_curtos(nos_doc, min_caracteres=min_caracteres)
        todos_nos.extend(nos_filtrados)
        resumo = ResumoDocumento(
            documento=doc.id,
            paginas_total=total_paginas,
            paginas_com_texto=total_paginas - sem_texto,
            paginas_sem_texto=sem_texto,
            chunks=len(nos_filtrados),
            chunks_descartados=descartados,
            linhas_removidas=tuple(removidas),
        )
        resumos.append(resumo)
        print(
            f"[{resumo.documento}] paginas={resumo.paginas_total} "
            f"(com_texto={resumo.paginas_com_texto}, sem_texto={resumo.paginas_sem_texto}) "
            f"chunks={resumo.chunks} descartados={resumo.chunks_descartados} "
            f"cabecalhos_removidos={len(resumo.linhas_removidas)}"
        )
        for item in resumo.linhas_removidas:
            print(
                f"  - removida ({item.regiao}, {item.paginas}/{resumo.paginas_total} pags): "
                f"{item.texto!r}"
            )

    recriar_tabela(schema=schema, tabela=tabela)
    store = criar_vector_store(
        schema=schema,
        tabela=tabela,
        embed_dim=embed_dim,
        perform_setup=True,
    )
    embedder = embed_model or criar_embedder()
    storage_context = StorageContext.from_defaults(vector_store=store)
    VectorStoreIndex(
        nodes=todos_nos,
        storage_context=storage_context,
        embed_model=embedder,
    )

    duracao = time.perf_counter() - inicio
    total_paginas = sum(r.paginas_total for r in resumos)
    total_sem_texto = sum(r.paginas_sem_texto for r in resumos)
    total_chunks = sum(r.chunks for r in resumos)
    total_descartados = sum(r.chunks_descartados for r in resumos)
    print(
        f"TOTAL: documentos={len(resumos)} paginas={total_paginas} "
        f"sem_texto={total_sem_texto} chunks={total_chunks} "
        f"descartados={total_descartados} "
        f"tabela={schema}.data_{tabela.lower()} tempo={duracao:.2f}s"
    )
    return resumos


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingere os PDFs do corpus em pgvector.")
    parser.add_argument("--corpus", type=Path, default=CORPUS_PADRAO, help="Caminho do corpus.yaml")
    parser.add_argument("--docs", type=Path, default=PASTA_DOCS_PADRAO, help="Pasta com os PDFs")
    args = parser.parse_args()
    ingerir(caminho_yaml=args.corpus, pasta_docs=args.docs)


if __name__ == "__main__":
    main()
