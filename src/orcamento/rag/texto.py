"""Busca full-text em português (SQL puro via psycopg) sobre rag.data_chunks.

Fonte única para o modo textual (tanto na API leve quanto na camada RAG completa),
com a mesma semântica OR + ts_rank em text_search_tsv usada na busca híbrida.
"""
import logging
from typing import Any, Literal

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from orcamento.rag import CONFIG_FTS, DIMENSAO_EMBEDDING, SCHEMA, TABELA
from orcamento.rag.tipos import ResultadoBusca

ModoEfetivo = Literal["hibrido", "texto"]

logger = logging.getLogger(__name__)


def nome_tabela_fisica(tabela: str = TABELA) -> str:
    """Devolve o nome físico usado pelo PGVectorStore (prefixo 'data_')."""
    return f"data_{tabela.lower()}"


def montar_consulta_texto(schema: str = SCHEMA, tabela: str = TABELA) -> sql.Composed:
    """Monta a query parametrizada de FTS (OR sobre lexemas de plainto_tsquery, rank por ts_rank).

    O texto do usuário entra apenas como parâmetro %(pergunta)s em plainto_tsquery,
    sem concatenação de SQL e sem risco de erro de sintaxe de tsquery.
    """
    return sql.SQL(
        """
        WITH q AS (
            SELECT replace(
                plainto_tsquery(%(config)s::regconfig, %(pergunta)s)::text,
                ' & ',
                ' | '
            )::tsquery AS tsq
        )
        SELECT
            coalesce(node_id, id::text) AS node_id,
            text,
            metadata_,
            ts_rank(text_search_tsv, q.tsq) AS score
        FROM {schema}.{tabela}
        CROSS JOIN q
        WHERE q.tsq != ''::tsquery
          AND text_search_tsv @@ q.tsq
        ORDER BY score DESC, id ASC
        LIMIT %(limite)s
        """
    ).format(
        schema=sql.Identifier(schema),
        tabela=sql.Identifier(nome_tabela_fisica(tabela)),
    )


def tabela_existe(
    conn: psycopg.Connection,
    schema: str = SCHEMA,
    tabela: str = TABELA,
) -> bool:
    """Retorna True se a tabela física de chunks existir no Postgres."""
    alvo = f"{schema}.{nome_tabela_fisica(tabela)}"
    with conn.cursor() as cur:
        linha = cur.execute("select to_regclass(%s) is not null", (alvo,)).fetchone()
    if linha is None:
        return False
    return bool(linha[0] if not isinstance(linha, dict) else next(iter(linha.values())))


def coluna_embedding_existe(
    conn: psycopg.Connection,
    schema: str = SCHEMA,
    tabela: str = TABELA,
) -> bool:
    """Retorna True se a tabela física possuir a coluna 'embedding'."""
    alvo = f"{schema}.{nome_tabela_fisica(tabela)}"
    with conn.cursor() as cur:
        linha = cur.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_attribute
                WHERE attrelid = to_regclass(%s)
                  AND attname = 'embedding'
                  AND NOT attisdropped
            )
            """,
            (alvo,),
        ).fetchone()
    if linha is None:
        return False
    return bool(linha[0] if not isinstance(linha, dict) else next(iter(linha.values())))


def buscar_texto_com_ids(
    conn: psycopg.Connection,
    pergunta: str,
    k: int = 5,
    *,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    config: str = CONFIG_FTS,
) -> list[tuple[str, ResultadoBusca]]:
    """Executa FTS em português (OR + ts_rank) e retorna pares (node_id, ResultadoBusca)."""
    if k <= 0 or not pergunta or not pergunta.strip():
        return []

    consulta = montar_consulta_texto(schema=schema, tabela=tabela)
    params = {"config": config, "pergunta": pergunta, "limite": k}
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


def buscar_texto(
    conn: psycopg.Connection,
    pergunta: str,
    k: int = 5,
    *,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    config: str = CONFIG_FTS,
) -> list[ResultadoBusca]:
    """Busca os k chunks mais relevantes usando apenas FTS SQL em português."""
    return [
        res
        for _, res in buscar_texto_com_ids(
            conn,
            pergunta,
            k,
            schema=schema,
            tabela=tabela,
            config=config,
        )
    ]


def buscar_com_fallback(
    conn: psycopg.Connection,
    pergunta: str,
    k: int = 5,
    *,
    schema: str = SCHEMA,
    tabela: str = TABELA,
    embed_model: Any = None,
    embed_dim: int = DIMENSAO_EMBEDDING,
) -> tuple[ModoEfetivo, list[ResultadoBusca]]:
    """Ordem de fallback: híbrida LlamaIndex -> híbrida leve pronta (ONNX + SQL) -> texto (FTS SQL).

    Nunca bloqueia aguardando download/carga do modelo leve: enquanto o pré-carregamento
    não terminar (ou se tiver falhado), responde imediatamente em modo 'texto'.
    """
    try:
        from orcamento.rag.buscar import buscar as buscar_hibrida
    except ImportError:
        buscar_hibrida = None

    if buscar_hibrida is not None:
        resultados = buscar_hibrida(
            pergunta,
            k=k,
            embed_model=embed_model,
            schema=schema,
            tabela=tabela,
            embed_dim=embed_dim,
            modo="hibrido",
        )
        return "hibrido", resultados

    if coluna_embedding_existe(conn, schema=schema, tabela=tabela):
        try:
            from orcamento.rag.busca_leve import buscar_leve
            from orcamento.rag.embedding_leve import (
                iniciar_precarregamento_embedder,
                obter_embedder_leve_se_pronto,
            )

            embedder_ativo = embed_model
            if embedder_ativo is None:
                embedder_ativo = obter_embedder_leve_se_pronto()
                if embedder_ativo is None:
                    # Garante o pré-carregamento em segundo plano (idempotente) sem travar.
                    iniciar_precarregamento_embedder()

            if embedder_ativo is not None:
                resultados = buscar_leve(
                    conn,
                    pergunta,
                    k=k,
                    modo="hibrido",
                    embedder=embedder_ativo,
                    schema=schema,
                    tabela=tabela,
                )
                return "hibrido", resultados
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Busca híbrida leve indisponível; degradando para modo texto: %s",
                exc,
            )
            if not getattr(conn, "autocommit", True):
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass

    return "texto", buscar_texto(conn, pergunta, k, schema=schema, tabela=tabela)
