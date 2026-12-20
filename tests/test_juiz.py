"""Testes do módulo juiz (LLM-as-a-Judge) sem rede, usando cliente falso."""
import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace as NS

import pytest

from orcamento.juiz import (
    BASE_URL_PADRAO,
    MAX_RETRIES_PADRAO,
    MODELO_PADRAO,
    TIMEOUT_PADRAO_S,
    VERSAO_PROMPT,
    JuizErro,
    Veredito,
    carregar_prompt,
    criar_cliente,
    interpretar,
    julgar,
)


def _resposta_llm(conteudo):
    return NS(choices=[NS(message=NS(content=conteudo))])


class ClienteJuizFalso:
    def __init__(self, retorno):
        self.retorno = retorno
        self.chamadas = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.chamadas.append(kw)
        return self.retorno


def test_interpretar_json_valido():
    bruto = json.dumps({
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": False,
        "faltou": ["citar a página da LOA"],
    })
    v = interpretar(bruto)
    assert v == Veredito(
        fiel=True,
        fiel_problema=None,
        correta=True,
        completa=False,
        faltou=("citar a página da LOA",),
        bruto=bruto,
        versao_prompt=VERSAO_PROMPT,
    )
    assert v.versao_prompt == "juiz_v1"
    with pytest.raises(FrozenInstanceError):
        v.fiel = False  # type: ignore[misc]


def test_interpretar_json_com_problema_de_fidelidade():
    bruto = json.dumps({
        "fiel": False,
        "fiel_problema": "Inventou percentual de 25% que não consta nos trechos.",
        "correta": False,
        "completa": True,
        "faltou": [],
    })
    v = interpretar(bruto)
    assert v.fiel is False
    assert v.fiel_problema == "Inventou percentual de 25% que não consta nos trechos."
    assert v.correta is False
    assert v.completa is True
    assert v.faltou == ()


@pytest.mark.parametrize("cerca", ["```json\n{corpo}\n```", "```\n{corpo}\n```", "  ```JSON\n{corpo}\n```  "])
def test_interpretar_json_em_bloco_markdown(cerca):
    corpo = json.dumps({
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": True,
        "faltou": [],
    })
    bruto = cerca.format(corpo=corpo)
    v = interpretar(bruto)
    assert v.fiel is True
    assert v.correta is True
    assert v.completa is True
    assert v.faltou == ()
    assert v.bruto == bruto
    assert v.versao_prompt == VERSAO_PROMPT


@pytest.mark.parametrize(
    "invalido",
    [
        "",
        "   ",
        "A resposta está fiel e correta.",
        "{invalido",
        'Aqui vai o resultado:\n```json\n{"fiel": true, "fiel_problema": null, "correta": true, "completa": true, "faltou": []}\n```',
        '["fiel", "correta"]',
        '"apenas uma string"',
        "123",
    ],
)
def test_interpretar_rejeita_json_invalido_ou_texto_solto(invalido):
    with pytest.raises(JuizErro):
        interpretar(invalido)


@pytest.mark.parametrize("chave_removida", ["fiel", "fiel_problema", "correta", "completa", "faltou"])
def test_interpretar_rejeita_chave_faltando(chave_removida):
    payload = {
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": True,
        "faltou": [],
    }
    del payload[chave_removida]
    with pytest.raises(JuizErro, match=chave_removida):
        interpretar(json.dumps(payload))


@pytest.mark.parametrize(
    "campo,valor_errado",
    [
        ("fiel", "sim"),
        ("fiel", 1),
        ("fiel", None),
        ("correta", "true"),
        ("correta", 0),
        ("completa", "nao"),
        ("fiel_problema", 42),
        ("fiel_problema", ["erro"]),
        ("faltou", "ponto X"),
        ("faltou", None),
        ("faltou", [123]),
        ("faltou", ["ok", None]),
    ],
)
def test_interpretar_rejeita_tipo_errado(campo, valor_errado):
    payload = {
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": False,
        "faltou": ["ponto X"],
    }
    payload[campo] = valor_errado
    with pytest.raises(JuizErro):
        interpretar(json.dumps(payload))


@pytest.mark.parametrize(
    "payload",
    [
        # completa=true com faltou não vazio
        {
            "fiel": True,
            "fiel_problema": None,
            "correta": True,
            "completa": True,
            "faltou": ["ponto que não deveria estar aqui"],
        },
        # completa=false com faltou vazio
        {
            "fiel": True,
            "fiel_problema": None,
            "correta": True,
            "completa": False,
            "faltou": [],
        },
        # completa=false com faltou apenas espaços
        {
            "fiel": True,
            "fiel_problema": None,
            "correta": True,
            "completa": False,
            "faltou": ["   "],
        },
        # fiel=true com fiel_problema preenchido
        {
            "fiel": True,
            "fiel_problema": "Inventou um percentual.",
            "correta": True,
            "completa": True,
            "faltou": [],
        },
    ],
)
def test_interpretar_rejeita_veredito_incoerente(payload):
    with pytest.raises(JuizErro, match="incoerente"):
        interpretar(json.dumps(payload))


def test_interpretar_aceita_fiel_true_com_fiel_problema_vazio():
    bruto = json.dumps({
        "fiel": True,
        "fiel_problema": "",
        "correta": True,
        "completa": True,
        "faltou": [],
    })
    v = interpretar(bruto)
    assert v.fiel is True
    assert v.fiel_problema == ""


def test_julgar_envia_temperature_zero_modelo_e_todos_os_campos(monkeypatch):
    monkeypatch.setenv("JUIZ_MODEL", "modelo-do-env")
    retorno = _resposta_llm(json.dumps({
        "fiel": True,
        "fiel_problema": None,
        "correta": True,
        "completa": True,
        "faltou": [],
    }))
    cliente = ClienteJuizFalso(retorno)

    v = julgar(
        pergunta="Qual o limite de créditos suplementares na LOA 2023?",
        trechos=["Art. 6º Autoriza créditos suplementares até 15%.", "LOA 2023, p. 20."],
        resposta="O limite autorizado é de 15% da despesa fixada (LOA 2023, p. 20).",
        referencia="Até 15% do total da despesa fixada, conforme Art. 6º da LOA 2023.",
        pontos_obrigatorios=["limite de 15%", "menção à despesa fixada"],
        cliente=cliente,
    )

    assert v.fiel is True and v.correta is True and v.completa is True
    assert v.versao_prompt == VERSAO_PROMPT
    assert len(cliente.chamadas) == 1

    kw = cliente.chamadas[0]
    assert kw["temperature"] == 0
    assert kw["model"] == "modelo-do-env"
    assert kw["response_format"] == {"type": "json_object"}

    mensagens = kw["messages"]
    assert mensagens[0]["role"] == "system"
    assert mensagens[1]["role"] == "user"
    conteudo_user = mensagens[1]["content"]
    assert "Qual o limite de créditos suplementares na LOA 2023?" in conteudo_user
    assert "Art. 6º Autoriza créditos suplementares até 15%." in conteudo_user
    assert "LOA 2023, p. 20." in conteudo_user
    assert "O limite autorizado é de 15% da despesa fixada (LOA 2023, p. 20)." in conteudo_user
    assert "Até 15% do total da despesa fixada, conforme Art. 6º da LOA 2023." in conteudo_user
    assert "limite de 15%" in conteudo_user
    assert "menção à despesa fixada" in conteudo_user


def test_julgar_usa_modelo_parametro_sobre_env_e_default_sem_env(monkeypatch):
    retorno = _resposta_llm(json.dumps({
        "fiel": True, "fiel_problema": None, "correta": True, "completa": True, "faltou": [],
    }))

    monkeypatch.setenv("JUIZ_MODEL", "modelo-do-env")
    c1 = ClienteJuizFalso(retorno)
    julgar("p", ["t"], "r", "ref", [], cliente=c1, modelo="modelo-explicito")
    assert c1.chamadas[0]["model"] == "modelo-explicito"

    monkeypatch.delenv("JUIZ_MODEL", raising=False)
    c2 = ClienteJuizFalso(retorno)
    julgar("p", ["t"], "r", "ref", [], cliente=c2)
    assert c2.chamadas[0]["model"] == MODELO_PADRAO
    assert MODELO_PADRAO == "openai/gpt-oss-120b"


def test_julgar_levanta_juiz_erro_quando_llm_devolve_resposta_invalida():
    cliente_texto = ClienteJuizFalso(_resposta_llm("Parece correta!"))
    with pytest.raises(JuizErro):
        julgar("p", ["t"], "r", "ref", [], cliente=cliente_texto)

    cliente_none = ClienteJuizFalso(_resposta_llm(None))
    with pytest.raises(JuizErro):
        julgar("p", ["t"], "r", "ref", [], cliente=cliente_none)

    cliente_vazio = ClienteJuizFalso(NS(choices=[]))
    with pytest.raises(JuizErro):
        julgar("p", ["t"], "r", "ref", [], cliente=cliente_vazio)


def test_falta_de_juiz_api_key_da_erro_claro(monkeypatch):
    monkeypatch.delenv("JUIZ_API_KEY", raising=False)
    with pytest.raises(ValueError, match="JUIZ_API_KEY"):
        julgar("p", ["t"], "r", "ref", [])

    monkeypatch.setenv("JUIZ_API_KEY", "   ")
    with pytest.raises(ValueError, match="JUIZ_API_KEY"):
        criar_cliente()


def test_criar_cliente_le_variaveis_de_ambiente_e_defaults(monkeypatch):
    capturado = {}

    class OpenAIFalsa:
        def __init__(self, **kw):
            capturado.clear()
            capturado.update(kw)

    import openai

    monkeypatch.setattr(openai, "OpenAI", OpenAIFalsa)

    monkeypatch.setenv("JUIZ_API_KEY", "chave-falsa-teste")
    monkeypatch.delenv("JUIZ_BASE_URL", raising=False)
    monkeypatch.delenv("JUIZ_TIMEOUT_S", raising=False)
    monkeypatch.delenv("JUIZ_MAX_RETRIES", raising=False)

    criar_cliente()
    assert capturado == {
        "base_url": BASE_URL_PADRAO,
        "api_key": "chave-falsa-teste",
        "timeout": TIMEOUT_PADRAO_S,
        "max_retries": MAX_RETRIES_PADRAO,
    }

    monkeypatch.setenv("JUIZ_BASE_URL", "https://endpoint.invalid/v1")
    monkeypatch.setenv("JUIZ_TIMEOUT_S", "45")
    monkeypatch.setenv("JUIZ_MAX_RETRIES", "3")

    criar_cliente()
    assert capturado == {
        "base_url": "https://endpoint.invalid/v1",
        "api_key": "chave-falsa-teste",
        "timeout": 45.0,
        "max_retries": 3,
    }


def test_prompt_versionado_trata_criterios_e_pegadinha():
    prompt = carregar_prompt()
    assert VERSAO_PROMPT == "juiz_v1"
    for termo in ("fiel", "fiel_problema", "correta", "completa", "faltou"):
        assert termo in prompt
    assert "NÃO consta nos documentos" in prompt
