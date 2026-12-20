"""LLM-as-a-Judge para avaliação binária de respostas do agente sobre documentos."""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

VERSAO_PROMPT = "juiz_v1"

BASE_URL_PADRAO = "https://api.groq.com/openai/v1"
MODELO_PADRAO = "llama-3.3-70b-versatile"
TIMEOUT_PADRAO_S = 120.0
MAX_RETRIES_PADRAO = 8

_CHAVES_OBRIGATORIAS = ("fiel", "fiel_problema", "correta", "completa", "faltou")
_BLOCO_JSON = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_CAMINHO_PROMPT = Path(__file__).resolve().parent / "prompts" / f"{VERSAO_PROMPT}.md"


class JuizErro(Exception):
    """Erro levantado quando o juiz devolve uma resposta inválida ou fora do esquema."""


@dataclass(frozen=True)
class Veredito:
    """Veredito binário validado nos critérios de fidelidade, correção e completude."""

    fiel: bool
    fiel_problema: str | None
    correta: bool
    completa: bool
    faltou: tuple[str, ...]
    bruto: str
    versao_prompt: str = VERSAO_PROMPT


def carregar_prompt() -> str:
    """Lê o arquivo de prompt versionado correspondente a VERSAO_PROMPT."""
    return _CAMINHO_PROMPT.read_text(encoding="utf-8").strip()


def criar_cliente():
    """Cria cliente OpenAI-compatível do juiz usando apenas variáveis de ambiente."""
    api_key = os.getenv("JUIZ_API_KEY", "").strip()
    if not api_key:
        raise ValueError(
            "Variável de ambiente JUIZ_API_KEY não configurada; "
            "defina a chave do provedor para criar o cliente do juiz."
        )
    from openai import OpenAI

    return OpenAI(
        base_url=os.getenv("JUIZ_BASE_URL") or BASE_URL_PADRAO,
        api_key=api_key,
        max_retries=int(os.getenv("JUIZ_MAX_RETRIES") or str(MAX_RETRIES_PADRAO)),
        timeout=float(os.getenv("JUIZ_TIMEOUT_S") or str(TIMEOUT_PADRAO_S)),
    )


def _montar_entrada(
    pergunta: str,
    trechos: list[str],
    resposta: str,
    referencia: str,
    pontos_obrigatorios: list[str],
) -> str:
    trechos_txt = (
        "\n\n".join(f"[Trecho {i}]\n{trecho}" for i, trecho in enumerate(trechos, start=1))
        if trechos
        else "(nenhum trecho fornecido)"
    )
    pontos_txt = (
        "\n".join(f"- {ponto}" for ponto in pontos_obrigatorios)
        if pontos_obrigatorios
        else "(nenhum ponto obrigatório)"
    )
    return (
        f"## Pergunta\n{pergunta}\n\n"
        f"## Trechos recuperados\n{trechos_txt}\n\n"
        f"## Resposta do assistente\n{resposta}\n\n"
        f"## Resposta de referência\n{referencia}\n\n"
        f"## Pontos obrigatórios\n{pontos_txt}"
    )


def _extrair_json(texto: str) -> dict:
    candidato = texto.strip()
    if not candidato:
        raise JuizErro("Resposta do juiz vazia.")

    m = _BLOCO_JSON.match(candidato)
    if m:
        candidato = m.group(1).strip()

    try:
        dados = json.loads(candidato)
    except json.JSONDecodeError as exc:
        raise JuizErro(f"Resposta do juiz não é JSON válido: {exc}") from exc

    if not isinstance(dados, dict):
        raise JuizErro(f"Resposta do juiz deve ser um objeto JSON, veio {type(dados).__name__}.")
    return dados


def interpretar(texto: str) -> Veredito:
    """Faz parse e validação estrita do JSON retornado pelo juiz.

    Aceita JSON puro ou encapsulado em bloco ```json```. Qualquer formato inesperado,
    chave ausente ou tipo incompatível levanta JuizErro.
    """
    if not isinstance(texto, str):
        raise JuizErro(f"Resposta do juiz deve ser texto, veio {type(texto).__name__}.")

    dados = _extrair_json(texto)

    faltantes = [c for c in _CHAVES_OBRIGATORIAS if c not in dados]
    if faltantes:
        raise JuizErro(f"Chaves obrigatórias ausentes no veredito: {', '.join(faltantes)}.")

    for campo_bool in ("fiel", "correta", "completa"):
        if not isinstance(dados[campo_bool], bool):
            raise JuizErro(
                f"Campo '{campo_bool}' deve ser bool, veio {type(dados[campo_bool]).__name__}."
            )

    fiel_problema = dados["fiel_problema"]
    if fiel_problema is not None and not isinstance(fiel_problema, str):
        raise JuizErro(
            f"Campo 'fiel_problema' deve ser str ou None, veio {type(fiel_problema).__name__}."
        )

    faltou = dados["faltou"]
    if not isinstance(faltou, list) or not all(isinstance(item, str) for item in faltou):
        raise JuizErro("Campo 'faltou' deve ser uma lista de strings.")

    if dados["completa"] and faltou:
        raise JuizErro("Veredito incoerente: 'completa' é true, mas 'faltou' não está vazio.")
    if not dados["completa"] and not any(item.strip() for item in faltou):
        raise JuizErro("Veredito incoerente: 'completa' é false, mas 'faltou' está vazio.")
    if dados["fiel"] and fiel_problema is not None and fiel_problema.strip():
        raise JuizErro("Veredito incoerente: 'fiel' é true, mas 'fiel_problema' está preenchido.")

    return Veredito(
        fiel=dados["fiel"],
        fiel_problema=fiel_problema,
        correta=dados["correta"],
        completa=dados["completa"],
        faltou=tuple(faltou),
        bruto=texto,
        versao_prompt=VERSAO_PROMPT,
    )


def julgar(
    pergunta: str,
    trechos: list[str],
    resposta: str,
    referencia: str,
    pontos_obrigatorios: list[str],
    *,
    cliente=None,
    modelo: str | None = None,
) -> Veredito:
    """Avalia uma resposta chamando o LLM juiz e devolve um Veredito validado."""
    cliente_efetivo = criar_cliente() if cliente is None else cliente
    modelo_efetivo = modelo if modelo is not None else (os.getenv("JUIZ_MODEL") or MODELO_PADRAO)

    mensagens = [
        {"role": "system", "content": carregar_prompt()},
        {
            "role": "user",
            "content": _montar_entrada(
                pergunta=pergunta,
                trechos=trechos,
                resposta=resposta,
                referencia=referencia,
                pontos_obrigatorios=pontos_obrigatorios,
            ),
        },
    ]

    completion = cliente_efetivo.chat.completions.create(
        model=modelo_efetivo,
        messages=mensagens,
        temperature=0,
        response_format={"type": "json_object"},
    )

    choices = getattr(completion, "choices", None)
    if not choices:
        raise JuizErro("Resposta do juiz sem choices.")
    conteudo = getattr(choices[0].message, "content", None)
    if conteudo is None:
        raise JuizErro("Resposta do juiz sem conteúdo textual.")

    return interpretar(conteudo)
