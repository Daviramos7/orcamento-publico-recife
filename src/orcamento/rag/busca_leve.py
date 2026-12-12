"""Busca vetorial e híbrida em SQL puro (pgvector + FTS + RRF) sem LlamaIndex/torch."""
from collections.abc import Sequence
from dataclasses import replace
import math

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from orcamento.rag import CONFIG_FTS, SCHEMA, TABELA
from orcamento.rag.embedding_leve import EmbedderConsulta, obter_embedder_leve
from orcamento.rag.fusao import (
    MODOS_BUSCA,
    ModoBusca,
    RRF_K_PADRAO,
    limite_candidatos_hibrido,
    rrf,
)
from orcamento.rag.texto import buscar_texto_com_ids, nome_tabela_fisica
from orcamento.rag.tipos import ResultadoBusca


def formatar_vetor_pg(vetor: Sequence[float]) -> str:
    """Converte um vetor numérico no literal parametrizável aceito pelo pgvector."""
    if len(vetor) == 0:
        raise ValueError("Vetor de embedding não pode ser vazio.")
    valores = [float(x) for x in vetor]
    if not all(math.isfinite(x) for x in valores):
        raise ValueError("Vetor de embedding contém valores não finitos (NaN/Inf).")
    return "[" + ",".join(f"{x:.9g}" for x in valores) + "]"


def montar_consulta_vetor(schema: str = SCHEMA, tabela: str = TABELA) -> sql.Composed:
    """Monta query SQL parametrizada de similaridade cosseno via operador <=> do pgvector."""
    return sql.SQL(
        """
        SELECT
            coalesce(node_id, id::text) AS node_id,
            text,
            metadata_,
            1.0 - (embedding <=> %(vetor)s::vector) AS score
        FROM {schema}.{tabela}
        WHERE embedding IS NOT NULL
        ORDER BY embedding <=> %(vetor)s::vector ASC, id ASC
        LIMIT %(limite)s
        """
    ).format(
        schema=sql.Identifier(schema),
        tabela=sql.Identifier(nome_tabela_fisica(tabela)),
    )


def buscar_vetor_com_ids(
    conn: psycopg.Connection,
    vetor: Sequence[float],
    k: int = 5,
    *,
    schema: str = SCHEMA,
    tabela: str = TABELA,
) -> list[tuple[str, ResultadoBusca]]:
    """Executa busca vetorial em SQL puro com <=> parametrizado e retorna (node_id, ResultadoBusca)."""
    if k <= 0:
        return []

    consulta = montar_consulta_vetor(schema=schema, tabela=tabela)
    params = {"vetor": formatar_vetor_pg(vetor), "limite": k}
    with conn.cursor(row_factory=dict_row) as cur:
        linhas = cur.execute(consulta, params).fetchall()

    resultados: list[tuple[str, ResultadoBusca]] = []
    for linha in linhas:
        meta = linha["metadata_"] or {}
        resultados.append(
            (
                str(linha["node_id"]),
                ResultadoBusca(
                    score=float(linha["score"] or 0.0),
                    documento=str(meta.get("documento", "")),
                    titulo=str(meta.get("titulo", "")),
                    pagina=int(meta.get("pagina", 0)),
                    url=str(meta.get("url", "")),
                    trecho=str(linha["text"] or ""),
                ),
            )
        )
    return resultados


def buscar_leve(
    conn: psycopg.Connection,
    pergunta: str,
    k: int = 5,
    *,
    modo: ModoBusca = "hibrido",
    embedder: EmbedderConsulta | None = None,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    config_fts: str = CONFIG_FTS,
) -> list[ResultadoBusca]:
    """Executa busca híbrida (RRF), vetorial ou textual usando apenas ONNX + SQL puro."""
    if modo not in MODOS_BUSCA:
        raise ValueError(
            f"Modo de busca inválido: {modo!r}. Use um de: {', '.join(MODOS_BUSCA)}"
        )
    if k <= 0 or not pergunta or not pergunta.strip():
        return []

    if modo == "texto":
        return [
            res
            for _, res in buscar_texto_com_ids(
                conn,
                pergunta,
                k,
                schema=schema,
                tabela=tabela,
                config=config_fts,
            )
        ]

    embedder_ativo = embedder or obter_embedder_leve()
    vetor = embedder_ativo.gerar_embedding_consulta(pergunta)

    if modo == "vetor":
        return [
            res
            for _, res in buscar_vetor_com_ids(
                conn,
                vetor,
                k,
                schema=schema,
                tabela=tabela,
            )
        ]

    limite_candidatos = limite_candidatos_hibrido(k)
    res_vetor = buscar_vetor_com_ids(
        conn,
        vetor,
        limite_candidatos,
        schema=schema,
        tabela=tabela,
    )
    res_texto = buscar_texto_com_ids(
        conn,
        pergunta,
        limite_candidatos,
        schema=schema,
        tabela=tabela,
        config=config_fts,
    )

    por_id: dict[str, ResultadoBusca] = {nid: res for nid, res in res_texto}
    por_id.update({nid: res for nid, res in res_vetor})

    fundidos = rrf(
        [[nid for nid, _ in res_vetor], [nid for nid, _ in res_texto]],
        k=RRF_K_PADRAO,
    )
    return [replace(por_id[nid], score=score) for nid, score in fundidos[:k]]
