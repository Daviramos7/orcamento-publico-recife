"""Remoção de cabeçalhos e rodapés repetidos por posição vertical em páginas de PDF."""
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
import re

LIMIAR_REPETICAO_PAGINAS = 0.30
FAIXA_CABECALHO_RODAPE = 0.08

# Declaração curta e exclusiva de unidade/escala monetária (ex.: "R$ 1,00",
# "R$ Milhares", "Em R$ 1.000", "em milhares de reais", "(Valores em R$ 1.000,00)").
# - Escala numérica após R$: apenas potências unitárias de 1.000 (1, 1,00, 1.000,
#   1.000,00, 1.000.000...) — valores arbitrários como "R$ 25.000.000" ou "R$ 150,00"
#   não casam.
# - Palavra de escala após R$: mil, milhar(es), milhão/milhões, bilhão/bilhões.
# - Frase por extenso: "[valores] em [(mil|milhares|milhões|bilhões) de] reais".
# A correspondência é aplicada à linha inteira (fullmatch) após normalização de
# espaços e remoção de parênteses/colchetes externos balanceados.
REGEX_UNIDADE_MONETARIA = re.compile(
    r"(?:(?:unidade|escala)\s*:\s*)?"
    r"(?:"
    r"(?:valores\s+)?(?:em\s+)?r\$\s*"
    r"(?:1(?:\.000)*(?:,00)?|mil(?:har(?:es)?)?|milh(?:[ãa]o|[õo]es)|bilh(?:[ãa]o|[õo]es))"
    r"|"
    r"(?:valores\s+)?em\s+(?:(?:mil|milhares|milh[õo]es|bilh[õo]es)\s+de\s+)?reais"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LinhaPagina:
    """Linha extraída de uma página com coordenadas verticais relativas à altura (0..1)."""

    texto: str
    y0_rel: float
    y1_rel: float


@dataclass(frozen=True)
class LinhaRemovida:
    """Resumo de um texto normalizado removido como cabeçalho ou rodapé repetido."""

    texto: str
    regiao: str
    paginas: int


def normalizar_linha(texto: str) -> str:
    """Remove caracteres nulos, espaços nas bordas e colapsa espaços internos."""
    return " ".join(texto.replace("\x00", "").split())


def eh_linha_de_unidade(texto: str) -> bool:
    """Retorna True se a linha declara exclusivamente unidade/escala monetária."""
    norm = normalizar_linha(texto)
    if not norm:
        return False
    if (norm.startswith("(") and norm.endswith(")")) or (
        norm.startswith("[") and norm.endswith("]")
    ):
        norm = norm[1:-1].strip()
    return bool(REGEX_UNIDADE_MONETARIA.fullmatch(norm))


def remover_cabecalhos_rodapes(
    paginas: Sequence[Sequence[LinhaPagina]],
    *,
    limiar_paginas: float = LIMIAR_REPETICAO_PAGINAS,
    faixa: float = FAIXA_CABECALHO_RODAPE,
) -> tuple[list[str], list[LinhaRemovida]]:
    """Remove linhas de cabeçalho/rodapé repetidas e retorna (textos_por_pagina, removidas).

    Uma ocorrência de linha é removida se, e somente se:
    - o documento tem pelo menos 2 páginas;
    - a linha não declara unidade/escala monetária (``eh_linha_de_unidade`` é ``False``);
    - o texto normalizado aparece na mesma faixa extrema (topo: ``y1_rel <= faixa``;
      rodapé: ``y0_rel >= 1 - faixa``) em pelo menos ``limiar_paginas`` das páginas
      do documento, e com frequência de páginas na faixa maior que no miolo;
    - a ocorrência em questão está dentro daquela faixa extrema.
    """
    if not 0.0 < limiar_paginas <= 1.0:
        raise ValueError(f"limiar_paginas deve estar em (0, 1], recebido {limiar_paginas!r}")
    if not 0.0 < faixa < 0.5:
        raise ValueError(f"faixa deve estar em (0, 0.5), recebido {faixa!r}")

    total_paginas = len(paginas)
    if total_paginas < 2:
        textos = [
            "\n".join(linha.texto.replace("\x00", "") for linha in pagina).strip()
            for pagina in paginas
        ]
        return textos, []

    limite_rodape = 1.0 - faixa
    paginas_topo: dict[str, set[int]] = defaultdict(set)
    paginas_rodape: dict[str, set[int]] = defaultdict(set)
    paginas_miolo: dict[str, set[int]] = defaultdict(set)

    for idx_pagina, linhas in enumerate(paginas):
        for linha in linhas:
            norm = normalizar_linha(linha.texto)
            if not norm or eh_linha_de_unidade(norm):
                continue
            if linha.y1_rel <= faixa:
                paginas_topo[norm].add(idx_pagina)
            elif linha.y0_rel >= limite_rodape:
                paginas_rodape[norm].add(idx_pagina)
            else:
                paginas_miolo[norm].add(idx_pagina)

    removidos_topo = {
        texto
        for texto, pags in paginas_topo.items()
        if len(pags) / total_paginas >= limiar_paginas and len(pags) > len(paginas_miolo[texto])
    }
    removidos_rodape = {
        texto
        for texto, pags in paginas_rodape.items()
        if len(pags) / total_paginas >= limiar_paginas and len(pags) > len(paginas_miolo[texto])
    }

    textos_limpos: list[str] = []
    for linhas in paginas:
        mantidas: list[str] = []
        for linha in linhas:
            texto_sem_nulo = linha.texto.replace("\x00", "")
            norm = normalizar_linha(texto_sem_nulo)
            if norm:
                if linha.y1_rel <= faixa and norm in removidos_topo:
                    continue
                if linha.y0_rel >= limite_rodape and norm in removidos_rodape:
                    continue
            mantidas.append(texto_sem_nulo)
        textos_limpos.append("\n".join(mantidas).strip())

    removidas = [
        LinhaRemovida(texto=texto, regiao="topo", paginas=len(paginas_topo[texto]))
        for texto in removidos_topo
    ] + [
        LinhaRemovida(texto=texto, regiao="rodape", paginas=len(paginas_rodape[texto]))
        for texto in removidos_rodape
    ]
    removidas.sort(key=lambda item: (-item.paginas, item.regiao, item.texto))
    return textos_limpos, removidas
