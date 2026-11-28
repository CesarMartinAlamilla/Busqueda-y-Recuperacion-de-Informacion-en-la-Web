"""Pruebas unitarias para crawler/importers.py y la integración de POST /api/crawl."""

import base64
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from docx import Document as DocxDocument
from fastapi import HTTPException
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest
import requests

import api.main as api_main
from api.schemas import CorpusStatusResponse, CrawlRequest, CrawlResponse, ImportDocumentRequest, ImportDocumentResponse
import crawler
from crawler.importers import (
    DocumentImportError,
    import_bytes,
    import_directory,
    import_document,
    import_docx,
    import_pdf,
)
from crawler.indexer import CONTRACT_FIELDS, SolrIndexer, compute_doc_id
from crawler.pipeline import PipelineResult


def _pdf_escape_latin1(text: str) -> bytes:
    """Escapa texto para una cadena literal PDF usando WinAnsi/Latin-1."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return escaped.encode("latin-1", errors="replace")


def _create_sample_pdf(
    path: Path,
    lines: list[str],
    *,
    title: str | None = None,
    creation_date: str | None = None,
) -> Path:
    """Genera un PDF válido con texto extraíble usando pypdf (sin dependencias externas)."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    font_ref = writer._add_object(font_dict)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )

    stream_parts = [b"BT /F1 12 Tf 50 740 Td 16 TL "]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_parts.append(b"T* ")
        stream_parts.append(b"(" + _pdf_escape_latin1(line) + b") Tj ")
    stream_parts.append(b"ET")

    content_stream = DecodedStreamObject()
    content_stream.set_data(b"".join(stream_parts))
    page[NameObject("/Contents")] = writer._add_object(content_stream)

    metadata: dict[str, str] = {}
    if title is not None:
        metadata["/Title"] = title
    if creation_date is not None:
        metadata["/CreationDate"] = creation_date
    if metadata:
        writer.add_metadata(metadata)

    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _create_sample_docx(
    path: Path,
    paragraphs: list[str],
    *,
    heading: str | None = None,
    table_rows: list[list[str]] | None = None,
    core_title: str | None = None,
    modified: datetime | None = None,
) -> Path:
    """Genera un archivo DOCX válido para pruebas unitarias."""
    doc = DocxDocument()
    if heading:
        doc.add_heading(heading, level=1)
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)

    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, cell_text in enumerate(row):
                table.cell(r_idx, c_idx).text = cell_text
        if len(table_rows[0]) >= 2:
            # Fusiona las dos primeras celdas de la primera fila para validar deduplicación
            table.cell(0, 0).merge(table.cell(0, 1))

    if core_title is not None:
        doc.core_properties.title = core_title
    if modified is not None:
        doc.core_properties.modified = modified

    doc.save(str(path))
    return path


def _mock_response(status_code: int = 200, payload: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    if payload is not None:
        resp.json.return_value = payload
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def test_crawler_package_exports_importer_symbols():
    for symbol in (
        "DocumentImportError",
        "ImportResult",
        "import_directory",
        "import_document",
        "import_docx",
        "import_files",
        "import_pdf",
    ):
        assert hasattr(crawler, symbol)


def test_import_pdf_extracts_title_clean_spanish_text_and_metadata(tmp_path: Path):
    pdf_path = _create_sample_pdf(
        tmp_path / "manual_recuperacion.pdf",
        lines=[
            "La recuperación de informa-",
            "ción en español utiliza análisis morfológico, eliminación de",
            "palabras vacías y expansión semántica con sinónimos en Apache Solr.",
        ],
        title="Manual de Recuperación en Español",
        creation_date="D:20261120143000Z",
    )

    doc = import_pdf(pdf_path, category="Tecnología")

    assert set(doc.keys()) == set(CONTRACT_FIELDS)
    assert doc["id"] == compute_doc_id(doc["url"])
    assert doc["url"] == pdf_path.resolve().as_uri()
    assert doc["title"] == "Manual de Recuperación en Español"
    assert "información en español" in doc["content"]
    assert "informa- ción" not in doc["content"]
    assert doc["domain_s"] == "local"
    assert doc["category_s"] == "Tecnología"
    assert doc["doc_type_s"] == "pdf"
    assert doc["published_at_dt"] == "2026-11-20T14:30:00Z"


def test_import_docx_extracts_paragraphs_tables_heading_and_source_url(tmp_path: Path):
    docx_path = _create_sample_docx(
        tmp_path / "guia_buscador.docx",
        heading="Arquitectura de Búsqueda Facetada",
        paragraphs=[
            "El sistema organiza los documentos en español por dominio, categoría y tipo de archivo.",
            "Además incorpora sugerencias ortográficas y resaltado contextual en cada resultado.",
        ],
        table_rows=[
            ["Módulo de consulta", "Módulo de consulta"],
            ["Buscador", "Apache Solr 10"],
        ],
        modified=datetime(2026, 11, 25, 9, 15, 0, tzinfo=timezone.utc),
    )

    doc = import_docx(
        docx_path,
        category="Ingeniería",
        source_url="https://repositorio.unam.mx/docs/guia-buscador.docx#intro",
    )

    assert set(doc.keys()) == set(CONTRACT_FIELDS)
    assert doc["url"] == "https://repositorio.unam.mx/docs/guia-buscador.docx"
    assert doc["id"] == compute_doc_id("https://repositorio.unam.mx/docs/guia-buscador.docx")
    assert doc["title"] == "Arquitectura de Búsqueda Facetada"
    assert doc["domain_s"] == "repositorio.unam.mx"
    assert doc["category_s"] == "Ingeniería"
    assert doc["doc_type_s"] == "docx"
    assert doc["published_at_dt"] == "2026-11-25T09:15:00Z"
    assert "Apache Solr 10" in doc["content"]


def test_import_document_rejects_missing_unsupported_corrupt_and_non_spanish_files(tmp_path: Path):
    with pytest.raises(DocumentImportError):
        import_document(tmp_path / "no_existe.pdf")

    txt_file = tmp_path / "notas.txt"
    txt_file.write_text("Este es un archivo de texto plano en español.", encoding="utf-8")
    with pytest.raises(DocumentImportError):
        import_document(txt_file)

    corrupt_pdf = tmp_path / "corrupto.pdf"
    corrupt_pdf.write_bytes(b"esto no es un pdf valido")
    with pytest.raises(DocumentImportError):
        import_pdf(corrupt_pdf)

    corrupt_docx = tmp_path / "corrupto.docx"
    corrupt_docx.write_bytes(b"esto no es un docx valido")
    with pytest.raises(DocumentImportError):
        import_docx(corrupt_docx)

    english_docx = _create_sample_docx(
        tmp_path / "english_report.docx",
        paragraphs=[
            "Information retrieval systems evaluate relevance using probabilistic ranking models "
            "and inverted indexes across large collections of documents."
        ],
        core_title="English Report",
    )
    with pytest.raises(DocumentImportError, match="español"):
        import_docx(english_docx)


def test_import_directory_processes_files_and_indexes_via_solr_indexer(tmp_path: Path):
    _create_sample_pdf(
        tmp_path / "articulo_solar.pdf",
        lines=[
            "La energía solar fotovoltaica permite generar electricidad limpia para comunidades",
            "rurales y ciudades sostenibles mediante sistemas de almacenamiento modernos.",
        ],
        title="Energía Solar Fotovoltaica",
    )
    sub_dir = tmp_path / "subcarpeta"
    sub_dir.mkdir()
    _create_sample_docx(
        sub_dir / "manual_nlp.docx",
        paragraphs=[
            "El procesamiento de lenguaje natural en español aplica tokenización, lematización",
            "y expansión de sinónimos para mejorar la recuperación de información académica.",
        ],
        core_title="Manual de NLP en Español",
    )
    # Archivos que deben descartarse limpiamente sin detener el lote
    (tmp_path / "danado.pdf").write_bytes(b"not-a-pdf")
    _create_sample_docx(
        tmp_path / "english_only.docx",
        paragraphs=["This document is written strictly in English for filtering verification."],
    )
    (tmp_path / "ignorado.txt").write_text("No debe escanearse", encoding="utf-8")

    session = MagicMock(spec=requests.Session)
    session.post.return_value = _mock_response(200, {"responseHeader": {"status": 0}})
    session.get.side_effect = [
        _mock_response(200, {"responseHeader": {"status": 0}}),  # /suggest rebuild
        _mock_response(200, {"response": {"numFound": 66}}),  # /select count
    ]
    indexer = SolrIndexer(
        solr_url="http://solr:8983/solr/buscador_es",
        batch_size=25,
        session=session,
    )

    result = import_directory(
        tmp_path,
        category="Académico",
        indexer=indexer,
        verify_count=True,
    )

    assert result.files_scanned == 4
    assert result.documents_extracted == 2
    assert result.documents_indexed == 2
    assert result.documents_discarded == 2
    assert result.batches_sent == 1
    assert result.batches_failed == 0
    assert result.suggest_rebuilt is True
    assert result.solr_total_count == 66
    assert result.errors == []
    assert len(result.discarded_reasons) == 2

    sent_docs = session.post.call_args.kwargs["json"]
    assert {doc["doc_type_s"] for doc in sent_docs} == {"pdf", "docx"}
    assert all(doc["category_s"] == "Académico" for doc in sent_docs)


def test_api_crawl_connects_run_crawl_pipeline_and_validates_contract(monkeypatch: pytest.MonkeyPatch):
    captured_args: dict = {}

    def fake_run_crawl_pipeline(**kwargs):
        captured_args.update(kwargs)
        return PipelineResult(
            seed_urls=[kwargs["seed_urls"]],
            max_pages=kwargs["max_pages"],
            max_depth=kwargs["max_depth"],
            pages_crawled=4,
            documents_extracted=3,
            documents_indexed=3,
            documents_discarded=1,
            batches_sent=1,
            suggest_rebuilt=True,
        )

    monkeypatch.setattr(api_main, "run_crawl_pipeline", fake_run_crawl_pipeline)

    payload = CrawlRequest(seed_url="https://es.wikipedia.org/wiki/Python", max_pages=5, max_depth=1)
    response = api_main.crawl(payload)

    assert isinstance(response, CrawlResponse)
    assert response.status == "ok"
    assert response.seed_url == "https://es.wikipedia.org/wiki/Python"
    assert response.max_pages == 5
    assert response.max_depth == 1
    assert response.pages_crawled == 4
    assert response.documents_indexed == 3
    assert response.documents_discarded == 1
    assert captured_args["seed_urls"] == "https://es.wikipedia.org/wiki/Python"
    assert captured_args["solr_url"] == api_main.SOLR_URL

    def failing_pipeline(**_kwargs):
        raise ValueError("Semilla inválida")

    monkeypatch.setattr(api_main, "run_crawl_pipeline", failing_pipeline)
    with pytest.raises(HTTPException) as exc_info:
        api_main.crawl(payload)
    assert exc_info.value.status_code == 400


def test_import_bytes_and_api_import_and_corpus_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pdf_path = _create_sample_pdf(
        tmp_path / "subido_web.pdf",
        lines=[
            "Este documento PDF en español describe la indexación automática de archivos",
            "mediante Apache Solr y análisis morfológico para recuperación de información.",
        ],
        title="Documento Subido Vía Web",
    )
    pdf_bytes = pdf_path.read_bytes()

    parsed_doc = import_bytes(pdf_bytes, filename="subido_web.pdf", category="Académico")
    assert parsed_doc["doc_type_s"] == "pdf"
    assert parsed_doc["domain_s"] == "local"
    assert parsed_doc["url"] == "file:///uploads/subido_web.pdf"
    assert parsed_doc["id"] == compute_doc_id("file:///uploads/subido_web.pdf")

    fake_indexer = MagicMock()
    fake_indexer.index_documents.return_value = MagicMock(batches_failed=0, documents_indexed=1, errors=[], discarded_reasons=[])
    fake_indexer.count_documents.return_value = 77
    monkeypatch.setattr(api_main, "SolrIndexer", lambda solr_url=None: fake_indexer)

    req = ImportDocumentRequest(
        filename="subido_web.pdf",
        content_base64=base64.b64encode(pdf_bytes).decode("ascii"),
        category="Académico",
    )
    resp = api_main.import_uploaded_document(req)
    assert isinstance(resp, ImportDocumentResponse)
    assert resp.status == "ok"
    assert resp.doc_type_s == "pdf"
    assert resp.solr_total_count == 77
    assert resp.id == parsed_doc["id"]

    mock_get_resp = _mock_response(
        200,
        {
            "response": {
                "numFound": 77,
                "docs": [
                    {
                        "id": resp.id,
                        "title": resp.title,
                        "url": resp.url,
                        "domain_s": "local",
                        "category_s": "Académico",
                        "doc_type_s": "pdf",
                        "published_at_dt": resp.published_at_dt,
                        "content": "Contenido de prueba en español",
                    }
                ],
            },
            "facet_counts": {
                "facet_fields": {
                    "domain_s": ["local", 1],
                    "category_s": ["Académico", 1],
                    "doc_type_s": ["pdf", 1],
                }
            },
        },
    )
    monkeypatch.setattr(api_main.requests, "get", lambda *_args, **_kwargs: mock_get_resp)

    corpus = api_main.get_corpus_status(q="*:*", doc_type="pdf", category=None, rows=10)
    assert isinstance(corpus, CorpusStatusResponse)
    assert corpus.total == 77
    assert corpus.documents[0].doc_type_s == "pdf"
    assert corpus.facets.doc_type_s[0].value == "pdf"
