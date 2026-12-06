"""Tipos e funções puras da camada RAG (sem dependência de bibliotecas de embedding/índice)."""
from dataclasses import dataclass

from orcamento.rag import ROTULOS_CITACAO


@dataclass(frozen=True)
class ResultadoBusca:
    score: float
    documento: str
    titulo: str
    pagina: int
    url: str
    trecho: str


def citar(documento: str, pagina: int) -> str:
    """Formata a citação legível de um trecho (ex.: 'LOA 2023, p. 20')."""
    rotulo = ROTULOS_CITACAO.get(documento, documento)
    return f"{rotulo}, p. {pagina}"


def formatar_trecho(texto: str, limite: int = 200) -> str:
    """Compacta espaços/quebras de linha e limita o trecho ao tamanho informado."""
    limpo = " ".join(texto.split())
    return limpo[:limite]
