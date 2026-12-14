"""Camada RAG (LlamaIndex + pgvector) sobre documentos públicos do orçamento do Recife."""

SCHEMA = "rag"
TABELA = "chunks"
TABELA_FISICA = f"{SCHEMA}.data_{TABELA}"
MODELO_EMBEDDING = "intfloat/multilingual-e5-small"
DIMENSAO_EMBEDDING = 384
MIN_CARACTERES_ALFANUMERICOS = 90
CONFIG_FTS = "portuguese"
ROTULOS_CITACAO: dict[str, str] = {
    "loa-2023": "LOA 2023",
    "loa-2023-resumida": "LOA 2023 (resumida)",
}
ANOS_DOCUMENTOS: dict[str, int] = {
    "loa-2023": 2023,
    "loa-2023-resumida": 2023,
}
