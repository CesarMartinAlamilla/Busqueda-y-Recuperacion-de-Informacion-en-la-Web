"""Módulo de ingesta y rastreo web para el Sistema de Búsqueda en Español."""

from crawler.indexer import IndexResult, SolrIndexer, compute_doc_id, index_documents, prepare_solr_document
from crawler.parser import extract_links, is_spanish_content, parse_html
from crawler.spider import CrawlResult, WebSpider, crawl_site

__all__ = [
    "CrawlResult",
    "DEFAULT_SEED_CATALOG",
    "DocumentImportError",
    "ImportResult",
    "IndexResult",
    "PipelineResult",
    "SolrIndexer",
    "WebSpider",
    "compute_doc_id",
    "crawl_site",
    "extract_links",
    "import_bytes",
    "import_directory",
    "import_document",
    "import_docx",
    "import_files",
    "import_pdf",
    "index_documents",
    "is_spanish_content",
    "parse_html",
    "prepare_solr_document",
    "run_catalog_crawl",
    "run_crawl_pipeline",
]

_IMPORTER_EXPORTS = {
    "DocumentImportError",
    "ImportResult",
    "import_bytes",
    "import_directory",
    "import_document",
    "import_docx",
    "import_files",
    "import_pdf",
}


def __getattr__(name: str):
    """Carga diferida de pipeline e importers para evitar RuntimeWarning con `python -m`."""
    if name in {"DEFAULT_SEED_CATALOG", "PipelineResult", "run_catalog_crawl", "run_crawl_pipeline"}:
        from crawler import pipeline

        return getattr(pipeline, name)
    if name in _IMPORTER_EXPORTS:
        from crawler import importers

        return getattr(importers, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
