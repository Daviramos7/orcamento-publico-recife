"""Roda agente + LLM-as-a-Judge nos casos de evals/rag_juiz.yaml.

    python evals/rodar_juiz.py                        # todos os casos
    python evals/rodar_juiz.py --so juiz_objeto_lei   # casos específicos
    python evals/rodar_juiz.py --pausa 5              # pausa entre casos (segundos)
    python evals/rodar_juiz.py --sem-juiz             # só roda o agente e salva
"""
import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

import yaml

from orcamento import juiz
from orcamento.agente.agente import criar_agente_padrao
from orcamento.calibracao import CRITERIOS, extrair_trechos

AQUI = Path(__file__).parent


def carregar_casos(caminho: Path = AQUI / "rag_juiz.yaml") -> list[dict]:
    dados = yaml.safe_load(caminho.read_text(encoding="utf-8"))
    return list(dados["casos"])


def resumir_resultados(
    casos: list[dict],
    *,
    com_juiz: bool = True,
    duracao_s: float | None = None,
) -> dict:
    """Resume nº de casos, erros e % de true por critério (erro nunca conta como acerto)."""
    n = len(casos)
    erros_agente = sum(1 for c in casos if c["erro_agente"] is not None)
    erros_juiz = sum(1 for c in casos if c["erro_juiz"] is not None)
    julgados = sum(1 for c in casos if c["veredito"] is not None)

    resumo: dict[str, object] = {
        "casos": n,
        "julgados": julgados,
        "erros_agente": erros_agente,
        "erros_juiz": erros_juiz,
    }
    for criterio in CRITERIOS:
        if com_juiz:
            positivos = sum(
                1 for c in casos
                if c["veredito"] is not None and c["veredito"][criterio] is True
            )
            resumo[f"{criterio}_pct"] = round(100.0 * positivos / n, 1) if n else 0.0
        else:
            resumo[f"{criterio}_pct"] = None

    if duracao_s is not None:
        resumo["duracao_s"] = round(duracao_s, 1)
    return resumo


def _sanitizar_nome(valor: str) -> str:
    return valor.replace(":", "-").replace("/", "-")


def executar_rodada(
    casos: list[dict],
    agente,
    *,
    sem_juiz: bool = False,
    modelo_juiz: str | None = None,
    pausa: float = 0.0,
    julgar_fn: Callable[..., juiz.Veredito] = juiz.julgar,
    saida_dir: Path = AQUI / "resultados",
    agora: datetime | None = None,
) -> tuple[dict, Path]:
    """Executa agente + juiz nos casos e grava o resultado em JSON."""
    modelo_juiz_efetivo = (
        None if sem_juiz else (modelo_juiz or os.getenv("JUIZ_MODEL") or juiz.MODELO_PADRAO)
    )
    print(
        f"\n=== juiz · casos={len(casos)} · agente={agente.modelo} ({agente.prompt_versao}) "
        f"· juiz={modelo_juiz_efetivo or 'desativado'} ({juiz.VERSAO_PROMPT})",
        flush=True,
    )

    resultados: list[dict] = []
    inicio = time.time()

    for idx, caso in enumerate(casos):
        resposta_txt = ""
        trechos: list[str] = []
        ferramentas_chamadas: list[str] = []
        veredito_dict: dict | None = None
        erro_agente: str | None = None
        erro_juiz: str | None = None

        try:
            resp = agente.perguntar(caso["pergunta"])
            resposta_txt = resp.texto
            trechos = extrair_trechos(resp.chamadas)
            ferramentas_chamadas = [c.ferramenta for c in resp.chamadas]
        except Exception as exc:  # noqa: BLE001 - erro de execução é registrado e a rodada segue
            erro_agente = f"{type(exc).__name__}: {exc}"

        if not sem_juiz and erro_agente is None:
            try:
                veredito = julgar_fn(
                    pergunta=caso["pergunta"],
                    trechos=trechos,
                    resposta=resposta_txt,
                    referencia=caso["referencia"],
                    pontos_obrigatorios=caso.get("pontos_obrigatorios", []),
                    modelo=modelo_juiz_efetivo,
                )
                veredito_dict = {
                    "fiel": veredito.fiel,
                    "fiel_problema": veredito.fiel_problema,
                    "correta": veredito.correta,
                    "completa": veredito.completa,
                    "faltou": list(veredito.faltou),
                }
            except Exception as exc:  # noqa: BLE001 - JuizErro ou erro de rede/API não derruba rodada
                erro_juiz = f"{type(exc).__name__}: {exc}"

        registro = {
            "id": caso["id"],
            "pegadinha": bool(caso.get("pegadinha", False)),
            "pergunta": caso["pergunta"],
            "referencia": caso.get("referencia", ""),
            "pontos_obrigatorios": list(caso.get("pontos_obrigatorios", [])),
            "resposta": resposta_txt,
            "trechos": trechos,
            "ferramentas_chamadas": ferramentas_chamadas,
            "veredito": veredito_dict,
            "erro_agente": erro_agente,
            "erro_juiz": erro_juiz,
        }
        resultados.append(registro)

        if erro_agente:
            print(f"❌ {caso['id']:32} erro_agente={erro_agente}", flush=True)
        elif erro_juiz:
            print(f"⚠️ {caso['id']:32} erro_juiz={erro_juiz}", flush=True)
        elif veredito_dict is not None:
            f_m = "✓" if veredito_dict["fiel"] else "✗"
            c_m = "✓" if veredito_dict["correta"] else "✗"
            k_m = "✓" if veredito_dict["completa"] else "✗"
            print(
                f"• {caso['id']:32} fiel={f_m} correta={c_m} completa={k_m} "
                f"trechos={len(trechos)} tools={ferramentas_chamadas}",
                flush=True,
            )
        else:
            print(
                f"• {caso['id']:32} sem-juiz trechos={len(trechos)} tools={ferramentas_chamadas}",
                flush=True,
            )

        if pausa and idx < len(casos) - 1:
            time.sleep(pausa)

    duracao_s = time.time() - inicio
    instante = agora or datetime.now(timezone.utc)
    resumo = resumir_resultados(resultados, com_juiz=not sem_juiz, duracao_s=duracao_s)

    meta = {
        "modelo_agente": agente.modelo,
        "prompt_agente": agente.prompt_versao,
        "llm_base_url": os.getenv("LLM_BASE_URL", "http://localhost:11434/v1"),
        "modelo_juiz": modelo_juiz_efetivo,
        "juiz_versao_prompt": juiz.VERSAO_PROMPT,
        "juiz_base_url": os.getenv("JUIZ_BASE_URL") or juiz.BASE_URL_PADRAO,
        "sem_juiz": sem_juiz,
        "pausa_s": pausa,
        "data_utc": instante.isoformat(timespec="seconds"),
        "casos": len(resultados),
    }

    payload = {"meta": meta, "resumo": resumo, "casos": resultados}

    saida_dir.mkdir(parents=True, exist_ok=True)
    slug_agente = _sanitizar_nome(agente.modelo)
    slug_juiz = _sanitizar_nome(modelo_juiz_efetivo) if modelo_juiz_efetivo else "sem-juiz"
    nome = f"{instante:%Y%m%d-%H%M}_juiz_{slug_agente}_{slug_juiz}.json"
    caminho = saida_dir / nome
    caminho.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    print("\n" + json.dumps(resumo, ensure_ascii=False, indent=2), flush=True)
    print(f"\nresultado salvo em {caminho}", flush=True)
    return payload, caminho


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Roda agente + LLM-as-a-Judge nos casos de evals/rag_juiz.yaml."
    )
    ap.add_argument("--so", nargs="*", help="ids de casos a rodar")
    ap.add_argument(
        "--pausa",
        type=float,
        default=0.0,
        help="segundos de pausa entre casos (útil em planos com limite por minuto)",
    )
    ap.add_argument(
        "--sem-juiz",
        action="store_true",
        help="roda apenas o agente e salva respostas/trechos sem chamar o juiz",
    )
    args = ap.parse_args(argv)

    casos = [c for c in carregar_casos() if not args.so or c["id"] in args.so]
    agente = criar_agente_padrao()
    executar_rodada(casos, agente, sem_juiz=args.sem_juiz, pausa=args.pausa)
    return 0


if __name__ == "__main__":
    sys.exit(main())
