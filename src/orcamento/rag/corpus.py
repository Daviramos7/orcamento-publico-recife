"""Leitura do catálogo docs/corpus.yaml e validação de integridade (SHA-256) dos PDFs."""
from dataclasses import dataclass
import hashlib
from pathlib import Path

import yaml

CORPUS_PADRAO = Path("docs/corpus.yaml")
PASTA_DOCS_PADRAO = Path("data/docs")


@dataclass(frozen=True)
class DocumentoCorpus:
    id: str
    titulo: str
    url: str
    sha256: str
    paginas: int
    caminho: Path


def sha256_arquivo(caminho: Path) -> str:
    """Calcula o SHA-256 em hexadecimal minúsculo lendo o arquivo em blocos."""
    digest = hashlib.sha256()
    with caminho.open("rb") as f:
        for bloco in iter(lambda: f.read(65536), b""):
            digest.update(bloco)
    return digest.hexdigest()


def carregar_corpus(
    caminho_yaml: Path = CORPUS_PADRAO,
    pasta_docs: Path = PASTA_DOCS_PADRAO,
    validar_hash: bool = True,
) -> list[DocumentoCorpus]:
    """Lê docs/corpus.yaml e valida o SHA-256 de cada PDF em data/docs/<id>.pdf."""
    dados = yaml.safe_load(Path(caminho_yaml).read_text(encoding="utf-8")) or {}
    itens = dados.get("documentos")
    if not isinstance(itens, list) or not itens:
        raise ValueError(f"Nenhum documento listado em {caminho_yaml}")

    documentos: list[DocumentoCorpus] = []
    for item in itens:
        doc_id = str(item["id"])
        sha_esperado = str(item["sha256"]).strip().lower()
        caminho = Path(pasta_docs) / f"{doc_id}.pdf"
        if validar_hash:
            if not caminho.is_file():
                raise FileNotFoundError(f"PDF do documento '{doc_id}' não encontrado em {caminho}")
            sha_atual = sha256_arquivo(caminho)
            if sha_atual != sha_esperado:
                raise ValueError(
                    f"SHA-256 inválido para '{doc_id}' ({caminho}): "
                    f"esperado {sha_esperado}, encontrado {sha_atual}"
                )
        documentos.append(
            DocumentoCorpus(
                id=doc_id,
                titulo=str(item["titulo"]),
                url=str(item["url"]),
                sha256=sha_esperado,
                paginas=int(item["paginas"]),
                caminho=caminho,
            )
        )
    return documentos
