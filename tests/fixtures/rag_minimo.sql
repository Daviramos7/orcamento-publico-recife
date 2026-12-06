-- Tabela rag.data_chunks mínima (sem coluna vetor) para testar FTS SQL e GET /documentos/busca.
drop schema if exists rag cascade;
create schema rag;

create table rag.data_chunks (
    id bigserial primary key,
    node_id text,
    text text not null,
    metadata_ jsonb not null,
    text_search_tsv tsvector generated always as (to_tsvector('portuguese', text)) stored
);

create index data_chunks_tsv_idx on rag.data_chunks using gin (text_search_tsv);

insert into rag.data_chunks (node_id, text, metadata_) values
(
    'chunk-art6',
    E'Art. 6º Fica o Poder Executivo autorizado a abrir créditos suplementares\n'
    'até o limite correspondente a 15% do total da despesa fixada nesta lei\n'
    'e em seus créditos adicionais.',
    jsonb_build_object(
        'documento', 'loa-2023',
        'titulo', 'Lei Orçamentária Anual 2023 (Lei 19.006/2022)',
        'pagina', 20,
        'url', 'https://transparencia.recife.pe.gov.br/loa-2023.pdf'
    )
),
(
    'chunk-art2',
    'Art. 2º O Orçamento Fiscal e o da Seguridade Social estimam, para o exercício financeiro de 2023, a receita total de R$ 7.259.000.000 e fixam a despesa em igual importância.',
    jsonb_build_object(
        'documento', 'loa-2023',
        'titulo', 'Lei Orçamentária Anual 2023 (Lei 19.006/2022)',
        'pagina', 13,
        'url', 'https://transparencia.recife.pe.gov.br/loa-2023.pdf'
    )
),
(
    'chunk-saude-longo',
    'CONSOLIDAÇÃO DA DESPESA   18 - SECRETARIA DE SAÚDE   ' || repeat('Dotação de atenção básica e vigilância sanitária R$ 1,00. ', 25),
    jsonb_build_object(
        'documento', 'loa-2023',
        'titulo', 'Lei Orçamentária Anual 2023 (Lei 19.006/2022)',
        'pagina', 205,
        'url', 'https://transparencia.recife.pe.gov.br/loa-2023.pdf'
    )
),
(
    'chunk-resumida',
    'Resumo executivo da LOA 2023 versão resumida com visão geral do orçamento municipal e reserva de contingência de R$ 25.000.000.',
    jsonb_build_object(
        'documento', 'loa-2023-resumida',
        'titulo', 'LOA 2023 versão resumida',
        'pagina', 3,
        'url', 'https://transparencia.recife.pe.gov.br/loa-2023-resumida.pdf'
    )
);
