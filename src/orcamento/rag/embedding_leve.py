"""Embedding leve de consultas via ONNX Runtime + tokenizers (sem LlamaIndex/torch).

Gera embeddings para o mesmo modelo da ingestão (`intfloat/multilingual-e5-small`,
384 dim, prefixo 'query: ', mean pooling com attention mask e normalização L2).
Por padrão usa a variante quantizada INT8 (menor RAM e disco), mantendo FP32
selecionável via variável de ambiente `ORCAMENTO_EMBEDDING_ONNX_FILE`.
"""
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Literal, Protocol

import numpy as np

from orcamento.rag import MODELO_EMBEDDING

logger = logging.getLogger(__name__)

PREFIXO_CONSULTA = "query: "
ARQUIVO_ONNX_INT8 = "onnx/model_qint8_avx512_vnni.onnx"
ARQUIVO_ONNX_FP32 = "onnx/model.onnx"
ARQUIVO_ONNX_PADRAO = ARQUIVO_ONNX_INT8
ARQUIVO_TOKENIZER_PADRAO = "tokenizer.json"
MAX_COMPRIMENTO_TOKENS = 512
VAR_CACHE_DIR = "ORCAMENTO_EMBEDDING_CACHE_DIR"
VAR_ONNX_FILE = "ORCAMENTO_EMBEDDING_ONNX_FILE"
VAR_PRECARREGAR = "ORCAMENTO_PRECARREGAR_EMBEDDER"
_VALORES_DESLIGADO = {"0", "false", "nao", "não", "off", "no"}
TENTATIVAS_PRECARREGAMENTO = 3
ESPERA_BASE_S = 2.0
INTERVALO_NOVA_RODADA_S = 60.0

_dormir = time.sleep
_agora = time.monotonic

_ALIASES_ONNX: dict[str, str] = {
    "int8": ARQUIVO_ONNX_INT8,
    "fp32": ARQUIVO_ONNX_FP32,
}

StatusEmbedder = Literal["nao_iniciado", "carregando", "pronto", "falhou"]
_ChaveCache = tuple[str, str | None, str]


class EmbedderConsulta(Protocol):
    """Protocolo mínimo para gerar o embedding de uma pergunta."""

    def gerar_embedding_consulta(self, pergunta: str) -> list[float]:
        ...


def prefixar_consulta(texto: str) -> str:
    """Aplica o prefixo exigido pelos modelos E5 para consultas/perguntas."""
    return texto if texto.startswith(PREFIXO_CONSULTA) else f"{PREFIXO_CONSULTA}{texto}"


def mean_pooling(hidden_states: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
    """Calcula mean pooling ponderado pela attention_mask sobre o eixo da sequência.

    Parâmetros:
        hidden_states: tensor (batch, seq_len, dim)
        attention_mask: tensor (batch, seq_len) com 1 nos tokens válidos e 0 no padding
    """
    estados = np.asarray(hidden_states, dtype=np.float32)
    if estados.ndim != 3:
        raise ValueError(f"hidden_states deve ter 3 dimensões (recebido: {estados.shape})")

    mascara = np.asarray(attention_mask, dtype=np.float32)
    if mascara.ndim != 2 or mascara.shape != estados.shape[:2]:
        raise ValueError(
            f"attention_mask incompatível: esperado {estados.shape[:2]}, recebido {mascara.shape}"
        )

    mascara_expandida = mascara[:, :, None]
    soma_ponderada = np.sum(estados * mascara_expandida, axis=1)
    soma_mascara = np.clip(np.sum(mascara_expandida, axis=1), 1e-9, None)
    return (soma_ponderada / soma_mascara).astype(np.float32)


def normalizar_l2(vetores: np.ndarray) -> np.ndarray:
    """Normaliza vetores pela norma L2 no último eixo (mantém vetor nulo sem gerar NaN)."""
    arr = np.asarray(vetores, dtype=np.float32)
    normas = np.linalg.norm(arr, axis=-1, keepdims=True)
    return (arr / np.clip(normas, 1e-12, None)).astype(np.float32)


def _resolver_cache_dir(cache_dir: str | Path | None = None) -> str | None:
    """Resolve pasta de cache explícita; se omitida, deixa HF_HOME atuar nativamente."""
    if cache_dir is not None:
        return str(cache_dir)
    env_dir = os.getenv(VAR_CACHE_DIR)
    return env_dir if env_dir else None


def resolver_arquivo_onnx(arquivo_onnx: str | None = None) -> str:
    """Resolve o arquivo ONNX (padrão INT8; aceita aliases 'int8'/'fp32' ou caminho literal)."""
    bruto = arquivo_onnx if arquivo_onnx is not None else os.getenv(VAR_ONNX_FILE)
    if not bruto or not bruto.strip():
        return ARQUIVO_ONNX_PADRAO
    limpo = bruto.strip()
    return _ALIASES_ONNX.get(limpo.lower(), limpo)


class EmbedderLeve:
    """Executa inferência ONNX do modelo E5-small apenas para consultas."""

    def __init__(
        self,
        sessao: Any,
        tokenizer: Any,
        *,
        modelo: str = MODELO_EMBEDDING,
        arquivo_onnx: str = ARQUIVO_ONNX_PADRAO,
        max_length: int = MAX_COMPRIMENTO_TOKENS,
    ) -> None:
        self.modelo = modelo
        self.arquivo_onnx = arquivo_onnx
        self.max_length = max_length
        self._sessao = sessao
        self._tokenizer = tokenizer
        self._nomes_inputs = {inp.name for inp in sessao.get_inputs()}

    @classmethod
    def carregar(
        cls,
        modelo: str = MODELO_EMBEDDING,
        *,
        cache_dir: str | Path | None = None,
        arquivo_onnx: str | None = None,
        arquivo_tokenizer: str = ARQUIVO_TOKENIZER_PADRAO,
        max_length: int = MAX_COMPRIMENTO_TOKENS,
    ) -> "EmbedderLeve":
        """Baixa sob demanda (ou reutiliza cache) o ONNX e o tokenizer do Hugging Face."""
        from huggingface_hub import hf_hub_download
        import onnxruntime as ort
        from tokenizers import Tokenizer

        pasta_cache = _resolver_cache_dir(cache_dir)
        arquivo_resolvido = resolver_arquivo_onnx(arquivo_onnx)
        caminho_onnx = hf_hub_download(
            repo_id=modelo,
            filename=arquivo_resolvido,
            cache_dir=pasta_cache,
        )
        caminho_tokenizer = hf_hub_download(
            repo_id=modelo,
            filename=arquivo_tokenizer,
            cache_dir=pasta_cache,
        )

        tokenizer = Tokenizer.from_file(caminho_tokenizer)
        tokenizer.enable_truncation(max_length=max_length)
        tokenizer.no_padding()

        opcoes = ort.SessionOptions()
        # ORT_ENABLE_BASIC + sem arena/mem_pattern reduz o RSS e o pico de RAM do processo.
        opcoes.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        opcoes.enable_cpu_mem_arena = False
        opcoes.enable_mem_pattern = False
        sessao = ort.InferenceSession(
            caminho_onnx,
            sess_options=opcoes,
            providers=["CPUExecutionProvider"],
        )
        return cls(
            sessao=sessao,
            tokenizer=tokenizer,
            modelo=modelo,
            arquivo_onnx=arquivo_resolvido,
            max_length=max_length,
        )

    def gerar_embedding_consulta(self, pergunta: str) -> list[float]:
        """Gera o vetor normalizado (384 dim) para uma pergunta com prefixo 'query: '."""
        texto = prefixar_consulta(pergunta)
        enc = self._tokenizer.encode(texto)

        input_ids = np.asarray([enc.ids], dtype=np.int64)
        attention_mask = np.asarray([enc.attention_mask], dtype=np.int64)
        feeds: dict[str, np.ndarray] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self._nomes_inputs:
            feeds["token_type_ids"] = np.asarray([enc.type_ids], dtype=np.int64)

        hidden_states = self._sessao.run(None, feeds)[0]
        pooled = mean_pooling(hidden_states, attention_mask)
        normalizado = normalizar_l2(pooled)
        return [float(x) for x in normalizado[0]]


@dataclass
class _EstadoPrecarregamento:
    status: StatusEmbedder = "carregando"
    embedder: EmbedderLeve | None = None
    erro: Exception | None = None
    falhou_em: float | None = None
    thread: threading.Thread | None = None
    evento: threading.Event = field(default_factory=threading.Event)


_LOCK_CACHE = threading.Lock()
_CACHE_EMBEDDERS: dict[_ChaveCache, EmbedderLeve] = {}
_ESTADOS: dict[_ChaveCache, _EstadoPrecarregamento] = {}


def _chave_cache(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
) -> _ChaveCache:
    return (modelo, _resolver_cache_dir(cache_dir), resolver_arquivo_onnx(arquivo_onnx))


def _carregar_em_segundo_plano(
    chave: _ChaveCache,
    estado: _EstadoPrecarregamento,
) -> None:
    modelo, pasta_cache, arquivo_resolvido = chave
    ultimo_erro: Exception | None = None
    try:
        for tentativa in range(1, TENTATIVAS_PRECARREGAMENTO + 1):
            with _LOCK_CACHE:
                if _ESTADOS.get(chave) is not estado:
                    return
            try:
                instancia = EmbedderLeve.carregar(
                    modelo=modelo,
                    cache_dir=pasta_cache,
                    arquivo_onnx=arquivo_resolvido,
                )
            except Exception as exc:  # noqa: BLE001
                ultimo_erro = exc
                if tentativa < TENTATIVAS_PRECARREGAMENTO:
                    espera = ESPERA_BASE_S * (2 ** (tentativa - 1))
                    logger.warning(
                        "Falha ao pré-carregar embedder leve (%s / %s), tentativa %d/%d; nova tentativa em %.1fs: %s",
                        modelo,
                        arquivo_resolvido,
                        tentativa,
                        TENTATIVAS_PRECARREGAMENTO,
                        espera,
                        exc,
                    )
                    _dormir(espera)
                else:
                    logger.warning(
                        "Falha ao pré-carregar embedder leve (%s / %s), tentativa %d/%d; buscas seguirão em modo texto: %s",
                        modelo,
                        arquivo_resolvido,
                        tentativa,
                        TENTATIVAS_PRECARREGAMENTO,
                        exc,
                    )
            else:
                with _LOCK_CACHE:
                    if _ESTADOS.get(chave) is estado:
                        _CACHE_EMBEDDERS[chave] = instancia
                        estado.embedder = instancia
                        estado.erro = None
                        estado.falhou_em = None
                        estado.status = "pronto"
                logger.info("Embedder leve pronto (%s / %s).", modelo, arquivo_resolvido)
                return

        with _LOCK_CACHE:
            if _ESTADOS.get(chave) is estado:
                estado.erro = ultimo_erro
                estado.falhou_em = _agora()
                estado.status = "falhou"
    finally:
        estado.evento.set()


def precarregamento_habilitado() -> bool:
    """Pré-carregamento ligado por padrão; ORCAMENTO_PRECARREGAR_EMBEDDER=0 desliga (ex.: testes)."""
    return os.getenv(VAR_PRECARREGAR, "1").strip().lower() not in _VALORES_DESLIGADO


def iniciar_precarregamento_embedder(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
) -> bool:
    """Dispara carga do embedder em thread daemon (idempotente por chave).

    Cada rodada tenta até ``TENTATIVAS_PRECARREGAMENTO`` vezes com backoff exponencial.
    Retorna True se iniciou uma nova carga agora; False se já está carregando, pronto,
    aguardando ``INTERVALO_NOVA_RODADA_S`` após uma falha ou se o pré-carregamento
    está desligado por ORCAMENTO_PRECARREGAR_EMBEDDER.
    """
    if not precarregamento_habilitado():
        return False
    chave = _chave_cache(modelo, cache_dir=cache_dir, arquivo_onnx=arquivo_onnx)
    with _LOCK_CACHE:
        if chave in _CACHE_EMBEDDERS:
            return False
        existente = _ESTADOS.get(chave)
        if existente is not None:
            if existente.status != "falhou":
                return False
            if (
                existente.falhou_em is not None
                and (_agora() - existente.falhou_em) < INTERVALO_NOVA_RODADA_S
            ):
                return False
        estado = _EstadoPrecarregamento(status="carregando")
        thread = threading.Thread(
            target=_carregar_em_segundo_plano,
            args=(chave, estado),
            name="precarregar-embedder-leve",
            daemon=True,
        )
        estado.thread = thread
        _ESTADOS[chave] = estado

    thread.start()
    return True


def obter_embedder_leve_se_pronto(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
) -> EmbedderLeve | None:
    """Retorna o embedder já carregado em memória ou None, sem bloquear nem disparar carga."""
    chave = _chave_cache(modelo, cache_dir=cache_dir, arquivo_onnx=arquivo_onnx)
    with _LOCK_CACHE:
        return _CACHE_EMBEDDERS.get(chave)


def status_embedder_leve(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
) -> StatusEmbedder:
    """Retorna o estado atual do embedder leve para a configuração informada."""
    chave = _chave_cache(modelo, cache_dir=cache_dir, arquivo_onnx=arquivo_onnx)
    with _LOCK_CACHE:
        if chave in _CACHE_EMBEDDERS:
            return "pronto"
        estado = _ESTADOS.get(chave)
        return estado.status if estado is not None else "nao_iniciado"


def aguardar_precarregamento_embedder(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
    timeout: float | None = None,
) -> bool:
    """Aguarda a conclusão do pré-carregamento (se houver) e retorna True se ficou pronto."""
    chave = _chave_cache(modelo, cache_dir=cache_dir, arquivo_onnx=arquivo_onnx)
    with _LOCK_CACHE:
        if chave in _CACHE_EMBEDDERS:
            return True
        estado = _ESTADOS.get(chave)
    if estado is None:
        return False
    estado.evento.wait(timeout=timeout)
    with _LOCK_CACHE:
        return chave in _CACHE_EMBEDDERS


def obter_embedder_leve(
    modelo: str = MODELO_EMBEDDING,
    *,
    cache_dir: str | Path | None = None,
    arquivo_onnx: str | None = None,
) -> EmbedderLeve:
    """Retorna a instância carregada uma única vez por processo (síncrono, thread-safe)."""
    chave = _chave_cache(modelo, cache_dir=cache_dir, arquivo_onnx=arquivo_onnx)
    estado_espera: _EstadoPrecarregamento | None = None
    estado_proprio: _EstadoPrecarregamento | None = None

    with _LOCK_CACHE:
        instancia = _CACHE_EMBEDDERS.get(chave)
        if instancia is not None:
            return instancia
        existente = _ESTADOS.get(chave)
        if existente is not None and existente.status == "carregando":
            estado_espera = existente
        else:
            estado_proprio = _EstadoPrecarregamento(status="carregando")
            _ESTADOS[chave] = estado_proprio

    if estado_espera is not None:
        estado_espera.evento.wait()
        with _LOCK_CACHE:
            instancia = _CACHE_EMBEDDERS.get(chave)
            if instancia is not None:
                return instancia
            if estado_espera.erro is not None:
                raise estado_espera.erro
        raise RuntimeError(f"Carga do embedder leve não produziu instância ({chave[0]} / {chave[2]}).")

    assert estado_proprio is not None
    modelo_res, pasta_cache, arquivo_resolvido = chave
    try:
        instancia = EmbedderLeve.carregar(
            modelo=modelo_res,
            cache_dir=pasta_cache,
            arquivo_onnx=arquivo_resolvido,
        )
    except Exception as exc:
        with _LOCK_CACHE:
            if _ESTADOS.get(chave) is estado_proprio:
                estado_proprio.erro = exc
                estado_proprio.falhou_em = _agora()
                estado_proprio.status = "falhou"
        estado_proprio.evento.set()
        raise

    with _LOCK_CACHE:
        if _ESTADOS.get(chave) is estado_proprio:
            _CACHE_EMBEDDERS[chave] = instancia
            estado_proprio.embedder = instancia
            estado_proprio.status = "pronto"
    estado_proprio.evento.set()
    return instancia


def limpar_cache_embedder_leve() -> None:
    """Limpa o cache e os estados de pré-carregamento em memória (útil em testes)."""
    with _LOCK_CACHE:
        _CACHE_EMBEDDERS.clear()
        _ESTADOS.clear()
