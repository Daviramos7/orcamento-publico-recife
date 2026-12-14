"""Testes unitários do embedding leve (ONNX), pré-carregamento, RRF, SQL vetorial e fallback."""
from dataclasses import dataclass
import logging
import sys
import threading
import types

from fastapi.testclient import TestClient
import numpy as np
import pytest

from orcamento.rag import embedding_leve as modulo_embedding
from orcamento.rag import texto as modulo_texto
from orcamento.rag.busca_leve import (
    buscar_leve,
    formatar_vetor_pg,
    montar_consulta_vetor,
)
from orcamento.rag.embedding_leve import (
    ARQUIVO_ONNX_FP32,
    ARQUIVO_ONNX_INT8,
    ARQUIVO_ONNX_PADRAO,
    PREFIXO_CONSULTA,
    VAR_ONNX_FILE,
    EmbedderLeve,
    aguardar_precarregamento_embedder,
    iniciar_precarregamento_embedder,
    limpar_cache_embedder_leve,
    mean_pooling,
    normalizar_l2,
    obter_embedder_leve,
    obter_embedder_leve_se_pronto,
    prefixar_consulta,
    resolver_arquivo_onnx,
    status_embedder_leve,
)
from orcamento.rag.fusao import RRF_K_PADRAO, limite_candidatos_hibrido, rrf
from orcamento.rag.tipos import ResultadoBusca


@pytest.fixture(autouse=True)
def _precarregamento_ligado(monkeypatch):
    """Neste arquivo a carga é sempre mockada, então o pré-carregamento pode ficar ligado."""
    monkeypatch.setenv("ORCAMENTO_PRECARREGAR_EMBEDDER", "1")


def test_precarregamento_desligado_por_variavel_nao_cria_thread(monkeypatch):
    chamadas = []
    monkeypatch.setenv("ORCAMENTO_PRECARREGAR_EMBEDDER", "0")
    monkeypatch.setattr(threading, "Thread", lambda *a, **k: chamadas.append(1))
    assert iniciar_precarregamento_embedder("m-desligado") is False
    assert chamadas == []
    assert status_embedder_leve("m-desligado") == "nao_iniciado"


@dataclass
class _FakeInput:
    name: str


@dataclass
class _FakeEncoding:
    ids: list[int]
    attention_mask: list[int]
    type_ids: list[int]


class _FakeTokenizer:
    def __init__(self, encoding: _FakeEncoding) -> None:
        self.encoding = encoding
        self.textos_recebidos: list[str] = []

    def encode(self, texto: str) -> _FakeEncoding:
        self.textos_recebidos.append(texto)
        return self.encoding


class _FakeSession:
    def __init__(self, nomes_inputs: list[str], saida: np.ndarray) -> None:
        self._inputs = [_FakeInput(nome) for nome in nomes_inputs]
        self._saida = saida
        self.feeds_recebidos: list[dict[str, np.ndarray]] = []

    def get_inputs(self) -> list[_FakeInput]:
        return self._inputs

    def run(self, _output_names, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.feeds_recebidos.append(feeds)
        return [self._saida]


# ------------------------------------------------ prefixo, pooling e normalização
def test_prefixar_consulta_adiciona_uma_vez():
    assert prefixar_consulta("despesa fixada") == f"{PREFIXO_CONSULTA}despesa fixada"
    assert prefixar_consulta("query: despesa fixada") == "query: despesa fixada"


def test_mean_pooling_pondera_pela_attention_mask():
    hidden = np.array(
        [[[1.0, 2.0, 3.0], [3.0, 4.0, 5.0], [100.0, 200.0, 300.0]]],
        dtype=np.float32,
    )
    mask = np.array([[1, 1, 0]], dtype=np.int64)

    pooled = mean_pooling(hidden, mask)
    assert pooled.shape == (1, 3)
    assert pooled.dtype == np.float32
    np.testing.assert_allclose(pooled, [[2.0, 3.0, 4.0]], atol=1e-6)


def test_mean_pooling_valida_dimensoes():
    with pytest.raises(ValueError, match="3 dimensões"):
        mean_pooling(np.zeros((2, 3)), np.ones((2,)))
    with pytest.raises(ValueError, match="attention_mask incompatível"):
        mean_pooling(np.zeros((1, 3, 4)), np.ones((1, 2)))


def test_normalizar_l2_gera_vetor_unitario_e_nao_quebra_em_zero():
    vetores = np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float32)
    norm = normalizar_l2(vetores)

    np.testing.assert_allclose(norm[0], [0.6, 0.8, 0.0], atol=1e-6)
    assert float(np.linalg.norm(norm[0])) == pytest.approx(1.0, abs=1e-6)
    assert np.all(np.isfinite(norm[1]))
    np.testing.assert_allclose(norm[1], [0.0, 0.0, 0.0], atol=1e-6)


# -------------------------------------------------------- EmbedderLeve com mocks
def test_embedder_leve_aplica_prefixo_feeds_pooling_e_l2():
    enc = _FakeEncoding(ids=[0, 10, 20, 2], attention_mask=[1, 1, 1, 0], type_ids=[0, 0, 0, 0])
    tokenizer = _FakeTokenizer(enc)
    # Tokens ativos (mask=1): [3, 0], [3, 4], [0, 8] -> média = [2.0, 4.0] -> L2 = [1/sqrt(5), 2/sqrt(5)]
    hidden = np.array(
        [[[3.0, 0.0], [3.0, 4.0], [0.0, 8.0], [999.0, 999.0]]],
        dtype=np.float32,
    )
    sessao = _FakeSession(["input_ids", "attention_mask", "token_type_ids"], hidden)
    embedder = EmbedderLeve(sessao=sessao, tokenizer=tokenizer)

    vetor = embedder.gerar_embedding_consulta("créditos suplementares")

    assert tokenizer.textos_recebidos == ["query: créditos suplementares"]
    assert set(sessao.feeds_recebidos[0].keys()) == {"input_ids", "attention_mask", "token_type_ids"}
    esperado = np.array([2.0, 4.0], dtype=np.float32) / np.sqrt(20.0)
    np.testing.assert_allclose(vetor, esperado, atol=1e-6)
    assert float(np.linalg.norm(vetor)) == pytest.approx(1.0, abs=1e-6)


def test_embedder_leve_omite_token_type_ids_quando_modelo_nao_declara():
    enc = _FakeEncoding(ids=[0, 42, 2], attention_mask=[1, 1, 1], type_ids=[0, 0, 0])
    tokenizer = _FakeTokenizer(enc)
    hidden = np.array([[[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]]], dtype=np.float32)
    sessao = _FakeSession(["input_ids", "attention_mask"], hidden)
    embedder = EmbedderLeve(sessao=sessao, tokenizer=tokenizer)

    vetor = embedder.gerar_embedding_consulta("query: receita prevista")

    assert tokenizer.textos_recebidos == ["query: receita prevista"]
    assert set(sessao.feeds_recebidos[0].keys()) == {"input_ids", "attention_mask"}
    np.testing.assert_allclose(vetor, [1.0, 0.0], atol=1e-6)


def test_obter_embedder_leve_carrega_uma_vez_por_processo(monkeypatch):
    limpar_cache_embedder_leve()
    chamadas = []

    def carregar_falso(cls, modelo, cache_dir=None, arquivo_onnx=None, **_kwargs):
        chamadas.append((modelo, cache_dir, arquivo_onnx))
        return f"instancia-{len(chamadas)}"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_falso))
    try:
        primeiro = obter_embedder_leve("modelo-x", cache_dir="/tmp/cache-teste")
        segundo = obter_embedder_leve("modelo-x", cache_dir="/tmp/cache-teste")
        assert primeiro == segundo == "instancia-1"
        assert chamadas == [("modelo-x", "/tmp/cache-teste", ARQUIVO_ONNX_PADRAO)]
    finally:
        limpar_cache_embedder_leve()


def test_selecao_arquivo_onnx_int8_padrao_e_fp32_por_variavel(monkeypatch):
    assert ARQUIVO_ONNX_PADRAO == ARQUIVO_ONNX_INT8 == "onnx/model_qint8_avx512_vnni.onnx"
    assert ARQUIVO_ONNX_FP32 == "onnx/model.onnx"

    monkeypatch.delenv(VAR_ONNX_FILE, raising=False)
    assert resolver_arquivo_onnx() == ARQUIVO_ONNX_INT8

    monkeypatch.setenv(VAR_ONNX_FILE, "fp32")
    assert resolver_arquivo_onnx() == ARQUIVO_ONNX_FP32

    monkeypatch.setenv(VAR_ONNX_FILE, "onnx/model.onnx")
    assert resolver_arquivo_onnx() == ARQUIVO_ONNX_FP32

    monkeypatch.setenv(VAR_ONNX_FILE, "INT8")
    assert resolver_arquivo_onnx() == ARQUIVO_ONNX_INT8

    monkeypatch.setenv(VAR_ONNX_FILE, "  ")
    assert resolver_arquivo_onnx() == ARQUIVO_ONNX_INT8

    # Argumento explícito tem precedência sobre a variável de ambiente.
    monkeypatch.setenv(VAR_ONNX_FILE, "int8")
    assert resolver_arquivo_onnx("fp32") == ARQUIVO_ONNX_FP32


def test_carregar_configura_opcoes_onnx_de_baixa_ram_e_selecao_env(monkeypatch):
    downloads: list[tuple[str, str, str | None]] = []
    opcoes_usadas: list[object] = []

    mod_hf = types.ModuleType("huggingface_hub")

    def fake_download(repo_id: str, filename: str, cache_dir=None):
        downloads.append((repo_id, filename, cache_dir))
        return f"/fake/{filename}"

    mod_hf.hf_hub_download = fake_download  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "huggingface_hub", mod_hf)

    class _FakeTokenizerApi:
        @classmethod
        def from_file(cls, _path: str):
            return cls()

        def enable_truncation(self, max_length: int) -> None:
            self.max_length = max_length

        def no_padding(self) -> None:
            pass

    mod_tok = types.ModuleType("tokenizers")
    mod_tok.Tokenizer = _FakeTokenizerApi  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tokenizers", mod_tok)

    class _FakeGraphOpt:
        ORT_ENABLE_BASIC = "BASIC"

    class _FakeSessionOptions:
        def __init__(self) -> None:
            self.graph_optimization_level = None
            self.enable_cpu_mem_arena = True
            self.enable_mem_pattern = True

    class _FakeInferenceSession:
        def __init__(self, caminho: str, sess_options=None, providers=None) -> None:
            self.caminho = caminho
            self.providers = providers
            opcoes_usadas.append(sess_options)

        def get_inputs(self):
            return [_FakeInput("input_ids"), _FakeInput("attention_mask")]

    mod_ort = types.ModuleType("onnxruntime")
    mod_ort.GraphOptimizationLevel = _FakeGraphOpt  # type: ignore[attr-defined]
    mod_ort.SessionOptions = _FakeSessionOptions  # type: ignore[attr-defined]
    mod_ort.InferenceSession = _FakeInferenceSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "onnxruntime", mod_ort)

    monkeypatch.setenv(VAR_ONNX_FILE, "fp32")
    emb = EmbedderLeve.carregar("repo-teste", cache_dir="/tmp/cache-x")

    assert emb.arquivo_onnx == ARQUIVO_ONNX_FP32
    assert downloads == [
        ("repo-teste", ARQUIVO_ONNX_FP32, "/tmp/cache-x"),
        ("repo-teste", "tokenizer.json", "/tmp/cache-x"),
    ]
    assert len(opcoes_usadas) == 1
    opt = opcoes_usadas[0]
    assert opt.graph_optimization_level == "BASIC"
    assert opt.enable_cpu_mem_arena is False
    assert opt.enable_mem_pattern is False


def test_precarregamento_idempotente_dois_disparos_uma_carga(monkeypatch):
    limpar_cache_embedder_leve()
    iniciou = threading.Event()
    liberar = threading.Event()
    chamadas: list[str] = []

    def carregar_lento(cls, modelo, cache_dir=None, arquivo_onnx=None, **_kwargs):
        chamadas.append(f"{modelo}:{arquivo_onnx}")
        iniciou.set()
        liberar.wait(timeout=5)
        return "embedder-pronto"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_lento))
    try:
        assert status_embedder_leve("m-idemp") == "nao_iniciado"
        assert obter_embedder_leve_se_pronto("m-idemp") is None

        assert iniciar_precarregamento_embedder("m-idemp") is True
        assert iniciou.wait(timeout=5)
        assert status_embedder_leve("m-idemp") == "carregando"
        # Segundo disparo enquanto carrega não inicia outra carga.
        assert iniciar_precarregamento_embedder("m-idemp") is False
        assert obter_embedder_leve_se_pronto("m-idemp") is None

        liberar.set()
        assert aguardar_precarregamento_embedder("m-idemp", timeout=5) is True
        assert status_embedder_leve("m-idemp") == "pronto"
        assert obter_embedder_leve_se_pronto("m-idemp") == "embedder-pronto"
        # Disparo depois de pronto também é no-op.
        assert iniciar_precarregamento_embedder("m-idemp") is False
        assert len(chamadas) == 1
    finally:
        liberar.set()
        limpar_cache_embedder_leve()


# -------------------------------------------- RRF sem LlamaIndex e SQL vetorial
def test_rrf_e_limite_candidatos_em_fusao():
    assert limite_candidatos_hibrido(5) == 20
    assert limite_candidatos_hibrido(10) == 40
    resultado = rrf([["a", "b"], ["b", "c"]], k=RRF_K_PADRAO)
    assert [item for item, _ in resultado] == ["b", "a", "c"]
    assert resultado[0][1] == pytest.approx(1 / 62 + 1 / 61)


def test_formatar_vetor_pg_e_validacao():
    assert formatar_vetor_pg([0.5, -0.25, 0.0]) == "[0.5,-0.25,0]"
    assert formatar_vetor_pg(np.array([0.5, -0.25], dtype=np.float32)) == "[0.5,-0.25]"
    with pytest.raises(ValueError, match="vazio"):
        formatar_vetor_pg([])
    with pytest.raises(ValueError, match="vazio"):
        formatar_vetor_pg(np.array([], dtype=np.float32))
    with pytest.raises(ValueError, match="não finitos"):
        formatar_vetor_pg([0.1, float("nan")])
    with pytest.raises(ValueError, match="não finitos"):
        formatar_vetor_pg([float("inf")])


def test_montar_consulta_vetor_usa_operador_cosseno_parametrizado():
    consulta = montar_consulta_vetor(schema="rag", tabela="chunks")
    texto_sql = consulta.as_string()
    assert "1.0 - (embedding <=> %(vetor)s::vector) AS score" in texto_sql
    assert "WHERE embedding IS NOT NULL" in texto_sql
    assert "ORDER BY embedding <=> %(vetor)s::vector ASC, id ASC" in texto_sql
    assert "LIMIT %(limite)s" in texto_sql
    assert '"rag"."data_chunks"' in texto_sql


def test_buscar_leve_valida_modo():
    with pytest.raises(ValueError, match="Modo de busca inválido"):
        buscar_leve(None, "pergunta", modo="invalido")  # type: ignore[arg-type]


# ---------------------------------------------------- ordem do buscar_com_fallback
class _FakeConn:
    def __init__(self, autocommit: bool = False) -> None:
        self.autocommit = autocommit
        self.rollbacks = 0

    def rollback(self) -> None:
        self.rollbacks += 1


def _resultado_exemplo(trecho: str) -> ResultadoBusca:
    return ResultadoBusca(
        score=0.5,
        documento="loa-2023",
        titulo="LOA 2023",
        pagina=20,
        url="https://exemplo.test/loa.pdf",
        trecho=trecho,
    )


def test_fallback_prioriza_llamaindex_sobre_leve_e_texto(monkeypatch):
    eventos: list[str] = []

    mod_buscar = types.ModuleType("orcamento.rag.buscar")
    mod_buscar.buscar = lambda *a, **kw: (eventos.append("llamaindex"), [_resultado_exemplo("llama")])[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", mod_buscar)

    mod_leve = types.ModuleType("orcamento.rag.busca_leve")
    mod_leve.buscar_leve = lambda *a, **kw: (eventos.append("leve"), [_resultado_exemplo("leve")])[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.busca_leve", mod_leve)

    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: True)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    modo, res = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
    assert modo == "hibrido"
    assert res[0].trecho == "llama"
    assert eventos == ["llamaindex"]


def test_fallback_usa_hibrida_leve_quando_pronto_e_llamaindex_indisponivel(monkeypatch):
    eventos: list[str] = []

    # None em sys.modules força ImportError no import de orcamento.rag.buscar
    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", None)
    monkeypatch.setattr(
        modulo_embedding, "obter_embedder_leve_se_pronto", lambda *a, **kw: "embedder-mock"
    )

    mod_leve = types.ModuleType("orcamento.rag.busca_leve")
    mod_leve.buscar_leve = lambda *a, **kw: (eventos.append(f"leve:{kw.get('embedder')}"), [_resultado_exemplo("leve")])[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.busca_leve", mod_leve)

    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: True)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    modo, res = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
    assert modo == "hibrido"
    assert res[0].trecho == "leve"
    assert eventos == ["leve:embedder-mock"]


def test_fallback_nao_pronto_responde_texto_e_depois_pronto_responde_hibrido(monkeypatch):
    limpar_cache_embedder_leve()
    eventos: list[str] = []
    iniciou = threading.Event()
    liberar = threading.Event()

    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", None)

    def carregar_lento(cls, *_a, **_kw):
        iniciou.set()
        liberar.wait(timeout=5)
        return "embedder-carregado"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_lento))

    mod_leve = types.ModuleType("orcamento.rag.busca_leve")
    mod_leve.buscar_leve = lambda *a, **kw: (eventos.append(f"leve:{kw.get('embedder')}"), [_resultado_exemplo("leve")])[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.busca_leve", mod_leve)

    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: True)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    try:
        # Enquanto não está pronto, responde imediatamente em modo texto (e garante pré-carga).
        modo1, res1 = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
        assert modo1 == "texto"
        assert res1[0].trecho == "texto"
        assert iniciou.wait(timeout=5)
        assert status_embedder_leve() == "carregando"

        # Segunda chamada ainda durante a carga também não bloqueia e segue em texto.
        modo2, res2 = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
        assert modo2 == "texto"
        assert res2[0].trecho == "texto"

        # Após concluir o pré-carregamento, passa automaticamente para híbrido.
        liberar.set()
        assert aguardar_precarregamento_embedder(timeout=5) is True
        modo3, res3 = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
        assert modo3 == "hibrido"
        assert res3[0].trecho == "leve"
        assert eventos == ["texto", "texto", "leve:embedder-carregado"]
    finally:
        liberar.set()
        limpar_cache_embedder_leve()


def test_fallback_precarregamento_falhou_responde_texto_e_loga(monkeypatch, caplog):
    limpar_cache_embedder_leve()
    tentativas = 0
    eventos: list[str] = []

    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", None)
    monkeypatch.setattr(modulo_embedding, "_dormir", lambda _s: None)

    def carregar_falha(cls, *_a, **_kw):
        nonlocal tentativas
        tentativas += 1
        raise OSError("sem rede para baixar onnx/model_qint8_avx512_vnni.onnx")

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_falha))
    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: True)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    try:
        with caplog.at_level(logging.WARNING, logger="orcamento.rag.embedding_leve"):
            assert iniciar_precarregamento_embedder() is True
            assert aguardar_precarregamento_embedder(timeout=5) is False

        assert status_embedder_leve() == "falhou"
        assert any("Falha ao pré-carregar embedder leve" in r.message for r in caplog.records)

        # Buscas seguintes (antes do intervalo de nova rodada) seguem em texto sem tentar baixar de novo.
        modo, res = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
        assert modo == "texto"
        assert res[0].trecho == "texto"
        assert tentativas == modulo_embedding.TENTATIVAS_PRECARREGAMENTO
        assert eventos == ["texto"]
    finally:
        limpar_cache_embedder_leve()


def test_precarregamento_retry_falha_duas_vezes_e_funciona_na_terceira(monkeypatch, caplog):
    limpar_cache_embedder_leve()
    esperas: list[float] = []
    chamadas = 0

    monkeypatch.setattr(modulo_embedding, "_dormir", esperas.append)

    def carregar_flaky(cls, *_a, **_kw):
        nonlocal chamadas
        chamadas += 1
        if chamadas < 3:
            raise OSError(f"erro temporario {chamadas}")
        return "embedder-na-terceira"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_flaky))
    try:
        with caplog.at_level(logging.WARNING, logger="orcamento.rag.embedding_leve"):
            assert iniciar_precarregamento_embedder("m-retry-ok") is True
            assert aguardar_precarregamento_embedder("m-retry-ok", timeout=5) is True

        assert status_embedder_leve("m-retry-ok") == "pronto"
        assert obter_embedder_leve_se_pronto("m-retry-ok") == "embedder-na-terceira"
        assert chamadas == 3
        assert esperas == [2.0, 4.0]
        mensagens = [r.message for r in caplog.records]
        assert len(mensagens) == 2
        assert "1/3" in mensagens[0]
        assert "2/3" in mensagens[1]
    finally:
        limpar_cache_embedder_leve()


def test_precarregamento_retry_falha_tres_vezes_marca_falhou_e_registra_horario(monkeypatch, caplog):
    limpar_cache_embedder_leve()
    esperas: list[float] = []
    chamadas = 0

    monkeypatch.setattr(modulo_embedding, "_dormir", esperas.append)
    monkeypatch.setattr(modulo_embedding, "_agora", lambda: 250.5)

    def carregar_sempre_falha(cls, *_a, **_kw):
        nonlocal chamadas
        chamadas += 1
        raise OSError(f"erro persistente {chamadas}")

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_sempre_falha))
    try:
        with caplog.at_level(logging.WARNING, logger="orcamento.rag.embedding_leve"):
            assert iniciar_precarregamento_embedder("m-retry-falha") is True
            assert aguardar_precarregamento_embedder("m-retry-falha", timeout=5) is False

        assert status_embedder_leve("m-retry-falha") == "falhou"
        assert chamadas == 3
        assert esperas == [2.0, 4.0]
        chave = modulo_embedding._chave_cache("m-retry-falha")
        estado = modulo_embedding._ESTADOS[chave]
        assert estado.falhou_em == 250.5
        mensagens = [r.message for r in caplog.records]
        assert len(mensagens) == 3
        assert "1/3" in mensagens[0]
        assert "2/3" in mensagens[1]
        assert "3/3" in mensagens[2]
    finally:
        limpar_cache_embedder_leve()


def test_precarregamento_apos_falha_nao_dispara_antes_do_intervalo(monkeypatch):
    limpar_cache_embedder_leve()
    tempo = [100.0]
    chamadas = 0

    monkeypatch.setattr(modulo_embedding, "_dormir", lambda _s: None)
    monkeypatch.setattr(modulo_embedding, "_agora", lambda: tempo[0])

    def carregar_sempre_falha(cls, *_a, **_kw):
        nonlocal chamadas
        chamadas += 1
        raise OSError("erro de rede")

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_sempre_falha))
    try:
        assert iniciar_precarregamento_embedder("m-antes-60s") is True
        assert aguardar_precarregamento_embedder("m-antes-60s", timeout=5) is False
        assert status_embedder_leve("m-antes-60s") == "falhou"
        assert chamadas == 3

        tempo[0] = 159.9
        assert iniciar_precarregamento_embedder("m-antes-60s") is False
        assert chamadas == 3
    finally:
        limpar_cache_embedder_leve()


def test_precarregamento_apos_intervalo_dispara_nova_rodada_e_fica_pronto(monkeypatch):
    limpar_cache_embedder_leve()
    tempo = [100.0]
    chamadas = 0

    monkeypatch.setattr(modulo_embedding, "_dormir", lambda _s: None)
    monkeypatch.setattr(modulo_embedding, "_agora", lambda: tempo[0])

    def carregar_recupera_na_segunda_rodada(cls, *_a, **_kw):
        nonlocal chamadas
        chamadas += 1
        if chamadas <= 3:
            raise OSError("indisponivel na rodada 1")
        return "embedder-recuperado"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_recupera_na_segunda_rodada))
    try:
        assert iniciar_precarregamento_embedder("m-nova-rodada") is True
        assert aguardar_precarregamento_embedder("m-nova-rodada", timeout=5) is False
        assert status_embedder_leve("m-nova-rodada") == "falhou"
        assert chamadas == 3

        tempo[0] = 160.0
        assert iniciar_precarregamento_embedder("m-nova-rodada") is True
        assert aguardar_precarregamento_embedder("m-nova-rodada", timeout=5) is True
        assert status_embedder_leve("m-nova-rodada") == "pronto"
        assert obter_embedder_leve_se_pronto("m-nova-rodada") == "embedder-recuperado"
        assert chamadas == 4
    finally:
        limpar_cache_embedder_leve()


def test_precarregamento_carregando_ou_pronto_continua_retornando_false(monkeypatch):
    limpar_cache_embedder_leve()
    tempo = [100.0]
    iniciou = threading.Event()
    liberar = threading.Event()
    chamadas = 0

    monkeypatch.setattr(modulo_embedding, "_dormir", lambda _s: None)
    monkeypatch.setattr(modulo_embedding, "_agora", lambda: tempo[0])

    def carregar_lento(cls, *_a, **_kw):
        nonlocal chamadas
        chamadas += 1
        iniciou.set()
        liberar.wait(timeout=5)
        return "embedder-ok"

    monkeypatch.setattr(EmbedderLeve, "carregar", classmethod(carregar_lento))
    try:
        assert iniciar_precarregamento_embedder("m-reg-estados") is True
        assert iniciou.wait(timeout=5)
        assert status_embedder_leve("m-reg-estados") == "carregando"

        # Mesmo com tempo avançado além de 60s, "carregando" continua retornando False.
        tempo[0] = 1000.0
        assert iniciar_precarregamento_embedder("m-reg-estados") is False

        liberar.set()
        assert aguardar_precarregamento_embedder("m-reg-estados", timeout=5) is True
        assert status_embedder_leve("m-reg-estados") == "pronto"

        # Mesmo com tempo avançado, "pronto" continua retornando False.
        tempo[0] = 2000.0
        assert iniciar_precarregamento_embedder("m-reg-estados") is False
        assert chamadas == 1
    finally:
        liberar.set()
        limpar_cache_embedder_leve()


def test_fallback_degrada_para_texto_quando_modelo_leve_falha(monkeypatch):
    eventos: list[str] = []
    conn = _FakeConn(autocommit=False)

    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", None)
    monkeypatch.setattr(
        modulo_embedding, "obter_embedder_leve_se_pronto", lambda *a, **kw: "embedder-mock"
    )

    def leve_falha(*_a, **_kw):
        eventos.append("leve_erro")
        raise RuntimeError("erro na consulta vetorial")

    mod_leve = types.ModuleType("orcamento.rag.busca_leve")
    mod_leve.buscar_leve = leve_falha  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.busca_leve", mod_leve)

    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: True)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    modo, res = modulo_texto.buscar_com_fallback(conn, "créditos suplementares", k=3)
    assert modo == "texto"
    assert res[0].trecho == "texto"
    assert eventos == ["leve_erro", "texto"]
    assert conn.rollbacks == 1


def test_fallback_vai_para_texto_quando_tabela_nao_tem_coluna_embedding(monkeypatch):
    eventos: list[str] = []

    monkeypatch.setitem(sys.modules, "orcamento.rag.buscar", None)

    mod_leve = types.ModuleType("orcamento.rag.busca_leve")
    mod_leve.buscar_leve = lambda *a, **kw: (eventos.append("leve"), [_resultado_exemplo("leve")])[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orcamento.rag.busca_leve", mod_leve)

    monkeypatch.setattr(modulo_texto, "coluna_embedding_existe", lambda *a, **kw: False)
    monkeypatch.setattr(
        modulo_texto,
        "buscar_texto",
        lambda *a, **kw: (eventos.append("texto"), [_resultado_exemplo("texto")])[1],
    )

    modo, res = modulo_texto.buscar_com_fallback(_FakeConn(), "créditos suplementares", k=3)
    assert modo == "texto"
    assert res[0].trecho == "texto"
    assert eventos == ["texto"]


def test_lifespan_api_dispara_precarregamento_idempotente(monkeypatch):
    disparos = 0

    def fake_iniciar(*_a, **_kw) -> bool:
        nonlocal disparos
        disparos += 1
        return disparos == 1

    monkeypatch.setattr(modulo_embedding, "iniciar_precarregamento_embedder", fake_iniciar)

    from orcamento.api.app import app

    with TestClient(app):
        pass
    assert disparos == 1
