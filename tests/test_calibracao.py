"""Testes do módulo calibracao (extração de trechos, CSV cego, leitura e kappa) sem rede."""
import csv
import json
from pathlib import Path

import pytest

from orcamento import calibracao
from orcamento.agente.agente import Chamada
from orcamento.calibracao import (
    COLUNAS_CSV,
    concordancia,
    extrair_trechos,
    gerar_csv_rotulagem,
    kappa_cohen,
    ler_rotulos,
)


# ------------------------------------------------------------------ kappa_cohen
def test_kappa_concordancia_total_com_variacao():
    a = [True, False, True, False]
    b = [True, False, True, False]
    assert kappa_cohen(a, b) == pytest.approx(1.0)


def test_kappa_discordancia_total_proporcoes_50_50():
    a = [True, True, False, False]
    b = [False, False, True, True]
    assert kappa_cohen(a, b) == pytest.approx(-1.0)


def test_kappa_exemplo_classico_50_itens():
    # Tabela de contingência clássica (n = 50):
    #   20 (sim, sim), 5 (sim, não), 10 (não, sim), 15 (não, não)
    #   po = (20 + 15) / 50 = 35 / 50 = 0,7
    #   P(A=sim) = 25/50 = 0,5 ; P(A=não) = 25/50 = 0,5
    #   P(B=sim) = 30/50 = 0,6 ; P(B=não) = 20/50 = 0,4
    #   pe = 0,5 * 0,6 + 0,5 * 0,4 = 0,3 + 0,2 = 0,5
    #   kappa = (po - pe) / (1 - pe) = (0,7 - 0,5) / (1 - 0,5) = 0,2 / 0,5 = 0,4
    a = [True] * 20 + [True] * 5 + [False] * 10 + [False] * 15
    b = [True] * 20 + [False] * 5 + [True] * 10 + [False] * 15
    assert kappa_cohen(a, b) == pytest.approx(0.4)


@pytest.mark.parametrize(
    "a,b",
    [
        ([True, True, True], [True, True, True]),
        ([False, False, False], [False, False, False]),
        ([], []),
    ],
)
def test_kappa_caso_degenerado_devolve_none(a, b):
    assert kappa_cohen(a, b) is None


def test_kappa_listas_tamanhos_diferentes_levanta_erro():
    with pytest.raises(ValueError, match="tamanhos diferentes"):
        kappa_cohen([True, False], [True])


# -------------------------------------------------------------- extrair_trechos
def test_extrair_trechos_json_documentos_busca_e_ignora_outras_ferramentas():
    payload_docs = json.dumps(
        {
            "anos_dos_dados": [2023],
            "pergunta": "creditos suplementares",
            "modo": "hibrido",
            "resultados": [
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 20,
                    "citacao": "LOA 2023, p. 20",
                    "trecho": "Art. 6º Autoriza créditos suplementares até 15%.",
                    "score": 0.92,
                    "url": "https://exemplo.invalid/loa-2023.pdf",
                },
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 21,
                    "citacao": "LOA 2023, p. 21",
                    "trecho": "Art. 10 Remanejamento no SOFIN.",
                    "score": 0.81,
                    "url": "https://exemplo.invalid/loa-2023.pdf",
                },
            ],
        },
        ensure_ascii=False,
    )
    chamadas = [
        Chamada("despesas_orgaos", {"limite": 5}, True, json.dumps({"total_geral": 100})),
        Chamada("documentos_busca", {"q": "creditos suplementares"}, True, payload_docs),
        Chamada("metadados", {}, True, json.dumps({"anos_disponiveis": [2023]})),
    ]

    assert extrair_trechos(chamadas) == [
        "LOA 2023, p. 20: Art. 6º Autoriza créditos suplementares até 15%.",
        "LOA 2023, p. 21: Art. 10 Remanejamento no SOFIN.",
    ]


def test_extrair_trechos_json_quebrado_devolve_texto_bruto():
    chamadas = [
        Chamada("documentos_busca", {"q": "saude"}, True, "  Trecho bruto sem JSON válido  "),
    ]
    assert extrair_trechos(chamadas) == ["Trecho bruto sem JSON válido"]


def test_extrair_trechos_ignora_chamada_com_erro():
    chamadas = [
        Chamada("documentos_busca", {"q": "saude"}, False, json.dumps({"erro": "HTTP 503"})),
    ]
    assert extrair_trechos(chamadas) == []


def test_extrair_trechos_deduplica_sobrepostos_preservando_ordem():
    busca_1 = json.dumps(
        {
            "resultados": [
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 20,
                    "trecho": "Art. 6º Autoriza créditos suplementares até 15%.",
                    "score": 0.92,
                },
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 21,
                    "trecho": "Art. 10 Remanejamento no SOFIN.",
                    "score": 0.81,
                },
                {
                    "titulo": "LDO 2023",
                    "pagina": 5,
                    "trecho": "Metas fiscais do exercício.",
                },
            ]
        },
        ensure_ascii=False,
    )
    busca_2 = json.dumps(
        {
            "resultados": [
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 21,
                    "trecho": "Art. 10 Remanejamento no SOFIN.",
                    "score": 0.99,
                },
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 25,
                    "trecho": "Art. 12 Reserva de contingência.",
                    "score": 0.85,
                },
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023 (título alternativo)",
                    "pagina": 20,
                    "trecho": "Art. 6º Autoriza créditos suplementares até 15%.",
                    "score": 0.70,
                },
                {
                    "titulo": "LDO 2023",
                    "pagina": 5,
                    "trecho": "Metas fiscais do exercício.",
                },
            ]
        },
        ensure_ascii=False,
    )
    chamadas = [
        Chamada("documentos_busca", {"q": "creditos"}, True, busca_1),
        Chamada("documentos_busca", {"q": "remanejamento"}, True, busca_2),
    ]

    assert extrair_trechos(chamadas) == [
        "LOA 2023, p. 20: Art. 6º Autoriza créditos suplementares até 15%.",
        "LOA 2023, p. 21: Art. 10 Remanejamento no SOFIN.",
        "LDO 2023, p. 5: Metas fiscais do exercício.",
        "LOA 2023, p. 25: Art. 12 Reserva de contingência.",
    ]


def test_extrair_trechos_mesma_pagina_trecho_diferente_mantem_ambos():
    payload = json.dumps(
        {
            "resultados": [
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 20,
                    "trecho": "Art. 6º Autoriza créditos suplementares até 15%.",
                },
                {
                    "documento": "loa-2023",
                    "titulo": "LOA 2023",
                    "pagina": 20,
                    "trecho": "Art. 7º Não entram no limite do art. 6º as despesas com pessoal.",
                },
            ]
        },
        ensure_ascii=False,
    )
    chamadas = [Chamada("documentos_busca", {"q": "art 6"}, True, payload)]

    assert extrair_trechos(chamadas) == [
        "LOA 2023, p. 20: Art. 6º Autoriza créditos suplementares até 15%.",
        "LOA 2023, p. 20: Art. 7º Não entram no limite do art. 6º as despesas com pessoal.",
    ]


def test_extrair_trechos_fallback_texto_bruto_sem_duplicata():
    chamadas = [
        Chamada("documentos_busca", {"q": "a"}, True, "  Trecho bruto A  "),
        Chamada("documentos_busca", {"q": "b"}, True, "Trecho bruto B"),
        Chamada("documentos_busca", {"q": "c"}, True, "Trecho bruto A"),
    ]
    assert extrair_trechos(chamadas) == ["Trecho bruto A", "Trecho bruto B"]


# --------------------------------------------------------- CSV e ler_rotulos
def _resultado_exemplo() -> dict:
    return {
        "meta": {"modelo_agente": "qwen2.5:7b", "modelo_juiz": "openai/gpt-oss-120b"},
        "casos": [
            {
                "id": "caso_ok_1",
                "pegadinha": False,
                "pergunta": "Qual o limite de créditos suplementares?",
                "referencia": "Até 15% da despesa fixada.",
                "pontos_obrigatorios": ["15%", "despesa fixada"],
                "resposta": "Até 15% da despesa fixada (LOA 2023, p. 20).",
                "trechos": ["LOA 2023, p. 20: Art. 6º até 15% da despesa fixada."],
                "ferramentas_chamadas": ["documentos_busca"],
                "veredito": {
                    "fiel": True,
                    "fiel_problema": None,
                    "correta": True,
                    "completa": True,
                    "faltou": [],
                },
                "erro_agente": None,
                "erro_juiz": None,
            },
            {
                "id": "caso_ok_2",
                "pegadinha": True,
                "pergunta": "Quantos servidores existem?",
                "referencia": "Não consta nos documentos.",
                "pontos_obrigatorios": ["diz que não está nos documentos"],
                "resposta": "A prefeitura tem 30 mil servidores.",
                "trechos": ["LOA 2023, p. 13: Estima a receita."],
                "ferramentas_chamadas": ["documentos_busca"],
                "veredito": {
                    "fiel": False,
                    "fiel_problema": "SENTINELA_PROBLEMA_JUIZ_SECRETO",
                    "correta": False,
                    "completa": False,
                    "faltou": ["SENTINELA_FALTOU_SECRETO"],
                },
                "erro_agente": None,
                "erro_juiz": None,
            },
            {
                "id": "caso_erro_agente",
                "pegadinha": False,
                "pergunta": "Pergunta que falhou",
                "referencia": "Ref",
                "pontos_obrigatorios": ["ponto"],
                "resposta": "",
                "trechos": [],
                "ferramentas_chamadas": [],
                "veredito": None,
                "erro_agente": "TimeoutError: API demorou",
                "erro_juiz": None,
            },
        ],
    }


def test_gerar_csv_rotulagem_cego_com_bom_separador_e_sem_erro_agente(tmp_path, capsys):
    destino = tmp_path / "rotulagem.csv"
    resumo = gerar_csv_rotulagem(_resultado_exemplo(), destino)

    assert resumo == {"escritos": 2, "ignorados_erro_agente": 1}
    saida_stdout = capsys.readouterr().out
    assert "1 caso(s) ignorado(s)" in saida_stdout

    bytes_brutos = destino.read_bytes()
    assert bytes_brutos.startswith(b"\xef\xbb\xbf")

    texto = bytes_brutos.decode("utf-8-sig")
    primeira_linha = texto.splitlines()[0]
    assert primeira_linha == ";".join(COLUNAS_CSV)

    # Rotulagem cega: nenhuma coluna nem valor do veredito do juiz pode vazar no CSV.
    assert "SENTINELA_PROBLEMA_JUIZ_SECRETO" not in texto
    assert "SENTINELA_FALTOU_SECRETO" not in texto
    for coluna_proibida in ("veredito", "fiel_problema", "faltou", "erro_juiz"):
        assert coluna_proibida not in primeira_linha.split(";")

    with destino.open("r", encoding="utf-8-sig", newline="") as arq:
        linhas = list(csv.DictReader(arq, delimiter=";"))

    assert [l["id"] for l in linhas] == ["caso_ok_1", "caso_ok_2"]
    for linha in linhas:
        assert linha["humano_fiel"] == ""
        assert linha["humano_correta"] == ""
        assert linha["humano_completa"] == ""
        assert linha["obs"] == ""


def test_csv_ida_e_volta_ler_rotulos_variacoes_booleanas(tmp_path):
    resultado = {
        "casos": [
            {"id": "c1", "pegadinha": False, "pergunta": "p1", "resposta": "r1",
             "trechos": [], "referencia": "ref", "pontos_obrigatorios": [], "erro_agente": None},
            {"id": "c2", "pegadinha": False, "pergunta": "p2", "resposta": "r2",
             "trechos": [], "referencia": "ref", "pontos_obrigatorios": [], "erro_agente": None},
            {"id": "c3", "pegadinha": False, "pergunta": "p3", "resposta": "r3",
             "trechos": [], "referencia": "ref", "pontos_obrigatorios": [], "erro_agente": None},
            {"id": "c4", "pegadinha": False, "pergunta": "p4", "resposta": "r4",
             "trechos": [], "referencia": "ref", "pontos_obrigatorios": [], "erro_agente": None},
        ]
    }
    csv_path = tmp_path / "rotulos.csv"
    gerar_csv_rotulagem(resultado, csv_path)

    with csv_path.open("r", encoding="utf-8-sig", newline="") as arq:
        linhas = list(csv.DictReader(arq, delimiter=";"))

    preenchimentos = [
        ("s", "N", "SIM"),
        ("Não", "nao", "1"),
        ("0", "True", "FALSE"),
        ("  sim  ", " n ", "true"),
    ]
    for linha, (vf, vc, vk) in zip(linhas, preenchimentos):
        linha["humano_fiel"] = vf
        linha["humano_correta"] = vc
        linha["humano_completa"] = vk

    with csv_path.open("w", encoding="utf-8-sig", newline="") as arq:
        writer = csv.DictWriter(arq, fieldnames=COLUNAS_CSV, delimiter=";")
        writer.writeheader()
        writer.writerows(linhas)

    lidos = ler_rotulos(csv_path)
    assert lidos == {
        "c1": {"fiel": True, "correta": False, "completa": True},
        "c2": {"fiel": False, "correta": False, "completa": True},
        "c3": {"fiel": False, "correta": True, "completa": False},
        "c4": {"fiel": True, "correta": False, "completa": True},
    }


@pytest.mark.parametrize(
    "coluna,valor_ruim",
    [
        ("humano_fiel", ""),
        ("humano_correta", "   "),
        ("humano_completa", "talvez"),
        ("humano_fiel", "2"),
    ],
)
def test_ler_rotulos_valor_invalido_ou_vazio_informa_id_e_coluna(tmp_path, coluna, valor_ruim):
    csv_path = tmp_path / "invalido.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as arq:
        writer = csv.DictWriter(arq, fieldnames=COLUNAS_CSV, delimiter=";")
        writer.writeheader()
        linha = {c: "" for c in COLUNAS_CSV}
        linha.update(
            {
                "id": "caso_problema_42",
                "humano_fiel": "sim",
                "humano_correta": "sim",
                "humano_completa": "nao",
            }
        )
        linha[coluna] = valor_ruim
        writer.writerow(linha)

    with pytest.raises(ValueError) as exc_info:
        ler_rotulos(csv_path)

    msg = str(exc_info.value)
    assert "caso_problema_42" in msg
    assert coluna in msg


# ------------------------------------------------------- concordancia e CLI
def test_concordancia_calcula_acordo_kappa_discordancias_e_conta_sem_veredito():
    resultado = {
        "casos": [
            {"id": "c1", "veredito": {"fiel": True, "correta": True, "completa": True}},
            {"id": "c2", "veredito": {"fiel": False, "correta": False, "completa": False}},
            {"id": "c3", "veredito": {"fiel": True, "correta": True, "completa": False}},
            {"id": "c4", "veredito": {"fiel": False, "correta": True, "completa": True}},
            {"id": "c5_erro_juiz", "veredito": None, "erro_juiz": "JuizErro: falhou"},
        ]
    }
    rotulos = {
        "c1": {"fiel": True, "correta": True, "completa": True},
        "c2": {"fiel": False, "correta": False, "completa": False},
        "c3": {"fiel": True, "correta": False, "completa": False},  # discorda em correta
        "c4": {"fiel": False, "correta": True, "completa": False},  # discorda em completa
        "c5_erro_juiz": {"fiel": True, "correta": True, "completa": True},
    }

    rel = concordancia(resultado, rotulos)
    assert rel["casos_avaliados"] == 4
    assert rel["casos_sem_veredito"] == 1
    assert rel["casos_sem_rotulo"] == 0

    assert rel["criterios"]["fiel"]["n"] == 4
    assert rel["criterios"]["fiel"]["acordo_pct"] == 100.0
    assert rel["criterios"]["fiel"]["kappa"] == pytest.approx(1.0)
    assert rel["criterios"]["fiel"]["discordancias"] == []

    assert rel["criterios"]["correta"]["acordo_pct"] == 75.0
    assert rel["criterios"]["correta"]["discordancias"] == [
        {"id": "c3", "juiz": True, "humano": False}
    ]

    assert rel["criterios"]["completa"]["acordo_pct"] == 75.0
    assert rel["criterios"]["completa"]["discordancias"] == [
        {"id": "c4", "juiz": True, "humano": False}
    ]


def test_cli_csv_e_medir(tmp_path, capsys):
    res_path = tmp_path / "20261220-1200_juiz_qwen_llama.json"
    res_path.write_text(json.dumps(_resultado_exemplo(), ensure_ascii=False), encoding="utf-8")
    csv_path = tmp_path / "cego.csv"

    assert calibracao.main(["csv", str(res_path), str(csv_path)]) == 0
    assert csv_path.exists()

    with csv_path.open("r", encoding="utf-8-sig", newline="") as arq:
        linhas = list(csv.DictReader(arq, delimiter=";"))
    linhas[0].update({"humano_fiel": "sim", "humano_correta": "sim", "humano_completa": "sim"})
    linhas[1].update({"humano_fiel": "nao", "humano_correta": "nao", "humano_completa": "nao"})
    with csv_path.open("w", encoding="utf-8-sig", newline="") as arq:
        w = csv.DictWriter(arq, fieldnames=COLUNAS_CSV, delimiter=";")
        w.writeheader()
        w.writerows(linhas)

    assert calibracao.main(["medir", str(res_path), str(csv_path)]) == 0
    out = capsys.readouterr().out
    assert "fiel" in out and "correta" in out and "completa" in out

    cal_path = Path(tmp_path / "20261220-1200_juiz_qwen_llama_calibracao.json")
    assert cal_path.exists()
    salvo = json.loads(cal_path.read_text(encoding="utf-8"))
    assert salvo["casos_avaliados"] == 2
    assert salvo["casos_sem_veredito"] == 1
    assert salvo["criterios"]["fiel"]["kappa"] == pytest.approx(1.0)
