"""Avaliação determinística (sem LLM) da busca RAG usando evals/rag_busca.yaml."""
import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
import unicodedata

import psycopg
import yaml

from orcamento.config import dsn
from orcamento.rag import DIMENSAO_EMBEDDING, SCHEMA, TABELA
from orcamento.rag.fusao import MODOS_BUSCA, ModoBusca
from orcamento.rag.tipos import ResultadoBusca

ARQUIVO_EVAL_PADRAO = Path("evals/rag_busca.yaml")
MOTORES_BUSCA = ("auto", "leve", "llamaindex")
MotorBusca = Literal["auto", "leve", "llamaindex"]


@dataclass(frozen=True)
class CasoBusca:
    pergunta: str
    deve_conter: tuple[str, ...]


@dataclass(frozen=True)
class ResultadoCaso:
    caso: CasoBusca
    acertou: bool
    posicao_acerto: int | None
    top_resultado: ResultadoBusca | None


def normalizar_texto(texto: str) -> str:
    """Remove acentos (NFKD) e converte para minúsculas (casefold)."""
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto) if unicodedata.category(c) != "Mn"
    )
    return sem_acento.casefold()


def trecho_contem_termos(trecho: str, termos: tuple[str, ...] | list[str]) -> bool:
    """Retorna True se o trecho contém todos os termos, sem acento e sem caixa."""
    base = normalizar_texto(trecho)
    return all(normalizar_texto(termo) in base for termo in termos)


def carregar_casos(caminho: Path = ARQUIVO_EVAL_PADRAO) -> list[CasoBusca]:
    """Lê os casos de avaliação em YAML."""
    dados = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
    if isinstance(dados, dict) and "perguntas" in dados:
        dados = dados["perguntas"]
    if not isinstance(dados, list) or not dados:
        raise ValueError(f"Nenhum caso de busca encontrado em {caminho}")

    casos: list[CasoBusca] = []
    for item in dados:
        pergunta = str(item["pergunta"]).strip()
        termos = tuple(str(t) for t in item["deve_conter"])
        if not pergunta or not termos:
            raise ValueError(f"Caso inválido em {caminho}: {item}")
        casos.append(CasoBusca(pergunta=pergunta, deve_conter=termos))
    return casos


def _resolver_motor(motor: MotorBusca) -> Literal["leve", "llamaindex"]:
    if motor not in MOTORES_BUSCA:
        raise ValueError(
            f"Motor de busca inválido: {motor!r}. Use um de: {', '.join(MOTORES_BUSCA)}"
        )
    if motor != "auto":
        return motor
    try:
        import orcamento.rag.buscar  # noqa: F401
    except ImportError:
        return "leve"
    return "llamaindex"


def avaliar(
    casos: list[CasoBusca],
    *,
    modo: ModoBusca = "hibrido",
    k: int = 5,
    embed_model: Any = None,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_dim: int = DIMENSAO_EMBEDDING,
    motor: MotorBusca = "auto",
) -> list[ResultadoCaso]:
    """Executa a busca para cada caso e mede hit@k."""
    motor_efetivo = _resolver_motor(motor)
    resultados_eval: list[ResultadoCaso] = []

    if motor_efetivo == "llamaindex":
        from orcamento.rag.buscar import buscar
        from orcamento.rag.store import criar_embedder

        embedder = embed_model
        if embedder is None and modo != "texto":
            embedder = criar_embedder()

        for caso in casos:
            hits = buscar(
                caso.pergunta,
                k=k,
                embed_model=embedder,
                schema=schema,
                tabela=tabela,
                embed_dim=embed_dim,
                modo=modo,
            )
            resultados_eval.append(_avaliar_caso(caso, hits))
        return resultados_eval

    from orcamento.rag.busca_leve import buscar_leve
    from orcamento.rag.embedding_leve import obter_embedder_leve

    embedder = embed_model
    if embedder is None and modo != "texto":
        embedder = obter_embedder_leve()

    with psycopg.connect(dsn()) as conn:
        for caso in casos:
            hits = buscar_leve(
                conn,
                caso.pergunta,
                k=k,
                modo=modo,
                embedder=embedder,
                schema=schema,
                tabela=tabela,
            )
            resultados_eval.append(_avaliar_caso(caso, hits))
    return resultados_eval


def _avaliar_caso(caso: CasoBusca, hits: list[ResultadoBusca]) -> ResultadoCaso:
    posicao: int | None = None
    for idx, res in enumerate(hits, start=1):
        if trecho_contem_termos(res.trecho, caso.deve_conter):
            posicao = idx
            break
    return ResultadoCaso(
        caso=caso,
        acertou=posicao is not None,
        posicao_acerto=posicao,
        top_resultado=hits[0] if hits else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Avalia hit@k da busca RAG sem LLM.")
    parser.add_argument(
        "--modo",
        choices=MODOS_BUSCA,
        default="hibrido",
        help="Modo de busca: hibrido, vetor ou texto (padrão: hibrido)",
    )
    parser.add_argument(
        "--motor",
        choices=MOTORES_BUSCA,
        default="auto",
        help="Motor de busca: auto, leve (ONNX + SQL) ou llamaindex (padrão: auto)",
    )
    parser.add_argument(
        "-k",
        "--top-k",
        type=int,
        default=5,
        help="Quantidade de resultados avaliados por pergunta (padrão: 5)",
    )
    parser.add_argument(
        "--arquivo",
        type=Path,
        default=ARQUIVO_EVAL_PADRAO,
        help="Caminho do YAML com casos de avaliação (padrão: evals/rag_busca.yaml)",
    )
    args = parser.parse_args()

    casos = carregar_casos(args.arquivo)
    motor_efetivo = _resolver_motor(args.motor)
    resultados = avaliar(casos, modo=args.modo, k=args.top_k, motor=motor_efetivo)

    acertos = 0
    for idx, res in enumerate(resultados, start=1):
        status = f"OK (pos={res.posicao_acerto})" if res.acertou else "FALHA"
        if res.acertou:
            acertos += 1
        top = res.top_resultado
        top_info = f"top1={top.documento}:p{top.pagina}" if top else "top1=nenhum"
        print(f"{idx:2d}. [{status:10s}] {res.caso.pergunta} | {top_info}")

    total = len(resultados)
    taxa = (acertos / total) * 100.0 if total else 0.0
    print(f"hit@{args.top_k} ({args.modo}, motor={motor_efetivo}): {acertos}/{total} ({taxa:.1f}%)")


if __name__ == "__main__":
    main()
