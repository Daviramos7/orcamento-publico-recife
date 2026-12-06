"""Testes unitários e de integração da camada RAG (pulados na imagem sem LlamaIndex)."""
from pathlib import Path

import pytest

pytest.importorskip("llama_index.core")

import fitz
from llama_index.core import Document, VectorStoreIndex
from llama_index.core.embeddings import MockEmbedding
import psycopg
from pydantic import PrivateAttr
import yaml

from orcamento.config import dsn
from orcamento.rag import SCHEMA
from orcamento.rag.buscar import buscar
from orcamento.rag.corpus import DocumentoCorpus, carregar_corpus, sha256_arquivo
from orcamento.rag.ingestao import extrair_documentos_pdf, gerar_nos, ingerir
from orcamento.rag.store import E5Embedding


class SpyMockEmbedding(MockEmbedding):
    """MockEmbedding que registra todos os textos e consultas recebidos (sem baixar modelo)."""

    _textos_recebidos: list[str] = PrivateAttr(default_factory=list)
    _consultas_recebidas: list[str] = PrivateAttr(default_factory=list)

    def _get_query_embedding(self, query: str) -> list[float]:
        self._consultas_recebidas.append(query)
        return super()._get_query_embedding(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        self._textos_recebidos.append(text)
        return super()._get_text_embedding(text)

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        self._textos_recebidos.extend(texts)
        return super()._get_text_embeddings(texts)


def _criar_pdf_teste(caminho: Path, paginas: list[str]) -> None:
    pdf = fitz.open()
    for texto in paginas:
        pagina = pdf.new_page()
        if texto:
            pagina.insert_text((72, 72), texto)
    pdf.save(caminho)
    pdf.close()


def test_corpus_rejeita_sha256_errado(tmp_path):
    pasta_docs = tmp_path / "docs_pdf"
    pasta_docs.mkdir()
    pdf_path = pasta_docs / "doc-teste.pdf"
    _criar_pdf_teste(pdf_path, ["Orçamento do Recife 2023."])
    hash_real = sha256_arquivo(pdf_path)

    yaml_errado = tmp_path / "corpus_errado.yaml"
    yaml_errado.write_text(
        yaml.safe_dump(
            {
                "documentos": [
                    {
                        "id": "doc-teste",
                        "titulo": "Documento de Teste",
                        "url": "https://exemplo.test/doc.pdf",
                        "sha256": "0" * 64,
                        "paginas": 1,
                    }
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SHA-256 inválido"):
        carregar_corpus(caminho_yaml=yaml_errado, pasta_docs=pasta_docs)

    yaml_certo = tmp_path / "corpus_certo.yaml"
    yaml_certo.write_text(
        yaml.safe_dump(
            {
                "documentos": [
                    {
                        "id": "doc-teste",
                        "titulo": "Documento de Teste",
                        "url": "https://exemplo.test/doc.pdf",
                        "sha256": hash_real.upper(),
                        "paginas": 1,
                    }
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    corpus = carregar_corpus(caminho_yaml=yaml_certo, pasta_docs=pasta_docs)
    assert len(corpus) == 1
    assert corpus[0].id == "doc-teste"
    assert corpus[0].sha256 == hash_real
    assert corpus[0].caminho == pdf_path


def test_metadados_de_pagina_e_paginas_sem_texto(tmp_path):
    pdf_path = tmp_path / "loa-mini.pdf"
    _criar_pdf_teste(
        pdf_path,
        [
            "Art. 1 Esta lei estima a receita e fixa a despesa do Recife para 2023.",
            "",  # página 2 em branco (sem texto extraível)
            "Art. 5 Fica o Poder Executivo autorizado a abrir créditos suplementares.",
        ],
    )
    doc = DocumentoCorpus(
        id="loa-mini",
        titulo="LOA Mini Teste",
        url="https://exemplo.test/loa-mini.pdf",
        sha256=sha256_arquivo(pdf_path),
        paginas=3,
        caminho=pdf_path,
    )

    docs_pagina, total_paginas, sem_texto = extrair_documentos_pdf(doc)
    assert total_paginas == 3
    assert sem_texto == 1
    assert len(docs_pagina) == 2

    nos = gerar_nos(docs_pagina, chunk_size=512, chunk_overlap=64)
    assert len(nos) == 2
    assert nos[0].metadata == {
        "documento": "loa-mini",
        "titulo": "LOA Mini Teste",
        "pagina": 1,
        "url": "https://exemplo.test/loa-mini.pdf",
    }
    assert "estima a receita" in nos[0].get_content()
    assert nos[1].metadata["pagina"] == 3
    assert "créditos suplementares" in nos[1].get_content()


def test_prefixos_e5_passagem_e_consulta():
    spy = SpyMockEmbedding(embed_dim=16)
    embedder = E5Embedding(spy)

    doc = Document(
        text="Despesa total fixada para o exercício financeiro de 2023.",
        metadata={"documento": "loa-mini", "titulo": "LOA", "pagina": 1, "url": "https://exemplo.test"},
        excluded_embed_metadata_keys=["documento", "titulo", "pagina", "url"],
    )
    nos = gerar_nos([doc], chunk_size=512, chunk_overlap=64)
    index = VectorStoreIndex(nodes=nos, embed_model=embedder)
    recuperados = index.as_retriever(similarity_top_k=1).retrieve("qual a despesa fixada?")

    assert len(spy._textos_recebidos) >= 1
    assert all(t.startswith("passage: ") for t in spy._textos_recebidos)
    assert spy._consultas_recebidas == ["query: qual a despesa fixada?"]
    assert not recuperados[0].node.get_content().startswith("passage: ")


def test_ingestao_idempotente_e_busca_pgvector(tmp_path):
    try:
        psycopg.connect(dsn(), connect_timeout=3).close()
    except psycopg.OperationalError as e:
        pytest.skip(f"Postgres indisponível: {e}")

    pasta_docs = tmp_path / "pdfs"
    pasta_docs.mkdir()
    pdf_path = pasta_docs / "loa-mini.pdf"
    _criar_pdf_teste(
        pdf_path,
        [
            "Receita total estimada e despesa fixada para 2023 no Recife.",
            "Secretaria de Saúde do Recife e ações de atenção básica.",
        ],
    )
    yaml_path = tmp_path / "corpus.yaml"
    yaml_path.write_text(
        yaml.safe_dump(
            {
                "documentos": [
                    {
                        "id": "loa-mini",
                        "titulo": "LOA Mini",
                        "url": "https://exemplo.test/loa-mini.pdf",
                        "sha256": sha256_arquivo(pdf_path),
                        "paginas": 2,
                    }
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    tabela_teste = "test_rag_chunks"
    spy = SpyMockEmbedding(embed_dim=16)
    embedder = E5Embedding(spy)

    try:
        r1 = ingerir(
            caminho_yaml=yaml_path,
            pasta_docs=pasta_docs,
            embed_model=embedder,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
        )
        r2 = ingerir(
            caminho_yaml=yaml_path,
            pasta_docs=pasta_docs,
            embed_model=embedder,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
        )
        assert r1[0].chunks == r2[0].chunks == 2

        with psycopg.connect(dsn()) as conn:
            total, pags = conn.execute(
                f"select count(*), count(distinct metadata_->>'pagina') from {SCHEMA}.data_{tabela_teste}"
            ).fetchone()
        assert total == 2
        assert pags == 2

        resultados = buscar(
            "secretaria de saúde",
            k=2,
            embed_model=embedder,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
        )
        assert len(resultados) == 2
        assert {r.pagina for r in resultados} == {1, 2}
        assert all(r.documento == "loa-mini" for r in resultados)
        assert all(t.startswith("passage: ") for t in spy._textos_recebidos)
        assert spy._consultas_recebidas == ["query: secretaria de saúde"]
    finally:
        with psycopg.connect(dsn()) as conn:
            conn.execute(f"drop table if exists {SCHEMA}.data_{tabela_teste}")
            conn.commit()
