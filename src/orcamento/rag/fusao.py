"""Fusão de rankings (RRF) e constantes de busca sem dependência de LlamaIndex."""
from collections.abc import Hashable, Sequence
from typing import Literal, TypeVar

MODOS_BUSCA = ("hibrido", "vetor", "texto")
ModoBusca = Literal["hibrido", "vetor", "texto"]
RRF_K_PADRAO = 60

T = TypeVar("T", bound=Hashable)


def limite_candidatos_hibrido(k: int) -> int:
    """Quantidade de candidatos recuperados por lista antes da fusão RRF."""
    return max(k * 4, 20)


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
