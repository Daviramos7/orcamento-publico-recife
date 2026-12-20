"""Calibração do LLM-as-a-Judge: extração de trechos, CSV cego de rotulagem e concordância."""
import argparse
import csv
import json
import sys
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

CRITERIOS = ("fiel", "correta", "completa")

COLUNAS_CSV = (
    "id",
    "pegadinha",
    "pergunta",
    "resposta",
    "trechos",
    "referencia",
    "pontos_obrigatorios",
    "humano_fiel",
    "humano_correta",
    "humano_completa",
    "obs",
)

_COLUNAS_ROTULO = (
    ("humano_fiel", "fiel"),
    ("humano_correta", "correta"),
    ("humano_completa", "completa"),
)

_VALORES_TRUE = {"s", "sim", "1", "true"}
_VALORES_FALSE = {"n", "nao", "0", "false"}


def _normalizar(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto.strip().lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def extrair_trechos(chamadas: Sequence[Any]) -> list[str]:
    """Extrai trechos das chamadas da ferramenta ``documentos_busca``.

    Aceita instâncias de ``Chamada`` ou dicionários com ``ferramenta``, ``resultado`` e
    (opcionalmente) ``ok``. Cada item de ``resultados`` no JSON de ``/documentos/busca``
    vira ``"<titulo>, p. <pagina>: <trecho>"``. Se o JSON não puder ser decodificado,
    devolve o texto bruto como um único trecho. Remove duplicatas preservando a primeira
    ocorrência e a ordem.
    """
    trechos: list[str] = []
    vistos: set[tuple[Any, ...]] = set()
    for chamada in chamadas:
        if isinstance(chamada, dict):
            ferramenta = chamada.get("ferramenta")
            resultado = chamada.get("resultado", "")
            ok = chamada.get("ok", True)
        else:
            ferramenta = getattr(chamada, "ferramenta", None)
            resultado = getattr(chamada, "resultado", "")
            ok = getattr(chamada, "ok", True)

        if ferramenta != "documentos_busca" or not ok:
            continue

        if not isinstance(resultado, str):
            bruto = str(resultado).strip()
            chave_bruto = ("bruto", bruto)
            if bruto and chave_bruto not in vistos:
                vistos.add(chave_bruto)
                trechos.append(bruto)
            continue

        try:
            dados = json.loads(resultado)
        except json.JSONDecodeError:
            bruto = resultado.strip()
            chave_bruto = ("bruto", bruto)
            if bruto and chave_bruto not in vistos:
                vistos.add(chave_bruto)
                trechos.append(bruto)
            continue

        if isinstance(dados, dict):
            itens = dados.get("resultados")
        elif isinstance(dados, list):
            itens = dados
        else:
            itens = None

        if not isinstance(itens, list):
            continue

        for item in itens:
            if not isinstance(item, dict):
                continue
            documento = item.get("documento") or item.get("titulo") or ""
            titulo = item.get("titulo") or item.get("documento") or ""
            pagina = item.get("pagina")
            trecho = item.get("trecho") or ""
            chave = ("item", documento, pagina, trecho)
            if chave in vistos:
                continue
            vistos.add(chave)
            if pagina is not None:
                trechos.append(f"{titulo}, p. {pagina}: {trecho}")
            else:
                trechos.append(f"{titulo}: {trecho}")

    return trechos


def gerar_csv_rotulagem(resultado_json: dict, caminho: Path | str) -> dict[str, int]:
    """Gera CSV UTF-8 com BOM e separador ``;`` para rotulagem humana cega.

    Nunca inclui colunas ou valores do veredito do juiz. Casos com ``erro_agente``
    são ignorados e reportados.
    """
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)

    escritos = 0
    ignorados_erro_agente = 0

    with destino.open("w", encoding="utf-8-sig", newline="") as arq:
        writer = csv.DictWriter(arq, fieldnames=COLUNAS_CSV, delimiter=";")
        writer.writeheader()

        for caso in resultado_json.get("casos", []):
            if caso.get("erro_agente"):
                ignorados_erro_agente += 1
                continue

            trechos_val = caso.get("trechos", [])
            if isinstance(trechos_val, list):
                trechos_txt = "\n\n".join(str(t) for t in trechos_val)
            else:
                trechos_txt = str(trechos_val or "")

            pontos_val = caso.get("pontos_obrigatorios", [])
            if isinstance(pontos_val, list):
                pontos_txt = "\n".join(f"- {p}" for p in pontos_val)
            else:
                pontos_txt = str(pontos_val or "")

            writer.writerow(
                {
                    "id": caso.get("id", ""),
                    "pegadinha": "sim" if caso.get("pegadinha") else "nao",
                    "pergunta": caso.get("pergunta", ""),
                    "resposta": caso.get("resposta", ""),
                    "trechos": trechos_txt,
                    "referencia": caso.get("referencia", ""),
                    "pontos_obrigatorios": pontos_txt,
                    "humano_fiel": "",
                    "humano_correta": "",
                    "humano_completa": "",
                    "obs": "",
                }
            )
            escritos += 1

    if ignorados_erro_agente:
        print(f"Aviso: {ignorados_erro_agente} caso(s) ignorado(s) por erro do agente.")

    return {"escritos": escritos, "ignorados_erro_agente": ignorados_erro_agente}


def _interpretar_bool_rotulo(valor: str | None, caso_id: str, coluna: str) -> bool:
    if valor is None or not valor.strip():
        raise ValueError(f"Célula vazia no CSV de rotulagem: id='{caso_id}', coluna='{coluna}'.")

    norm = _normalizar(valor)
    if norm in _VALORES_TRUE:
        return True
    if norm in _VALORES_FALSE:
        return False
    raise ValueError(
        f"Valor inválido no CSV de rotulagem: id='{caso_id}', coluna='{coluna}', valor={valor!r}."
    )


def ler_rotulos(caminho: Path | str) -> dict[str, dict[str, bool]]:
    """Lê o CSV rotulado pelo humano e devolve ``{id: {criterio: bool}}``."""
    origem = Path(caminho)
    rotulos: dict[str, dict[str, bool]] = {}

    with origem.open("r", encoding="utf-8-sig", newline="") as arq:
        reader = csv.DictReader(arq, delimiter=";")
        cabecalho = set(reader.fieldnames or [])
        obrigatorias = {"id", *(col for col, _ in _COLUNAS_ROTULO)}
        faltantes = sorted(obrigatorias - cabecalho)
        if faltantes:
            raise ValueError(f"Colunas obrigatórias ausentes no CSV: {', '.join(faltantes)}.")

        for indice, linha in enumerate(reader, start=2):
            caso_id = (linha.get("id") or "").strip()
            if not caso_id:
                raise ValueError(f"Linha {indice} sem valor na coluna 'id'.")
            if caso_id in rotulos:
                raise ValueError(f"ID duplicado no CSV de rotulagem: '{caso_id}'.")

            rotulos[caso_id] = {
                criterio: _interpretar_bool_rotulo(linha.get(coluna), caso_id, coluna)
                for coluna, criterio in _COLUNAS_ROTULO
            }

    return rotulos


def kappa_cohen(a: list[bool], b: list[bool]) -> float | None:
    """Calcula o kappa de Cohen para duas listas binárias de mesmo tamanho.

    Devolve ``None`` quando a lista é vazia ou quando a concordância esperada por
    acaso é 1 (caso degenerado, sem variação para ambos os avaliadores).
    """
    if len(a) != len(b):
        raise ValueError(f"Listas de tamanhos diferentes: {len(a)} e {len(b)}.")
    if not all(isinstance(x, bool) for x in a) or not all(isinstance(x, bool) for x in b):
        raise TypeError("kappa_cohen aceita apenas listas de booleanos.")

    n = len(a)
    if n == 0:
        return None

    tp = sum(1 for x, y in zip(a, b) if x and y)
    fp = sum(1 for x, y in zip(a, b) if x and not y)
    fn = sum(1 for x, y in zip(a, b) if not x and y)
    tn = sum(1 for x, y in zip(a, b) if not x and not y)

    po = (tp + tn) / n
    pa_true = (tp + fp) / n
    pa_false = (fn + tn) / n
    pb_true = (tp + fn) / n
    pb_false = (fp + tn) / n
    pe = pa_true * pb_true + pa_false * pb_false

    if abs(1.0 - pe) < 1e-12:
        return None

    return (po - pe) / (1.0 - pe)


def _tem_veredito_valido(caso: dict) -> bool:
    veredito = caso.get("veredito")
    return isinstance(veredito, dict) and all(c in veredito for c in CRITERIOS)


def concordancia(resultado_json: dict, rotulos: dict[str, dict[str, bool]]) -> dict:
    """Calcula concordância juiz × humano por critério (n, % de acordo, kappa e discordâncias)."""
    pares: list[dict] = []
    casos_sem_veredito = 0
    casos_sem_rotulo = 0

    for caso in resultado_json.get("casos", []):
        if not _tem_veredito_valido(caso):
            casos_sem_veredito += 1
            continue
        if caso["id"] not in rotulos:
            casos_sem_rotulo += 1
            continue
        pares.append(caso)

    por_criterio: dict[str, dict] = {}
    for criterio in CRITERIOS:
        valores_juiz = [bool(c["veredito"][criterio]) for c in pares]
        valores_humano = [bool(rotulos[c["id"]][criterio]) for c in pares]
        n = len(pares)
        acordos = sum(1 for j, h in zip(valores_juiz, valores_humano) if j == h)
        acordo_pct = round(100.0 * acordos / n, 1) if n else None
        kappa = kappa_cohen(valores_juiz, valores_humano)
        discordancias = [
            {"id": c["id"], "juiz": j, "humano": h}
            for c, j, h in zip(pares, valores_juiz, valores_humano)
            if j != h
        ]
        por_criterio[criterio] = {
            "n": n,
            "acordo_pct": acordo_pct,
            "kappa": round(kappa, 4) if kappa is not None else None,
            "discordancias": discordancias,
        }

    return {
        "casos_avaliados": len(pares),
        "casos_sem_veredito": casos_sem_veredito,
        "casos_sem_rotulo": casos_sem_rotulo,
        "criterios": por_criterio,
    }


def _formatar_tabela(relatorio: dict) -> str:
    linhas = [
        f"Casos avaliados: {relatorio['casos_avaliados']} "
        f"| sem veredito do juiz: {relatorio['casos_sem_veredito']} "
        f"| sem rótulo humano: {relatorio['casos_sem_rotulo']}",
        "",
        f"{'Critério':10} {'n':>4} {'Acordo':>9} {'Kappa':>9} {'Discordâncias':>14}",
        "-" * 50,
    ]
    for criterio in CRITERIOS:
        dados = relatorio["criterios"][criterio]
        acordo = f"{dados['acordo_pct']:.1f}%" if dados["acordo_pct"] is not None else "-"
        kappa = f"{dados['kappa']:.4f}" if dados["kappa"] is not None else "indefinido"
        linhas.append(
            f"{criterio:10} {dados['n']:>4} {acordo:>9} {kappa:>9} {len(dados['discordancias']):>14}"
        )

    for criterio in CRITERIOS:
        discordancias = relatorio["criterios"][criterio]["discordancias"]
        if discordancias:
            linhas.append(f"\nDiscordâncias em '{criterio}':")
            for d in discordancias:
                linhas.append(f"  - {d['id']}: juiz={d['juiz']}, humano={d['humano']}")

    return "\n".join(linhas)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m orcamento.calibracao",
        description="Gera CSV cego para rotulagem humana e mede concordância juiz × humano.",
    )
    sub = ap.add_subparsers(dest="comando", required=True)

    p_csv = sub.add_parser("csv", help="Gera CSV de rotulagem a partir do JSON do juiz")
    p_csv.add_argument("resultado", type=Path, help="Caminho para o JSON gerado por rodar_juiz.py")
    p_csv.add_argument("saida", type=Path, help="Caminho do CSV de saída")

    p_medir = sub.add_parser("medir", help="Calcula concordância juiz × humano e salva JSON")
    p_medir.add_argument("resultado", type=Path, help="Caminho para o JSON gerado por rodar_juiz.py")
    p_medir.add_argument("rotulado", type=Path, help="Caminho para o CSV preenchido pelo humano")

    args = ap.parse_args(argv)
    resultado_json = json.loads(args.resultado.read_text(encoding="utf-8"))

    if args.comando == "csv":
        info = gerar_csv_rotulagem(resultado_json, args.saida)
        print(
            f"CSV gerado em {args.saida} ({info['escritos']} caso(s); "
            f"{info['ignorados_erro_agente']} ignorado(s) por erro do agente)."
        )
        return 0

    rotulos = ler_rotulos(args.rotulado)
    relatorio = concordancia(resultado_json, rotulos)
    print(_formatar_tabela(relatorio))

    destino = args.resultado.with_name(f"{args.resultado.stem}_calibracao.json")
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\ncalibração salva em {destino}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
