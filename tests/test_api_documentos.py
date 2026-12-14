"""Testes do endpoint GET /documentos/busca e dos utilitários puros de citação e FTS SQL."""
from pathlib import Path
import sys
import types

import psycopg
import pytest
from fastapi.testclient import TestClient

from orcamento.config import dsn
from orcamento.rag.texto import montar_consulta_texto
from orcamento.rag.tipos import ResultadoBusca, citar, formatar_trecho

BANCO_TESTE = "despesas_test_rag"
FIXTURE_SQL = Path(__file__).parent / "fixtures" / "rag_minimo.sql"


# ------------------------------------------------------------------ testes puros
def test_citar_formatos():
    assert citar("loa-2023", 20) == "LOA 2023, p. 20"
    assert citar("loa-2023-resumida", 3) == "LOA 2023 (resumida), p. 3"
    assert citar("ldo-2024", 12) == "ldo-2024, p. 12"


def test_formatar_trecho_compacta_e_limita():
    bruto = "Art. 6º\n\n  Fica   autorizado\t\tabrir créditos."
    assert formatar_trecho(bruto, 100) == "Art. 6º Fica autorizado abrir créditos."
    assert len(formatar_trecho("a " * 800, 1000)) == 1000


def test_montar_consulta_texto_usa_tsquery_or_parametrizada():
    consulta = montar_consulta_texto(schema="rag", tabela="chunks")
    texto_sql = consulta.as_string()
    assert "plainto_tsquery(%(config)s::regconfig, %(pergunta)s)" in texto_sql
    assert "replace(" in texto_sql
    assert "' & '" in texto_sql
    assert "' | '" in texto_sql
    assert "ts_rank(text_search_tsv, q.tsq)" in texto_sql
    assert '"rag"."data_chunks"' in texto_sql
    assert "LIMIT %(limite)s" in texto_sql


# --------------------------------------------------------- testes da API (Postgres)
@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


@pytest.fixture(scope="module")
def cliente(monkeypatch_module):
    try:
        with psycopg.connect(dsn(), autocommit=True, connect_timeout=3) as admin:
            admin.execute(f"drop database if exists {BANCO_TESTE} with (force)")
            admin.execute(f"create database {BANCO_TESTE}")
    except psycopg.OperationalError as e:
        pytest.skip(f"Postgres indisponível: {e}")

    monkeypatch_module.setenv("PGDATABASE", BANCO_TESTE)
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute(FIXTURE_SQL.read_text("utf-8"))

    from orcamento.api.app import app

    return TestClient(app)


def test_busca_acerto_citacao_e_modo_texto(cliente):
    resp = cliente.get("/documentos/busca", params={"q": "abertura de créditos suplementares"})
    assert resp.status_code == 200
    dados = resp.json()
    assert dados["pergunta"] == "abertura de créditos suplementares"
    assert dados["modo"] == "texto"
    assert len(dados["resultados"]) >= 1

    primeiro = dados["resultados"][0]
    assert primeiro["documento"] == "loa-2023"
    assert primeiro["pagina"] == 20
    assert primeiro["citacao"] == "LOA 2023, p. 20"
    assert primeiro["score"] > 0
    assert primeiro["url"] == "https://transparencia.recife.pe.gov.br/loa-2023.pdf"
    assert "\n" not in primeiro["trecho"]
    assert "créditos suplementares" in primeiro["trecho"]


def test_busca_resumida_citacao_e_truncamento_1000(cliente):
    resp_resumida = cliente.get("/documentos/busca", params={"q": "reserva de contingência"})
    assert resp_resumida.status_code == 200
    itens_resumida = resp_resumida.json()["resultados"]
    assert len(itens_resumida) == 1
    assert itens_resumida[0]["citacao"] == "LOA 2023 (resumida), p. 3"

    resp_longo = cliente.get("/documentos/busca", params={"q": "secretaria de saúde atenção básica"})
    assert resp_longo.status_code == 200
    trecho = resp_longo.json()["resultados"][0]["trecho"]
    assert len(trecho) == 1000
    assert "   " not in trecho


def test_busca_respeita_k(cliente):
    resp1 = cliente.get("/documentos/busca", params={"q": "despesa orçamento 2023", "k": 1})
    assert resp1.status_code == 200
    assert len(resp1.json()["resultados"]) == 1

    resp2 = cliente.get("/documentos/busca", params={"q": "despesa orçamento 2023", "k": 2})
    assert resp2.status_code == 200
    assert len(resp2.json()["resultados"]) == 2


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": ""},
        {"q": "ab"},
        {"q": "   "},
        {"q": " a "},
        {"q": "a" * 301},
        {"q": "créditos suplementares", "k": 0},
        {"q": "créditos suplementares", "k": 21},
    ],
)
def test_busca_rejeita_parametros_invalidos_422(cliente, params):
    resp = cliente.get("/documentos/busca", params=params)
    assert resp.status_code == 422


def test_busca_so_stopwords_retorna_lista_vazia(cliente):
    resp = cliente.get("/documentos/busca", params={"q": "de para com em por"})
    assert resp.status_code == 200
    dados = resp.json()
    assert dados["modo"] == "texto"
    assert dados["resultados"] == []


def test_busca_devolve_anos_dos_dados_mesmo_sem_resultados(cliente):
    resp_com = cliente.get("/documentos/busca", params={"q": "abertura de créditos suplementares"})
    assert resp_com.status_code == 200
    dados_com = resp_com.json()
    assert dados_com["anos_dos_dados"] == [2023]
    assert len(dados_com["resultados"]) >= 1

    resp_vazia = cliente.get("/documentos/busca", params={"q": "de para com em por"})
    assert resp_vazia.status_code == 200
    dados_vazia = resp_vazia.json()
    assert dados_vazia["resultados"] == []
    assert dados_vazia["anos_dos_dados"] == [2023]


def test_busca_injecao_sql_nao_afeta_tabela(cliente):
    payload = "'; drop table rag.data_chunks; --"
    resp = cliente.get("/documentos/busca", params={"q": payload})
    assert resp.status_code == 200
    assert resp.json()["modo"] == "texto"

    with psycopg.connect(dsn()) as conn:
        total = conn.execute("select count(*) from rag.data_chunks").fetchone()[0]
    assert total == 4


def test_busca_tabela_ausente_retorna_503(cliente):
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute("drop table if exists rag.data_chunks")
    try:
        resp = cliente.get("/documentos/busca", params={"q": "créditos suplementares"})
        assert resp.status_code == 503
        detalhe = resp.json()["detail"].lower()
        assert "não carregado" in detalhe
        assert "ingestão" in detalhe
    finally:
        with psycopg.connect(dsn(), autocommit=True) as conn:
            conn.execute(FIXTURE_SQL.read_text("utf-8"))


def test_busca_usa_modo_hibrido_quando_modulo_rag_disponivel(cliente, monkeypatch):
    modulo_falso = types.ModuleType("orcamento.rag.buscar")
    chamadas: list[tuple[str, int, str]] = []

    def buscar_falso(pergunta, k=5, modo="hibrido", **_kwargs):
        chamadas.append((pergunta, k, modo))
        return [
            ResultadoBusca(
                score=0.0328,
                documento="loa-2023",
                titulo="Lei Orçamentária Anual 2023 (Lei 19.006/2022)",
                pagina=20,
                url="https://transparencia.recife.pe.gov.br/loa-2023.pdf",
                trecho="Art. 6º\n\n  Créditos   suplementares.",
            )
        ]

    modulo_falso.buscar = buscar_falso  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", modulo_falso)

    resp = cliente.get("/documentos/busca", params={"q": "créditos suplementares", "k": 3})
    assert resp.status_code == 200
    dados = resp.json()
    assert dados["modo"] == "hibrido"
    assert chamadas == [("créditos suplementares", 3, "hibrido")]
    assert dados["resultados"][0]["citacao"] == "LOA 2023, p. 20"
    assert dados["resultados"][0]["trecho"] == "Art. 6º Créditos suplementares."


def test_busca_endpoint_hibrido_real_quando_llama_index_instalado(cliente, monkeypatch):
    pytest.importorskip("llama_index.core")
    from llama_index.core.embeddings import MockEmbedding

    from orcamento.rag import buscar as modulo_buscar
    from orcamento.rag.store import E5Embedding

    embedder = E5Embedding(MockEmbedding(embed_dim=16))
    monkeypatch.setattr(modulo_buscar, "criar_embedder", lambda: embedder)

    resp = cliente.get("/documentos/busca", params={"q": "créditos suplementares", "k": 2})
    assert resp.status_code == 200
    assert resp.json()["modo"] == "hibrido"
