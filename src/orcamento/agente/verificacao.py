"""Checagem de "grounding": todo número citado na resposta precisa ter vindo de uma tool.

Não confia no LLM: extrai os números do texto final e compara com os números presentes
nos JSONs retornados pela API. É a base do detector de alucinação dos evals.
"""
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# "1.668.250.043,27" | "21,38" | "7882016730.69" | "1,67 bilhão" | "660 milhões"
_NUM = re.compile(
    r"(R\$\s*)?(?<![\w.,])(-?\d{1,3}(?:\.\d{3})+(?:,\d+)?|-?\d+(?:[.,]\d+)?)"
    r"(\s*(?:bilh(?:ão|ões|ao|oes)|milh(?:ão|ões|ao|oes)|mil\b|bi\b|mi\b))?",
    re.IGNORECASE,
)
_ESCALAS = [("bilh", 10**9), ("bi", 10**9), ("milh", 10**6), ("mil", 10**3), ("mi", 10**6)]


@dataclass(frozen=True)
class NumeroCitado:
    texto: str
    valor: Decimal
    tolerancia: Decimal  # meia unidade da última casa escrita: "1,67 bilhão" -> ±5 milhões
    monetario: bool = False  # veio com "R$" na frente
    tem_decimais: bool = False

    def casa_com(self, alvo: Decimal) -> bool:
        return abs(self.valor - alvo) <= self.tolerancia


def _para_decimal(bruto: str) -> tuple[Decimal, int]:
    """Converte número escrito em pt-BR (ou com ponto decimal) e devolve (valor, casas)."""
    if "," in bruto:
        inteiro, frac = bruto.replace(".", "").split(",")
        return Decimal(f"{inteiro}.{frac}"), len(frac)
    if bruto.count(".") == 1 and len(bruto.split(".")[1]) != 3:
        return Decimal(bruto), len(bruto.split(".")[1])  # "7882016730.69" (formato da API)
    return Decimal(bruto.replace(".", "")), 0  # "1.234.567" = separador de milhar


# Número de norma ("Lei 19.006/2022", "Leis Federais nº 4.320/1964 e nº 18.955/2022",
# "LC 101/2000") é identificador, não dado: sai antes da extração, senão vira número sem
# suporte (falso positivo). Itens em lista (", " ou " e ") só entram se tiverem cara de
# norma ("nº X" ou "X/ano"), para não engolir valores ("e R$ 7 bi", "e 15%").
_REF_NORMATIVA = re.compile(
    r"\b(?:leis?(?:\s+complementar(?:es)?)?|lcs?|decretos?|portarias?|resolu[çc](?:[ãa]o|[õo]es)|emendas?)\s*"
    r"(?:(?:municipa(?:l|is)|estadua(?:l|is)|federa(?:l|is))\s*)?"
    r"(?:(?:n\.?[º°]s?\.?|n[º°o.]*)\s*)?\d+(?:\.\d{3})*(?:/(?:\d{4}|\d{2})(?![/\d]))?"
    r"(?:(?:,\s*(?:e\s+)?|\s+e\s+)(?:(?:n\.?[º°]s?\.?|no?\.)\s*\d+(?:\.\d{3})*(?:/(?:\d{4}|\d{2})(?![/\d]))?"
    r"|\d+(?:\.\d{3})*/(?:\d{4}|\d{2})(?![/\d])))*",
    re.IGNORECASE,
)


def extrair_numeros(texto: str) -> list[NumeroCitado]:
    numeros = []
    texto = _REF_NORMATIVA.sub(" ", texto)
    for m in _NUM.finditer(texto):
        try:
            valor, casas = _para_decimal(m.group(2))
        except (InvalidOperation, ValueError):
            continue
        escala = 1
        sufixo = (m.group(3) or "").strip().lower()
        for prefixo, fator in _ESCALAS:
            if sufixo.startswith(prefixo):
                escala = fator
                break
        meia_unidade = Decimal(5) / Decimal(10) ** (casas + 1)
        texto_num = (m.group(2) + (m.group(3) or "")).strip()
        numeros.append(NumeroCitado(texto_num, valor * escala, meia_unidade * escala,
                                    monetario=bool(m.group(1)), tem_decimais=casas > 0))
    return numeros


CAMPOS_TEXTO_LIVRE = {"trecho"}  # texto de documento (documentos_busca), números em pt-BR


def numeros_das_tools(resultados: list[str]) -> set[Decimal]:
    """Coleta todo valor numérico (número ou string numérica) dos JSONs das tools.

    Campos de texto livre (o 'trecho' de um documento) passam também pelo mesmo parser pt-BR
    da resposta: "7.259.000.000" vira 7259000000. Só neles, para não alargar o que conta como
    suporte nas saídas das tools de dados.
    """
    achados: set[Decimal] = set()

    def visitar(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in CAMPOS_TEXTO_LIVRE and isinstance(v, str):
                    achados.update(n.valor for n in extrair_numeros(v))
                visitar(v)
        elif isinstance(x, list):
            for v in x:
                visitar(v)
        elif isinstance(x, bool):
            return
        elif isinstance(x, (int, float)):
            achados.add(Decimal(str(x)))
        elif isinstance(x, str):
            try:
                achados.add(Decimal(x))
            except InvalidOperation:
                for n in re.findall(r"\d+", x):  # ex.: "2023-05" -> 2023 e 5
                    achados.add(Decimal(n))

    for r in resultados:
        try:
            visitar(json.loads(r))
        except json.JSONDecodeError:
            continue
    return achados


def eh_trivial(n: NumeroCitado) -> bool:
    """Números que não são 'dado' (mês, posição de ranking, ano de referência).

    Só inteiros pequenos ou anos, escritos sem centavos, sem escala e sem "R$".
    """
    if n.monetario or n.tem_decimais or n.tolerancia >= 1:
        return False
    return 0 <= n.valor <= 100 or 1990 <= n.valor <= 2100


def numeros_sem_suporte(resposta: str, resultados_tools: list[str], pergunta: str = "") -> list[str]:
    """Números citados na resposta que não aparecem em nenhuma saída de tool (nem na pergunta)."""
    base = numeros_das_tools(resultados_tools) | {n.valor for n in extrair_numeros(pergunta)}
    return [
        n.texto for n in extrair_numeros(resposta)
        if not eh_trivial(n) and not any(n.casa_com(alvo) for alvo in base)
    ]


# --------------------------------------------------------------- números derivados
# O prompt proíbe o LLM de fazer conta, mas ele às vezes faz (ex.: "21,79% do total"). Uma
# conta CERTA feita sobre números da API não é alucinação, e uma conta errada é. Para separar
# as duas, só aceitamos como operandos os números que a própria resposta cita E que vieram da
# API: com poucos operandos, a chance de uma coincidência aleatória é desprezível (usar todos
# os números das tools daria "explicação" para quase qualquer percentual).
def _operacoes(a: NumeroCitado, b: NumeroCitado):
    if b.valor != 0:
        yield a.valor / b.valor * 100, f"{a.texto} ÷ {b.texto} × 100"
        yield a.valor / b.valor, f"{a.texto} ÷ {b.texto}"
    yield a.valor + b.valor, f"{a.texto} + {b.texto}"
    yield a.valor - b.valor, f"{a.texto} − {b.texto}"


def numeros_derivados(resposta: str, resultados_tools: list[str], pergunta: str = "") -> dict[str, str]:
    """Números sem suporte direto que são uma conta (÷, ×100, +, −) entre dois números da
    resposta que vieram da API. Devolve {número: conta que o explica}."""
    base = numeros_das_tools(resultados_tools) | {n.valor for n in extrair_numeros(pergunta)}
    citados = [n for n in extrair_numeros(resposta) if not eh_trivial(n)]
    apoiados = [n for n in citados if any(n.casa_com(alvo) for alvo in base)]
    derivados: dict[str, str] = {}
    for n in citados:
        if n in apoiados or n.texto in derivados:
            continue
        for a in apoiados:
            for b in apoiados:
                if a is b:
                    continue
                conta = next((txt for val, txt in _operacoes(a, b) if n.casa_com(val)), None)
                if conta:
                    derivados[n.texto] = conta
                    break
            if n.texto in derivados:
                break
    return derivados


def tem_numero_de_dado(texto: str) -> bool:
    """A resposta cita algum número que é dado (não só mês, posição ou ano)?"""
    return any(not eh_trivial(n) for n in extrair_numeros(texto))
