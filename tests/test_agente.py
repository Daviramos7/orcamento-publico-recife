"""Testes do agente sem LLM real: um cliente falso devolve respostas roteirizadas."""
import json
from decimal import Decimal
from types import SimpleNamespace as NS

from orcamento.agente.agente import FRASE_SEM_DADO, MAX_ITERACOES, Agente
from orcamento.agente.ferramentas import gerar_ferramentas
from orcamento.agente.verificacao import (extrair_numeros, numeros_derivados, numeros_sem_suporte,
                                         tem_numero_de_dado)
from orcamento.api.app import app


def _tool_call(id_, nome, args):
    return NS(id=id_, function=NS(name=nome, arguments=json.dumps(args)))


def _msg(content=None, tool_calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls))])


class LLMFalso:
    def __init__(self, roteiro):
        self.roteiro, self.recebido = list(roteiro), []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.recebido.append(kw)
        return self.roteiro.pop(0)


def test_ferramentas_geradas_do_openapi():
    fs = {f.nome: f for f in gerar_ferramentas(app.openapi())}
    assert set(fs) == {
        "metadados", "orgaos", "despesas_orgaos", "despesas_evolucao_mensal",
        "despesas_credores_ranking", "despesas_funcoes", "receitas_origens", "receitas_itens",
        "receitas_evolucao_mensal", "comparativo_receita_despesa",
        "despesas_subfuncoes", "despesas_tipos_de_gasto", "documentos_busca"}
    params = fs["despesas_orgaos"].schema["function"]["parameters"]["properties"]
    assert params["medida"]["enum"] == ["empenhado", "liquidado", "pago"]
    assert params["medida"]["default"] == "liquidado"
    assert "liquidado" in params["medida"]["description"]
    assert fs["receitas_itens"].schema["function"]["parameters"]["required"] == ["busca"]
    assert fs["documentos_busca"].schema["function"]["parameters"]["required"] == ["q"]


def test_tool_documentos_separa_lei_de_execucao_e_pede_citacao():
    fs = {f.nome: f for f in gerar_ferramentas(app.openapi())}
    funcao = fs["documentos_busca"].schema["function"]
    assert fs["documentos_busca"].caminho == "/documentos/busca"
    assert "NÃO use para quanto foi gasto/arrecadado" in funcao["description"]
    assert "citacao" in funcao["description"]
    assert set(funcao["parameters"]["properties"]) == {"q", "k"}
    assert funcao["parameters"]["properties"]["k"]["default"] == 5


def test_prompt_v4_e_v1_mais_regra_de_documentos_e_padrao_segue_v1():
    from orcamento.agente.agente import PROMPT_PADRAO, PROMPTS
    assert PROMPT_PADRAO == "v1"
    assert set(PROMPTS) == {"v1", "v2", "v3", "v4"}
    v1, v4 = PROMPTS["v1"], PROMPTS["v4"]
    assert "documentos_busca" in v4 and "documentos_busca" not in v1
    assert "(LOA 2023, p. 20)" in v4
    # v4 = v1 com a regra 6 nova; a antiga regra 6 ("responda curto") vira 7
    regras_v1 = v1.split("\n6. ")
    assert v4.startswith(regras_v1[0] + "\n6. O que a LOA/lei diz")
    assert v4.endswith("\n7. " + regras_v1[1])


def _resultado_documentos(trecho: str) -> str:
    return json.dumps({"anos_dos_dados": [2023], "pergunta": "x", "modo": "texto", "resultados": [{
        "documento": "loa-2023", "titulo": "LOA 2023", "pagina": 13, "citacao": "LOA 2023, p. 13",
        "trecho": trecho, "score": 0.5, "url": "https://exemplo.invalid/loa.pdf"}]})


def test_numero_do_trecho_de_documento_tem_suporte():
    tool = _resultado_documentos("fixa a despesa em R$ 7.259.000.000 (sete bilhões...) e a "
                                 "reserva de contingência em 25.000.000,00")
    assert numeros_sem_suporte("A despesa fixada é de R$ 7.259.000.000 (LOA 2023, p. 13).", [tool]) == []
    assert numeros_sem_suporte("A reserva é de R$ 25.000.000,00.", [tool]) == []
    assert numeros_sem_suporte("A reserva é de R$ 26.000.000,00.", [tool]) == ["26.000.000,00"]


def test_numero_pt_br_fora_do_campo_trecho_nao_ganha_suporte():
    # Mesmo número, em outro campo string: comportamento de antes (só grupos de dígitos soltos).
    tool = json.dumps({"titulo": "despesa fixada R$ 7.259.000.000", "observacao": "25.000.000,00"})
    assert numeros_sem_suporte("R$ 7.259.000.000", [tool]) == ["7.259.000.000"]
    assert numeros_sem_suporte("R$ 25.000.000,00", [tool]) == ["25.000.000,00"]


def test_agente_com_documentos_busca_cita_numero_do_trecho_sem_alerta_e_sem_guardrail():
    tool = _resultado_documentos("Art. 3º A despesa total é fixada em R$ 7.259.000.000.")
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "documentos_busca", {"q": "despesa fixada"})]),
        _msg(content="A LOA fixa a despesa em R$ 7.259.000.000 (LOA 2023, p. 13)."),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(
        "O que a LOA 2023 diz sobre a despesa fixada?")
    assert resp.numeros_sem_suporte == []
    assert resp.guardrail is None
    assert resp.texto == "A LOA fixa a despesa em R$ 7.259.000.000 (LOA 2023, p. 13)."


def test_guardrail_ano_nao_age_quando_so_documentos_busca_foi_chamada():
    # documentos_busca devolve anos_dos_dados=[2023]; pergunta sobre 2023 segue sem guardrail.
    tool = _resultado_documentos("Art. 6º fica o Poder Executivo autorizado a abrir créditos "
                                 "suplementares até 15% do total da despesa fixada.")
    texto = "Autoriza créditos suplementares até 15% da despesa fixada (LOA 2023, p. 20)."
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "documentos_busca", {"q": "créditos suplementares"})]),
        _msg(content=texto),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(
        "O que a LOA 2023 diz sobre créditos suplementares?")
    assert resp.guardrail is None and resp.texto == texto


def test_guardrail_ano_age_em_documentos_busca_para_ano_ausente():
    tool = _resultado_documentos("Art. 6º fica o Poder Executivo autorizado a abrir créditos "
                                 "suplementares até 15% do total da despesa fixada.")
    texto = "Autoriza créditos suplementares até 15% da despesa fixada (LOA 2023, p. 20)."
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "documentos_busca", {"q": "créditos suplementares"})]),
        _msg(content=texto),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(
        "O que a LOA 2021 diz sobre créditos suplementares?")
    assert resp.guardrail == "ano [2021] fora de [2023]"
    assert resp.texto.startswith(FRASE_SEM_DADO)
    assert "2023" in resp.texto and "2021" in resp.texto
    assert resp.texto_llm == texto


def test_guardrail_ano_ignora_ano_de_numero_de_lei_com_ano_valido():
    tool = _resultado_documentos("Art. 6º fica o Poder Executivo autorizado a abrir créditos "
                                 "suplementares até 15% do total da despesa fixada.")
    texto = "Autoriza créditos suplementares até 15% da despesa fixada (LOA 2023, p. 20)."
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "documentos_busca", {"q": "créditos suplementares"})]),
        _msg(content=texto),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(
        "Segundo a Lei 18.955/2022, o que a LOA 2023 diz sobre créditos suplementares?")
    assert resp.guardrail is None and resp.texto == texto


def test_guardrail_ano_ignora_ano_de_numero_de_lei_sem_ano_solto():
    tool = _resultado_documentos("Art. 6º observados os preceitos da Lei 4.320/1964.")
    texto = "Segue os preceitos da Lei 4.320/1964 (LOA 2023, p. 13)."
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "documentos_busca", {"q": "Lei 4.320/1964"})]),
        _msg(content=texto),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(
        "O que diz a Lei 4.320/1964 sobre créditos suplementares?")
    assert resp.guardrail is None and resp.texto == texto


def test_loop_executa_tool_e_devolve_resultado_ao_llm():
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "despesas_orgaos", {"medida": "liquidado"})]),
        _msg(content="A Saúde liquidou R$ 1.668.250.043,27."),
    ])
    executadas = []

    def executar(nome, args):
        executadas.append((nome, args))
        return True, json.dumps({"valor": "1668250043.27"})

    resp = Agente(llm, "falso", [], executar).perguntar("Quanto a saúde gastou?")

    assert executadas == [("despesas_orgaos", {"medida": "liquidado"})]
    assert resp.texto == "A Saúde liquidou R$ 1.668.250.043,27."
    assert resp.iteracoes == 2 and resp.numeros_sem_suporte == []
    ultima = llm.recebido[1]["messages"]
    assert ultima[-1] == {"role": "tool", "tool_call_id": "c1", "content": '{"valor": "1668250043.27"}'}
    assert llm.recebido[0]["temperature"] == 0


def test_numero_inventado_e_detectado():
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "receitas_origens", {})]),
        _msg(content="Arrecadou R$ 7.882.016.730,69, cerca de R$ 9,1 bilhões a mais que 2022."),
    ])
    resp = Agente(llm, "falso", [], lambda n, a: (True, '{"total": "7882016730.69"}')).perguntar("x")
    assert resp.numeros_sem_suporte == ["9,1 bilhões"]


def test_argumentos_invalidos_viram_erro_para_o_llm_sem_quebrar():
    chamada = NS(id="c1", function=NS(name="orgaos", arguments="{nao é json"))
    llm = LLMFalso([_msg(tool_calls=[chamada]), _msg(content="ok")])
    resp = Agente(llm, "falso", [], lambda n, a: (True, "{}")).perguntar("x")
    assert resp.chamadas[0].ok is False and "erro" in resp.chamadas[0].resultado


def test_limite_de_iteracoes():
    loop = [_msg(tool_calls=[_tool_call(f"c{i}", "metadados", {})]) for i in range(MAX_ITERACOES)]
    resp = Agente(LLMFalso(loop), "falso", [], lambda n, a: (True, "{}")).perguntar("x")
    assert resp.texto.startswith(FRASE_SEM_DADO) and resp.iteracoes == MAX_ITERACOES


def test_extrair_numeros_formatos_brasileiros():
    nums = {n.texto: n.valor for n in extrair_numeros(
        "R$ 1.668.250.043,27 (21,38%), uns 1,67 bilhão; 660 milhões; api: 7882016730.69")}
    D = Decimal
    assert nums["1.668.250.043,27"] == D("1668250043.27")
    assert nums["21,38"] == D("21.38")
    assert nums["1,67 bilhão"] == D("1670000000")
    assert nums["660 milhões"] == D("660000000")
    assert nums["7882016730.69"] == D("7882016730.69")


def test_arredondamento_coerente_e_aceito_mas_errado_nao():
    tools = ['{"valor": "1668250043.27"}']
    assert numeros_sem_suporte("cerca de R$ 1,67 bilhão", tools) == []
    assert numeros_sem_suporte("cerca de R$ 1,70 bilhão", tools) == ["1,70 bilhão"]
    assert numeros_sem_suporte("em 2023, no mês 12, 3º lugar", tools) == []  # triviais
    assert numeros_sem_suporte("custou R$ 1,00", tools) == ["1,00"]  # dinheiro nunca é trivial
    assert numeros_sem_suporte("custou R$ 7", tools) == ["7"]


def test_versao_de_prompt_e_enviada_ao_llm():
    from orcamento.agente.agente import PROMPTS
    for versao, texto in PROMPTS.items():
        llm = LLMFalso([_msg(content="ok")])
        Agente(llm, "falso", [], lambda n, a: (True, "{}"), prompt_versao=versao).perguntar("x")
        assert llm.recebido[0]["messages"][0] == {"role": "system", "content": texto}
    assert "parâmetro ano" in PROMPTS["v2"] and "parâmetro ano" not in PROMPTS["v1"]


def test_ano_fica_fora_das_tools_do_agente():
    # Decisão guiada por eval: expor 'ano' derrubou o acerto do qwen2.5:7b (ver evals/README.md)
    for f in gerar_ferramentas(app.openapi()):
        assert "ano" not in f.schema["function"]["parameters"]["properties"], f.nome


def test_guardrail_ano_substitui_resposta_do_ano_errado():
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "despesas_orgaos", {})]),
        _msg(content="A Saúde gastou R$ 1.668.250.043,27."),
    ])
    tool = json.dumps({"anos_dos_dados": [2023], "total_geral": "1668250043.27"})
    resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar("Quanto a Saúde gastou em 2022?")
    assert resp.texto.startswith(FRASE_SEM_DADO) and "2023" in resp.texto and "2022" in resp.texto
    assert resp.texto_llm == "A Saúde gastou R$ 1.668.250.043,27."
    assert resp.guardrail == "ano [2022] fora de [2023]"


def test_guardrail_ano_nao_mexe_quando_ano_existe_ou_nao_ha_ano():
    tool = json.dumps({"anos_dos_dados": [2023], "total_geral": "10.00"})
    for pergunta in ["Quanto gastou em 2023?", "Quanto gastou?"]:
        llm = LLMFalso([_msg(tool_calls=[_tool_call("c1", "despesas_orgaos", {})]), _msg(content="R$ 10,00")])
        resp = Agente(llm, "falso", [], lambda n, a: (True, tool)).perguntar(pergunta)
        assert resp.texto == "R$ 10,00" and resp.guardrail is None


def test_assinatura_de_pensamento_volta_intacta_para_o_llm():
    """Gemini 3 exige que tool_calls[].extra_content volte no turno seguinte (senão HTTP 400)."""
    from openai.types.chat import ChatCompletion

    def completion(message):
        return ChatCompletion.model_validate({
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}]})

    chamada = {"id": "c1", "type": "function",
               "function": {"name": "metadados", "arguments": "{}"},
               "extra_content": {"google": {"thought_signature": "SIG123"}}}
    llm = LLMFalso([
        completion({"role": "assistant", "content": None, "tool_calls": [chamada]}),
        completion({"role": "assistant", "content": "ok"}),
    ])
    Agente(llm, "falso", [], lambda n, a: (True, "{}")).perguntar("x")
    assistente = llm.recebido[1]["messages"][2]
    assert assistente["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "SIG123"}}
    assert assistente["content"] == ""


def test_descricao_do_comparativo_desaconselha_uso_para_totais():
    fs = {f.nome: f for f in gerar_ferramentas(app.openapi())}
    desc = fs["comparativo_receita_despesa"].schema["function"]["description"]
    assert "NÃO use para" in desc and "intraorçamentárias" in desc


def test_executor_in_process_chama_a_mesma_api():
    from fastapi.testclient import TestClient

    from orcamento.agente.ferramentas import ExecutorHTTP

    fs = gerar_ferramentas(app.openapi())
    chamados = []

    class ClienteFalso:  # mesma interface do TestClient/httpx
        def get(self, caminho, params=None):
            chamados.append((caminho, params))
            return NS(status_code=200, text='{"ok": true}')

    ok, texto = ExecutorHTTP(fs, cliente=ClienteFalso())("despesas_orgaos", {"medida": "pago"})
    assert ok and chamados == [("/despesas/orgaos", {"medida": "pago"})]
    assert isinstance(TestClient(app), object)  # TestClient é aceito como cliente


def test_max_tokens_vai_para_o_llm_quando_configurado():
    llm = LLMFalso([_msg(content="ok")])
    Agente(llm, "m", [], lambda n, a: (True, "{}"), max_tokens=512).perguntar("oi")
    assert llm.recebido[0]["max_tokens"] == 512


def test_sem_max_tokens_o_parametro_nao_e_enviado():
    llm = LLMFalso([_msg(content="ok")])
    Agente(llm, "m", [], lambda n, a: (True, "{}")).perguntar("oi")
    assert "max_tokens" not in llm.recebido[0]


# ------------------------------------------------------------ números derivados (2026-11-18)
_SAUDE_DEZ = json.dumps({"orgao": "SAUDE", "valor": "247413487.31"})
_TOTAL_DEZ = json.dumps({"mes": "2023-12", "valor": "1135636483.78"})


def test_percentual_calculado_certo_e_derivado_nao_inventado():
    # Caso real (2026-11-05): o agente calculou 21,79% mesmo proibido. A conta está certa.
    texto = ("A Saúde gastou R$ 247.413.487,31 em dezembro, de R$ 1.135.636.483,78 da prefeitura, "
             "ou seja 21,79% do total.")
    assert numeros_sem_suporte(texto, [_SAUDE_DEZ, _TOTAL_DEZ]) == ["21,79"]   # estrito, como antes
    derivados = numeros_derivados(texto, [_SAUDE_DEZ, _TOTAL_DEZ])
    assert derivados == {"21,79": "247.413.487,31 ÷ 1.135.636.483,78 × 100"}


def test_conta_errada_continua_sem_suporte():
    texto = "R$ 247.413.487,31 de R$ 1.135.636.483,78, ou seja 25,00% do total."
    assert numeros_derivados(texto, [_SAUDE_DEZ, _TOTAL_DEZ]) == {}


def test_diferenca_e_soma_entre_numeros_citados():
    a = json.dumps({"valores": ["400.00", "100.00"]})
    assert numeros_derivados("Saúde R$ 400,00 e Educação R$ 100,00: diferença de R$ 300,00.", [a]) == {
        "300,00": "400,00 − 100,00"}


def test_operando_precisa_estar_citado_na_resposta():
    # 300 = 400 - 100, mas o 100 não aparece na resposta: não dá pra conferir, fica sem suporte.
    a = json.dumps({"valores": ["400.00", "100.00"]})
    assert numeros_derivados("A Saúde gastou R$ 400,00, R$ 300,00 a mais.", [a]) == {}


def test_tem_numero_de_dado_ignora_mes_e_posicao():
    assert not tem_numero_de_dado("Não tenho esse dado: não consegui concluir a consulta em 6 passos.")
    assert tem_numero_de_dado("Foram R$ 660.545.540,80.")


def test_ao_chamar_recebe_cada_consulta_na_ordem():
    llm = LLMFalso([
        _msg(tool_calls=[_tool_call("c1", "orgaos", {"busca": "saude"})]),
        _msg(tool_calls=[_tool_call("c2", "despesas_orgaos", {"limite": 1})]),
        _msg(content="ok"),
    ])
    vistos = []
    Agente(llm, "m", [], lambda n, a: (True, "{}")).perguntar("x", ao_chamar=lambda c: vistos.append(c.ferramenta))
    assert vistos == ["orgaos", "despesas_orgaos"]


def test_numero_de_lei_nao_e_dado_sem_suporte():
    from orcamento.agente.verificacao import extrair_numeros, numeros_sem_suporte
    resp = "A LOA 2023 (Lei 19.006/2022, p. 20) permite créditos até 15%; ver Lei nº 4.320/64."
    assert numeros_sem_suporte(resp, []) == []
    assert all(n.valor != 19006 for n in extrair_numeros(resp))
    # o dado em si continua sendo checado
    assert numeros_sem_suporte("Lei 19.006/2022 fixa R$ 7.259.000.000", []) == ["7.259.000.000"]


def test_leis_federais_plural_em_lista_com_no_nao_sobram():
    resp = (
        "Respeitados os preceitos das Leis Federais nº 4.320/1964 e nº 18.955/2022, "
        "além da Constituição Federal."
    )
    assert numeros_sem_suporte(resp, []) == []
    assert extrair_numeros(resp) == []


def test_leis_plural_em_lista_com_virgula_e_e_nao_sobram():
    resp = "Leis nº 4.320/64, 18.955/2022 e 19.006/2022"
    assert numeros_sem_suporte(resp, []) == []
    assert extrair_numeros(resp) == []


def test_decretos_plural_em_lista_nao_sobram():
    resp = "Decretos nº 1.234/2023 e 5.678/2023"
    assert numeros_sem_suporte(resp, []) == []
    assert extrair_numeros(resp) == []


def test_outras_normas_plural_em_lista_nao_sobram():
    resp = (
        "Conforme Leis Complementares nº 101/2000 e 131/2009, Portarias nº 12/2023 e nº 34/2023, "
        "Resoluções nº 5/2022 e 6/2022 e Emendas nº 10/2022 e nº 20/2022."
    )
    assert numeros_sem_suporte(resp, []) == []
    assert extrair_numeros(resp) == []


def test_lista_de_norma_nao_engole_valor_monetario():
    resp = "A Lei 19.006/2022 e R$ 7.259.000.000"
    assert numeros_sem_suporte(resp, []) == ["7.259.000.000"]


def test_lista_de_norma_nao_engole_percentual():
    resp = "Lei nº 4.320/64 e 15%"
    assert [n.valor for n in extrair_numeros(resp)] == [Decimal("15")]
