"""Testes unitários e de integração da camada RAG (pulados na imagem sem LlamaIndex)."""
from pathlib import Path

import pytest

pytest.importorskip("llama_index.core")

import fitz
from llama_index.core import Document, VectorStoreIndex
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.schema import TextNode
import psycopg
from pydantic import PrivateAttr
import yaml

from orcamento.config import dsn
from orcamento.rag import MIN_CARACTERES_ALFANUMERICOS, SCHEMA
from orcamento.rag.avaliar_busca import normalizar_texto, trecho_contem_termos
from orcamento.rag.buscar import buscar, rrf
from orcamento.rag.corpus import DocumentoCorpus, carregar_corpus, sha256_arquivo
from orcamento.rag.ingestao import (
    contar_alfanumericos,
    extrair_documentos_pdf,
    filtrar_nos_curtos,
    gerar_nos,
    ingerir,
)
from orcamento.rag.store import E5Embedding
from orcamento.rag.texto import buscar_com_fallback, buscar_texto
from orcamento.rag.tipos import citar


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


def test_extrair_pdf_remove_cabecalho_rodape_e_preserva_miolo(tmp_path):
    pdf_path = tmp_path / "loa-cabecalho.pdf"
    pdf = fitz.open()
    for idx in range(1, 5):
        pagina = pdf.new_page(width=595, height=842)
        pagina.insert_text((72, 24), "PREFEITURA DO RECIFE")  # topo (< 8%)
        pagina.insert_text((72, 40), "ORÇAMENTO ANUAL 2023")  # topo (< 8%)
        pagina.insert_text((480, 52), "R$ 1,00")  # unidade monetária no topo: deve ficar
        pagina.insert_text((72, 400), f"Conteúdo principal da página {idx}.")
        if idx == 2:
            pagina.insert_text((72, 430), "PREFEITURA DO RECIFE")  # mesma frase no miolo
        pagina.insert_text((72, 825), "Lei nº 19.006/2022")  # rodapé (> 92%)
    pdf.save(pdf_path)
    pdf.close()

    doc = DocumentoCorpus(
        id="loa-cabecalho",
        titulo="LOA Cabeçalho Teste",
        url="https://exemplo.test/loa-cabecalho.pdf",
        sha256=sha256_arquivo(pdf_path),
        paginas=4,
        caminho=pdf_path,
    )

    docs_pagina, total_paginas, sem_texto = extrair_documentos_pdf(doc)
    assert total_paginas == 4
    assert sem_texto == 0
    assert [d.metadata["pagina"] for d in docs_pagina] == [1, 2, 3, 4]
    assert "PREFEITURA DO RECIFE" not in docs_pagina[0].text
    assert "ORÇAMENTO ANUAL 2023" not in docs_pagina[0].text
    assert "Lei nº 19.006/2022" not in docs_pagina[0].text
    assert "R$ 1,00" in docs_pagina[0].text
    assert "Conteúdo principal da página 1." in docs_pagina[0].text
    # Na página 2, a ocorrência no meio da página deve permanecer.
    assert "PREFEITURA DO RECIFE" in docs_pagina[1].text
    assert "R$ 1,00" in docs_pagina[1].text
    assert "Conteúdo principal da página 2." in docs_pagina[1].text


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


def test_rrf_ordem_e_empate():
    # Item "b" aparece em ambas as listas (pos 2 e pos 1) e deve superar "a" (só pos 1)
    # e "c" (pos 3 e pos 2).
    resultado = rrf([["a", "b", "c"], ["b", "c", "d"]], k=60)
    assert [item for item, _ in resultado] == ["b", "c", "a", "d"]
    scores = dict(resultado)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["c"] == pytest.approx(1 / 63 + 1 / 62)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["d"] == pytest.approx(1 / 63)

    # Empate exato preserva ordem determinística da primeira aparição.
    empate = rrf([["x", "y"], ["y", "x"]], k=60)
    assert [item for item, _ in empate] == ["x", "y"]
    assert empate[0][1] == pytest.approx(empate[1][1])

    # Duplicatas na mesma lista não somam duas vezes.
    dedup = rrf([["a", "a", "b"]], k=60)
    assert dict(dedup)["a"] == pytest.approx(1 / 61)

    with pytest.raises(ValueError, match="k deve ser positivo"):
        rrf([["a"]], k=0)


def test_filtro_chunk_curto_descarta_e_conta():
    assert contar_alfanumericos("SECRETARIA DE SAÚDE") == 17
    assert contar_alfanumericos("--- ... 123 ---") == 3

    no_curto_titulo = TextNode(text="SECRETARIA DE SAÚDE")
    no_curto_pontuacao = TextNode(text="..... ----- 2023 ----- .....")
    no_limite_exato = TextNode(text="a" * MIN_CARACTERES_ALFANUMERICOS)
    no_valido = TextNode(
        text=(
            "Art. 6º Fica o Poder Executivo autorizado a abrir créditos suplementares até o "
            "limite correspondente a 15% do total da despesa fixada nesta lei."
        )
    )

    mantidos, descartados = filtrar_nos_curtos(
        [no_curto_titulo, no_curto_pontuacao, no_limite_exato, no_valido]
    )
    assert descartados == 2
    assert mantidos == [no_limite_exato, no_valido]


def test_buscar_valida_modo():
    with pytest.raises(ValueError, match="Modo de busca inválido"):
        buscar("créditos suplementares", modo="invalido")  # type: ignore[arg-type]


def test_avaliar_busca_normalizacao_e_termos():
    assert normalizar_texto("Créditos Suplementares - SAÚDE") == "creditos suplementares - saude"
    assert trecho_contem_termos(
        "Autoriza abrir CRÉDITOS SUPLEMENTARES até 15%.",
        ["crédito", "suplementar"],
    )
    assert not trecho_contem_termos(
        "SECRETARIA DE SAÚDE",
        ["saúde", "R$"],
    )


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
            (
                "Art. 2º O Orçamento Fiscal e o da Seguridade Social estimam para 2023\n"
                "a receita total de R$ 7.259.000.000 e fixam a despesa do Recife\n"
                "em igual importância para o exercício financeiro."
            ),
            "SECRETARIA DE SAÚDE",  # capa divisória curta: deve ser descartada na ingestão
            (
                "Art. 6º Fica o Poder Executivo autorizado a abrir créditos suplementares\n"
                "destinados às ações da Secretaria de Saúde e atenção básica\n"
                "do Município do Recife conforme a lei orçamentária."
            ),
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
                        "paginas": 3,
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
        assert r1[0].chunks_descartados == r2[0].chunks_descartados == 1

        with psycopg.connect(dsn()) as conn:
            total, pags = conn.execute(
                f"select count(*), count(distinct metadata_->>'pagina') from {SCHEMA}.data_{tabela_teste}"
            ).fetchone()
        assert total == 2
        assert pags == 2

        resultados_texto = buscar(
            "crédito suplementar",
            k=2,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
            modo="texto",
        )
        assert len(resultados_texto) == 1
        assert resultados_texto[0].pagina == 3
        assert spy._consultas_recebidas == []

        resultados_vetor = buscar(
            "secretaria de saúde",
            k=2,
            embed_model=embedder,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
            modo="vetor",
        )
        assert len(resultados_vetor) == 2
        assert {r.pagina for r in resultados_vetor} == {1, 3}

        resultados_hibrido = buscar(
            "crédito suplementar",
            k=2,
            embed_model=embedder,
            schema=SCHEMA,
            tabela=tabela_teste,
            embed_dim=16,
            modo="hibrido",
        )
        assert len(resultados_hibrido) == 2
        assert resultados_hibrido[0].pagina == 3
        assert all(r.documento == "loa-mini" for r in resultados_hibrido)
        assert all(t.startswith("passage: ") for t in spy._textos_recebidos)
        assert spy._consultas_recebidas == [
            "query: secretaria de saúde",
            "query: crédito suplementar",
        ]

        # Na imagem com libs de RAG, buscar_com_fallback (usado por GET /documentos/busca)
        # deve escolher automaticamente o modo "hibrido" com o mesmo backend de busca.
        with psycopg.connect(dsn()) as conn:
            modo_efetivo, res_fallback = buscar_com_fallback(
                conn,
                "crédito suplementar",
                k=2,
                schema=SCHEMA,
                tabela=tabela_teste,
                embed_model=embedder,
                embed_dim=16,
            )
            res_sql_direto = buscar_texto(
                conn,
                "crédito suplementar",
                k=2,
                schema=SCHEMA,
                tabela=tabela_teste,
            )
        assert modo_efetivo == "hibrido"
        assert len(res_fallback) == 2
        assert res_fallback[0].pagina == 3
        assert citar(res_fallback[0].documento, res_fallback[0].pagina) == "loa-mini, p. 3"
        assert len(res_sql_direto) == 1
        assert res_sql_direto[0].pagina == 3
    finally:
        with psycopg.connect(dsn()) as conn:
            conn.execute(f"drop table if exists {SCHEMA}.data_{tabela_teste}")
            conn.commit()


def test_paridade_embedding_leve_com_ingestao():
    """Garante cosseno >= 0.999 (FP32) e >= 0.99 (INT8 padrão) vs criar_embedder() nas 14 perguntas."""
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    from huggingface_hub import hf_hub_download
    import numpy as np

    from orcamento.rag import MODELO_EMBEDDING
    from orcamento.rag.embedding_leve import (
        ARQUIVO_ONNX_FP32,
        ARQUIVO_ONNX_INT8,
        ARQUIVO_TOKENIZER_PADRAO,
        EmbedderLeve,
    )
    from orcamento.rag.store import criar_embedder

    caminho_rag = Path("evals/rag_busca.yaml")
    caminho_casos = Path("evals/casos.yaml")
    if not caminho_rag.exists() or not caminho_casos.exists():
        pytest.skip("Arquivos de evals não encontrados neste ambiente")

    try:
        hf_hub_download(MODELO_EMBEDDING, ARQUIVO_TOKENIZER_PADRAO, local_files_only=True)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Tokenizer não disponível no cache local: {exc}")

    variantes: list[tuple[str, float]] = []
    for arquivo, minimo in ((ARQUIVO_ONNX_INT8, 0.99), (ARQUIVO_ONNX_FP32, 0.999)):
        try:
            hf_hub_download(MODELO_EMBEDDING, arquivo, local_files_only=True)
            variantes.append((arquivo, minimo))
        except Exception:  # noqa: BLE001
            continue
    if not variantes:
        pytest.skip("Nenhum modelo ONNX disponível no cache local")

    casos_rag = yaml.safe_load(caminho_rag.read_text(encoding="utf-8"))
    casos_agente = yaml.safe_load(caminho_casos.read_text(encoding="utf-8"))
    perguntas = [c["pergunta"] for c in casos_rag] + [
        c["pergunta"] for c in casos_agente if str(c.get("id", "")).startswith("doc_")
    ]
    assert len(perguntas) == 14

    emb_ref = criar_embedder()
    vetores_ref = [
        np.asarray(emb_ref.get_query_embedding(pergunta), dtype=np.float32)
        for pergunta in perguntas
    ]

    for arquivo, minimo in variantes:
        emb_leve = EmbedderLeve.carregar(MODELO_EMBEDDING, arquivo_onnx=arquivo)
        cossenos: list[float] = []
        for pergunta, v_ref in zip(perguntas, vetores_ref):
            v_leve = np.asarray(emb_leve.gerar_embedding_consulta(pergunta), dtype=np.float32)
            cos = float(np.dot(v_ref, v_leve) / (np.linalg.norm(v_ref) * np.linalg.norm(v_leve)))
            cossenos.append(cos)
        assert min(cossenos) >= minimo, (
            f"Cosseno mínimo abaixo do limite para {arquivo}: {min(cossenos):.6f} < {minimo}"
        )
