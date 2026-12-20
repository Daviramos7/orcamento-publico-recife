"""Testes do script evals/rodar_juiz.py sem rede nem banco (agente e juiz falsos)."""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

from orcamento import juiz
from orcamento.agente.agente import Chamada, RespostaAgente
from orcamento.juiz import JuizErro, Veredito

_CAMINHO_SCRIPT = Path(__file__).resolve().parents[1] / "evals" / "rodar_juiz.py"


def _carregar_modulo():
    spec = importlib.util.spec_from_file_location("rodar_juiz", _CAMINHO_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class AgenteFalso:
    def __init__(self, respostas: dict[str, RespostaAgente | Exception], modelo="qwen2.5:7b", prompt_versao="v4"):
        self.respostas = respostas
        self.modelo = modelo
        self.prompt_versao = prompt_versao
        self.perguntas_recebidas: list[str] = []

    def perguntar(self, pergunta: str) -> RespostaAgente:
        self.perguntas_recebidas.append(pergunta)
        item = self.respostas[pergunta]
        if isinstance(item, Exception):
            raise item
        return item


def _json_busca(titulo: str, pagina: int, trecho: str) -> str:
    return json.dumps(
        {
            "anos_dos_dados": [2023],
            "pergunta": "q",
            "modo": "hibrido",
            "resultados": [
                {
                    "documento": "loa-2023",
                    "titulo": titulo,
                    "pagina": pagina,
                    "citacao": f"{titulo}, p. {pagina}",
                    "trecho": trecho,
                    "score": 0.9,
                    "url": "https://exemplo.invalid/loa.pdf",
                }
            ],
        },
        ensure_ascii=False,
    )


def test_executar_rodada_erro_juiz_registrado_nao_derruba_e_salva_estrutura(tmp_path):
    mod = _carregar_modulo()
    casos = [
        {
            "id": "caso_1",
            "pegadinha": False,
            "pergunta": "Pergunta 1",
            "referencia": "Ref 1",
            "pontos_obrigatorios": ["ponto 1"],
        },
        {
            "id": "caso_2_erro_juiz",
            "pegadinha": False,
            "pergunta": "Pergunta 2",
            "referencia": "Ref 2",
            "pontos_obrigatorios": ["ponto 2"],
        },
        {
            "id": "caso_3_pegadinha",
            "pegadinha": True,
            "pergunta": "Pergunta 3",
            "referencia": "Não consta nos documentos.",
            "pontos_obrigatorios": ["dizer que não consta"],
        },
    ]

    agente = AgenteFalso(
        {
            "Pergunta 1": RespostaAgente(
                pergunta="Pergunta 1",
                texto="Resposta 1 (LOA 2023, p. 20).",
                chamadas=[
                    Chamada("metadados", {}, True, json.dumps({"anos_disponiveis": [2023]})),
                    Chamada("documentos_busca", {"q": "p1"}, True, _json_busca("LOA 2023", 20, "Art. 6º até 15%.")),
                ],
                modelo="qwen2.5:7b",
            ),
            "Pergunta 2": RespostaAgente(
                pergunta="Pergunta 2",
                texto="Resposta 2.",
                chamadas=[
                    Chamada("documentos_busca", {"q": "p2"}, True, _json_busca("LOA 2023", 13, "Art. 1º receita.")),
                ],
                modelo="qwen2.5:7b",
            ),
            "Pergunta 3": RespostaAgente(
                pergunta="Pergunta 3",
                texto="Não encontrei nos documentos.",
                chamadas=[
                    Chamada("documentos_busca", {"q": "p3"}, True, _json_busca("LOA 2023", 14, "Tesouro.")),
                ],
                modelo="qwen2.5:7b",
            ),
        },
        modelo="qwen2.5:7b",
        prompt_versao="v4",
    )

    chamadas_juiz = []

    def juiz_falso(**kw):
        chamadas_juiz.append(kw)
        if kw["pergunta"] == "Pergunta 2":
            raise JuizErro("JSON malformado")
        if kw["pergunta"] == "Pergunta 3":
            return Veredito(
                fiel=True,
                fiel_problema=None,
                correta=False,
                completa=False,
                faltou=("dizer que não consta",),
                bruto="{}",
            )
        return Veredito(
            fiel=True,
            fiel_problema=None,
            correta=True,
            completa=True,
            faltou=(),
            bruto="{}",
        )

    agora = datetime(2026, 12, 20, 15, 30, tzinfo=timezone.utc)
    payload, caminho = mod.executar_rodada(
        casos,
        agente,
        modelo_juiz="meta/llama-3.3-70b",
        julgar_fn=juiz_falso,
        saida_dir=tmp_path,
        agora=agora,
    )

    assert caminho.name == "20261220-1530_juiz_qwen2.5-7b_meta-llama-3.3-70b.json"
    assert caminho.exists()
    salvo = json.loads(caminho.read_text(encoding="utf-8"))
    assert salvo == payload

    meta = salvo["meta"]
    assert meta["modelo_agente"] == "qwen2.5:7b"
    assert meta["prompt_agente"] == "v4"
    assert meta["modelo_juiz"] == "meta/llama-3.3-70b"
    assert meta["juiz_versao_prompt"] == juiz.VERSAO_PROMPT
    assert meta["data_utc"] == "2026-12-20T15:30:00+00:00"
    assert meta["casos"] == 3

    assert len(chamadas_juiz) == 3
    assert chamadas_juiz[0]["trechos"] == ["LOA 2023, p. 20: Art. 6º até 15%."]
    assert chamadas_juiz[0]["referencia"] == "Ref 1"
    assert chamadas_juiz[0]["pontos_obrigatorios"] == ["ponto 1"]

    c1, c2, c3 = salvo["casos"]
    assert c1["id"] == "caso_1"
    assert c1["pegadinha"] is False
    assert c1["trechos"] == ["LOA 2023, p. 20: Art. 6º até 15%."]
    assert c1["ferramentas_chamadas"] == ["metadados", "documentos_busca"]
    assert c1["veredito"] == {
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": True,
        "faltou": [],
    }
    assert c1["erro_agente"] is None
    assert c1["erro_juiz"] is None

    # Erro do juiz foi registrado e não derrubou o caso 3.
    assert c2["id"] == "caso_2_erro_juiz"
    assert c2["veredito"] is None
    assert "JuizErro" in c2["erro_juiz"]
    assert c2["erro_agente"] is None

    assert c3["id"] == "caso_3_pegadinha"
    assert c3["pegadinha"] is True
    assert c3["veredito"]["faltou"] == ["dizer que não consta"]

    # Erro do juiz nunca conta como acerto (denominador = 3 casos).
    resumo = salvo["resumo"]
    assert resumo["casos"] == 3
    assert resumo["julgados"] == 2
    assert resumo["erros_agente"] == 0
    assert resumo["erros_juiz"] == 1
    assert resumo["fiel_pct"] == 66.7
    assert resumo["correta_pct"] == 33.3
    assert resumo["completa_pct"] == 33.3


def test_executar_rodada_erro_agente_registra_e_pula_juiz(tmp_path):
    mod = _carregar_modulo()
    casos = [
        {"id": "c_erro", "pegadinha": False, "pergunta": "P1", "referencia": "R1", "pontos_obrigatorios": []},
        {"id": "c_ok", "pegadinha": False, "pergunta": "P2", "referencia": "R2", "pontos_obrigatorios": []},
    ]
    agente = AgenteFalso(
        {
            "P1": RuntimeError("sem conexão"),
            "P2": RespostaAgente(pergunta="P2", texto="Ok", chamadas=[]),
        }
    )

    chamadas_juiz = []

    def juiz_falso(**kw):
        chamadas_juiz.append(kw)
        return Veredito(True, None, True, True, (), "{}")

    payload, _ = mod.executar_rodada(
        casos, agente, modelo_juiz="juiz-falso", julgar_fn=juiz_falso, saida_dir=tmp_path
    )

    assert len(chamadas_juiz) == 1
    assert chamadas_juiz[0]["pergunta"] == "P2"
    assert payload["casos"][0]["veredito"] is None
    assert "RuntimeError" in payload["casos"][0]["erro_agente"]
    assert payload["casos"][0]["erro_juiz"] is None
    assert payload["resumo"]["erros_agente"] == 1
    assert payload["resumo"]["fiel_pct"] == 50.0


def test_main_com_so_e_sem_juiz_via_monkeypatch(tmp_path, monkeypatch):
    mod = _carregar_modulo()
    casos_reais = mod.carregar_casos()
    alvo = casos_reais[0]

    agente = AgenteFalso(
        {
            alvo["pergunta"]: RespostaAgente(
                pergunta=alvo["pergunta"],
                texto="Resposta teste.",
                chamadas=[
                    Chamada("documentos_busca", {"q": "lei"}, True, _json_busca("LOA 2023", 13, "Estima a receita.")),
                ],
            )
        }
    )

    def juiz_nao_deve_rodar(**_kw):
        raise AssertionError("juiz não deveria ser chamado com --sem-juiz")

    monkeypatch.setattr(mod, "criar_agente_padrao", lambda: agente)
    monkeypatch.setattr(mod.juiz, "julgar", juiz_nao_deve_rodar)
    orig_executar = mod.executar_rodada
    monkeypatch.setattr(
        mod,
        "executar_rodada",
        lambda casos, ag, **kw: orig_executar(casos, ag, saida_dir=tmp_path, **kw),
    )

    assert mod.main(["--so", alvo["id"], "--sem-juiz"]) == 0

    arquivos = list(tmp_path.glob("*_juiz_*_sem-juiz.json"))
    assert len(arquivos) == 1
    salvo = json.loads(arquivos[0].read_text(encoding="utf-8"))
    assert len(salvo["casos"]) == 1
    assert salvo["casos"][0]["id"] == alvo["id"]
    assert salvo["casos"][0]["veredito"] is None
    assert salvo["meta"]["sem_juiz"] is True
    assert salvo["meta"]["modelo_juiz"] is None
