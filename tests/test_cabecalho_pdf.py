"""Testes unitários da remoção de cabeçalhos e rodapés repetidos por posição vertical."""
import pytest

from orcamento.rag.cabecalho import (
    LinhaPagina,
    LinhaRemovida,
    eh_linha_de_unidade,
    normalizar_linha,
    remover_cabecalhos_rodapes,
)


def test_normalizar_linha_colapsa_espacos_e_remove_nulo():
    assert normalizar_linha("  PREFEITURA   DO\tRECIFE \x00 ") == "PREFEITURA DO RECIFE"
    assert normalizar_linha("   \t\n  ") == ""


def test_cabecalho_repetido_no_topo_sai_e_mesma_frase_no_meio_fica():
    paginas = [
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.04),
            LinhaPagina("ORÇAMENTO   ANUAL 2023", 0.04, 0.06),
            LinhaPagina("Art. 1º Estimativa da receita.", 0.30, 0.33),
        ],
        [
            LinhaPagina("  PREFEITURA DO RECIFE  ", 0.02, 0.04),
            LinhaPagina("ORÇAMENTO ANUAL 2023", 0.04, 0.06),
            LinhaPagina("PREFEITURA DO RECIFE", 0.45, 0.48),  # mesma frase no miolo: deve ficar
            LinhaPagina("Art. 2º Despesa fixada.", 0.50, 0.53),
        ],
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.04),
            LinhaPagina("ORÇAMENTO ANUAL 2023", 0.04, 0.06),
            LinhaPagina("Art. 3º Seguridade social.", 0.30, 0.33),
        ],
        [
            LinhaPagina("Art. 4º Sem cabeçalho nesta página.", 0.30, 0.33),
        ],
    ]

    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert textos == [
        "Art. 1º Estimativa da receita.",
        "PREFEITURA DO RECIFE\nArt. 2º Despesa fixada.",
        "Art. 3º Seguridade social.",
        "Art. 4º Sem cabeçalho nesta página.",
    ]
    assert removidas == [
        LinhaRemovida(texto="ORÇAMENTO ANUAL 2023", regiao="topo", paginas=3),
        LinhaRemovida(texto="PREFEITURA DO RECIFE", regiao="topo", paginas=3),
    ]


def test_rodape_repetido_no_fim_sai():
    paginas = [
        [
            LinhaPagina("Tabela página 1", 0.30, 0.33),
            LinhaPagina("Lei nº 19.006/2022", 0.94, 0.97),
        ],
        [
            LinhaPagina("Tabela página 2", 0.30, 0.33),
            LinhaPagina("Lei nº 19.006/2022", 0.94, 0.97),
        ],
        [
            LinhaPagina("Tabela página 3", 0.30, 0.33),
        ],
    ]

    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert textos == ["Tabela página 1", "Tabela página 2", "Tabela página 3"]
    assert removidas == [LinhaRemovida(texto="Lei nº 19.006/2022", regiao="rodape", paginas=2)]


def test_linha_repetida_abaixo_do_limiar_fica():
    paginas = [
        [LinhaPagina("CAPÍTULO I", 0.02, 0.05), LinhaPagina("Conteúdo 1", 0.30, 0.33)],
        [LinhaPagina("CAPÍTULO I", 0.02, 0.05), LinhaPagina("Conteúdo 2", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 3", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 4", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 5", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 6", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 7", 0.30, 0.33)],
        [LinhaPagina("Conteúdo 8", 0.30, 0.33)],
    ]

    # 2/8 = 25% < 30% -> não remove
    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert removidas == []
    assert textos[0] == "CAPÍTULO I\nConteúdo 1"
    assert textos[1] == "CAPÍTULO I\nConteúdo 2"


def test_documento_de_uma_pagina_nao_perde_nada():
    paginas = [
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.05),
            LinhaPagina("Art. 1º Conteúdo único.", 0.40, 0.43),
            LinhaPagina("Rodapé único", 0.95, 0.98),
        ]
    ]

    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert removidas == []
    assert textos == ["PREFEITURA DO RECIFE\nArt. 1º Conteúdo único.\nRodapé único"]


def test_linha_de_tabela_predominante_no_miolo_nao_sai_mesmo_na_faixa_extrema():
    # Simula célula/linha de tabela ("-" ou "TOTAL") presente no miolo em todas as páginas
    # e que eventualmente cai na faixa inferior em >= 30% das páginas.
    paginas = [
        [
            LinhaPagina("TOTAL", 0.50, 0.53),
            LinhaPagina("-", 0.50, 0.53),
            LinhaPagina("-", 0.95, 0.97),
        ],
        [
            LinhaPagina("TOTAL", 0.40, 0.43),
            LinhaPagina("-", 0.40, 0.43),
            LinhaPagina("-", 0.94, 0.96),
        ],
        [
            LinhaPagina("TOTAL", 0.60, 0.63),
            LinhaPagina("-", 0.60, 0.63),
        ],
    ]

    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert removidas == []
    assert textos[0].endswith("-")
    assert textos[1].endswith("-")


def test_parametros_invalidos_disparam_erro():
    with pytest.raises(ValueError, match="limiar_paginas"):
        remover_cabecalhos_rodapes([], limiar_paginas=0.0)
    with pytest.raises(ValueError, match="limiar_paginas"):
        remover_cabecalhos_rodapes([], limiar_paginas=1.5)
    with pytest.raises(ValueError, match="faixa"):
        remover_cabecalhos_rodapes([], faixa=0.0)
    with pytest.raises(ValueError, match="faixa"):
        remover_cabecalhos_rodapes([], faixa=0.5)


@pytest.mark.parametrize(
    "texto",
    [
        "R$ 1,00",
        "  R$   1,00  ",
        "R$1,00",
        "R$ 1",
        "R$ 1.000",
        "R$ 1.000,00",
        "Em R$ 1.000",
        "Valores em R$ 1.000,00",
        "(R$ 1,00)",
        "(Em R$ 1.000)",
        "R$ Milhares",
        "R$ mil",
        "R$ milhões",
        "R$ Milhoes",
        "Em R$ milhares",
        "em reais",
        "em milhares de reais",
        "Valores em milhares de reais",
        "(em milhões de reais)",
        "Unidade: R$ 1,00",
    ],
)
def test_eh_linha_de_unidade_aceita_escalas_monetarias(texto):
    assert eh_linha_de_unidade(texto) is True


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "   ",
        "R$ 25.000.000",
        "R$ 25.000.000,00",
        "R$ 7.259.000.000",
        "R$ 1.500,00",
        "R$ 100,00",
        "R$ 1,50",
        "Total: R$ 1.000,00",
        "Despesa fixada em R$ 1.000",
        "R$ 1,00 por habitante",
        "PREFEITURA DO RECIFE",
        "ORÇAMENTO ANUAL 2023",
    ],
)
def test_eh_linha_de_unidade_rejeita_valores_e_textos_comuns(texto):
    assert eh_linha_de_unidade(texto) is False


def test_linha_de_unidade_repetida_no_topo_permanece_enquanto_cabecalho_sai():
    paginas = [
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.04),
            LinhaPagina("R$ 1,00", 0.05, 0.07),
            LinhaPagina("R$ Milhares", 0.06, 0.075),
            LinhaPagina("Tabela de despesa página 1", 0.30, 0.33),
        ],
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.04),
            LinhaPagina("R$ 1,00", 0.05, 0.07),
            LinhaPagina("R$ Milhares", 0.06, 0.075),
            LinhaPagina("Tabela de despesa página 2", 0.30, 0.33),
        ],
        [
            LinhaPagina("PREFEITURA DO RECIFE", 0.02, 0.04),
            LinhaPagina("R$ 1,00", 0.05, 0.07),
            LinhaPagina("R$ Milhares", 0.06, 0.075),
            LinhaPagina("Tabela de despesa página 3", 0.30, 0.33),
        ],
    ]

    textos, removidas = remover_cabecalhos_rodapes(paginas, limiar_paginas=0.30, faixa=0.08)

    assert removidas == [LinhaRemovida(texto="PREFEITURA DO RECIFE", regiao="topo", paginas=3)]
    for idx, texto in enumerate(textos, start=1):
        assert "PREFEITURA DO RECIFE" not in texto
        assert "R$ 1,00" in texto
        assert "R$ Milhares" in texto
        assert f"Tabela de despesa página {idx}" in texto
