"""Importador de documentos PDF y DOCX normalizados al esquema de Apache Solr 10."""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import io
import logging
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Sequence
from urllib.parse import quote, urlparse

from docx import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from crawler.indexer import (
    DEFAULT_BATCH_SIZE,
    IndexResult,
    SolrIndexer,
    prepare_solr_document,
)
from crawler.parser import (
    _extract_domain,
    _normalize_url,
    _normalize_whitespace,
    _parse_iso_datetime,
    is_spanish_content,
)

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
DEFAULT_LOCAL_DOMAIN = "local"

_PDF_DATE_RE = re.compile(
    r"^(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(Z|[+-]\d{2}'?\d{2}'?)?$"
)


class DocumentImportError(ValueError):
    """Error controlado al leer, validar o normalizar un documento PDF/DOCX."""


@dataclass
class ImportResult:
    """Resumen estructurado de una importación e indexación de documentos PDF/DOCX."""

    files_scanned: int = 0
    documents_extracted: int = 0
    documents_indexed: int = 0
    documents_discarded: int = 0
    batches_sent: int = 0
    batches_failed: int = 0
    suggest_rebuilt: bool = False
    solr_total_count: int | None = None
    documents: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    discarded_reasons: list[str] = field(default_factory=list)


def _format_utc_datetime(dt: datetime) -> str:
    """Formatea un objeto datetime a ISO-8601 UTC compatible con Solr (pdate)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_pdf_datetime(raw_value: object, fallback_path: Path) -> str:
    """Convierte fechas de metadatos PDF (datetime o formato D:YYYYMMDD...) a UTC."""
    if isinstance(raw_value, datetime):
        return _format_utc_datetime(raw_value)

    if isinstance(raw_value, str) and raw_value.strip():
        candidate = raw_value.strip()
        iso_parsed = _parse_iso_datetime(candidate)
        if iso_parsed:
            return iso_parsed

        match = _PDF_DATE_RE.match(candidate)
        if match:
            year = int(match.group(1))
            month = int(match.group(2) or 1)
            day = int(match.group(3) or 1)
            hour = int(match.group(4) or 0)
            minute = int(match.group(5) or 0)
            second = int(match.group(6) or 0)
            tz_raw = match.group(7)

            tz: timezone = timezone.utc
            if tz_raw and tz_raw != "Z":
                digits = tz_raw.replace("'", "")
                sign = 1 if digits[0] == "+" else -1
                offset_h = int(digits[1:3])
                offset_m = int(digits[3:5]) if len(digits) >= 5 else 0
                tz = timezone(sign * timedelta(hours=offset_h, minutes=offset_m))

            try:
                parsed = datetime(year, month, day, hour, minute, second, tzinfo=tz)
                return _format_utc_datetime(parsed)
            except ValueError:
                pass

    return _fallback_file_datetime(fallback_path)


def _fallback_file_datetime(path: Path) -> str:
    """Obtiene la fecha de modificación del archivo en UTC o la hora actual."""
    try:
        mtime = path.stat().st_mtime
        return _format_utc_datetime(datetime.fromtimestamp(mtime, tz=timezone.utc))
    except OSError:
        return _format_utc_datetime(datetime.now(timezone.utc))


def _title_from_path(path: Path) -> str:
    """Genera un título legible a partir del nombre de archivo."""
    stem = _normalize_whitespace(path.stem.replace("_", " ").replace("-", " "))
    return stem or path.name


def _clean_extracted_text(raw_text: str) -> str:
    """Limpia texto extraído corrigiendo cortes de línea con guion y espacios múltiples."""
    if not raw_text:
        return ""
    joined_hyphens = re.sub(
        r"([a-záéíóúüñA-ZÁÉÍÓÚÜÑ])-\r?\n([a-záéíóúüñA-ZÁÉÍÓÚÜÑ])",
        r"\1\2",
        raw_text,
    )
    return _normalize_whitespace(joined_hyphens)


def _resolve_url_and_domain(
    path: Path,
    source_url: str | None,
    domain: str | None,
    default_url: str | None = None,
) -> tuple[str, str]:
    """Determina URL canónica y dominio normalizado para un documento importado."""
    if source_url is not None and source_url.strip():
        clean_url = _normalize_url(source_url)
        parsed = urlparse(clean_url)
        extracted_domain = _extract_domain(clean_url)
        if parsed.scheme in {"http", "https"} and extracted_domain:
            resolved_domain = _normalize_whitespace(domain).lower() if domain and domain.strip() else extracted_domain
            return clean_url, resolved_domain
        if parsed.scheme == "file" and parsed.path and parsed.path != "/":
            resolved_domain = _normalize_whitespace(domain).lower() if domain and domain.strip() else DEFAULT_LOCAL_DOMAIN
            return clean_url, resolved_domain
        raise DocumentImportError(f"source_url inválida para documento '{path.name}': '{source_url}'.")

    fallback_uri = default_url or path.resolve().as_uri()
    resolved_domain = _normalize_whitespace(domain).lower() if domain and domain.strip() else DEFAULT_LOCAL_DOMAIN
    return fallback_uri, resolved_domain


def _validate_readable_file(file_path: str | Path, expected_ext: str | None = None) -> Path:
    """Verifica que la ruta exista, sea un archivo legible y coincida con la extensión."""
    path = Path(file_path)
    if not path.exists():
        raise DocumentImportError(f"El archivo no existe: '{path}'.")
    if not path.is_file():
        raise DocumentImportError(f"La ruta no corresponde a un archivo: '{path}'.")

    ext = path.suffix.lower()
    if expected_ext and ext != expected_ext:
        raise DocumentImportError(
            f"Extensión inesperada para '{path.name}': se esperaba '{expected_ext}', se recibió '{ext or '(sin extensión)'}'."
        )
    if ext not in SUPPORTED_EXTENSIONS:
        raise DocumentImportError(
            f"Tipo de archivo no soportado '{ext or '(sin extensión)'}' en '{path.name}'."
        )
    return path


def _build_solr_document(
    *,
    path: Path,
    title: str,
    content: str,
    doc_type: str,
    published_at: str,
    category: str,
    source_url: str | None,
    domain: str | None,
    default_url: str | None = None,
    require_spanish: bool,
    min_content_length: int,
) -> dict:
    """Valida idioma español, normaliza al contrato Solr y retorna el documento listo."""
    if not content or len(content) < min_content_length:
        raise DocumentImportError(
            f"Documento '{path.name}' descartado: contenido insuficiente ({len(content)} caracteres, mínimo {min_content_length})."
        )

    if require_spanish and not is_spanish_content("", content, min_length=min_content_length):
        raise DocumentImportError(
            f"Documento '{path.name}' descartado: el contenido no parece estar en español."
        )

    clean_url, resolved_domain = _resolve_url_and_domain(path, source_url, domain, default_url=default_url)
    clean_category = _normalize_whitespace(category) if isinstance(category, str) else ""
    clean_title = _normalize_whitespace(title) or _title_from_path(path)

    raw_doc = {
        "title": clean_title,
        "content": content,
        "url": clean_url,
        "domain_s": resolved_domain,
        "category_s": clean_category or "general",
        "doc_type_s": doc_type,
        "published_at_dt": published_at,
    }
    prepared, err = prepare_solr_document(raw_doc)
    if prepared is None:
        raise DocumentImportError(err or f"Documento '{path.name}' no cumple el contrato Solr.")
    return prepared


def _import_pdf_stream(
    stream: str | io.BytesIO,
    *,
    path: Path,
    category: str,
    source_url: str | None,
    domain: str | None,
    default_url: str | None,
    title: str | None,
    require_spanish: bool,
    min_content_length: int,
) -> dict:
    """Extrae texto en español y metadatos desde una ruta o stream PDF."""
    try:
        reader = PdfReader(stream)
        if reader.is_encrypted:
            try:
                decrypt_status = reader.decrypt("")
            except Exception as exc:
                raise DocumentImportError(f"El PDF '{path.name}' está cifrado y no pudo abrirse: {exc}") from exc
            if not decrypt_status:
                raise DocumentImportError(f"El PDF '{path.name}' requiere contraseña para leerse.")

        page_texts: list[str] = []
        for page in reader.pages:
            extracted = page.extract_text() or ""
            if extracted.strip():
                page_texts.append(extracted)
    except DocumentImportError:
        raise
    except (PdfReadError, OSError, ValueError, Exception) as exc:
        raise DocumentImportError(f"Error al leer el PDF '{path.name}': {exc}") from exc

    clean_content = _clean_extracted_text("\n".join(page_texts))
    metadata = reader.metadata
    meta_title = ""
    raw_date: object = None
    if metadata is not None:
        meta_title = _normalize_whitespace(str(getattr(metadata, "title", "") or ""))
        raw_date = (
            getattr(metadata, "modification_date", None)
            or getattr(metadata, "creation_date", None)
            or metadata.get("/ModDate")
            or metadata.get("/CreationDate")
        )

    resolved_title = (
        _normalize_whitespace(title)
        if isinstance(title, str) and title.strip()
        else (meta_title or _title_from_path(path))
    )
    published_at = _parse_pdf_datetime(raw_date, path)

    return _build_solr_document(
        path=path,
        title=resolved_title,
        content=clean_content,
        doc_type="pdf",
        published_at=published_at,
        category=category,
        source_url=source_url,
        domain=domain,
        default_url=default_url,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def import_pdf(
    file_path: str | Path,
    category: str = "general",
    source_url: str | None = None,
    domain: str | None = None,
    title: str | None = None,
    require_spanish: bool = True,
    min_content_length: int = 50,
) -> dict:
    """Extrae título, texto en español y metadatos de un archivo PDF para Solr."""
    path = _validate_readable_file(file_path, expected_ext=".pdf")
    return _import_pdf_stream(
        str(path),
        path=path,
        category=category,
        source_url=source_url,
        domain=domain,
        default_url=None,
        title=title,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def _extract_docx_text_and_heading(document: Any) -> tuple[str, str]:
    """Extrae párrafos y celdas de tablas de un DOCX y el primer encabezado disponible."""
    chunks: list[str] = []
    first_heading = ""

    for paragraph in document.paragraphs:
        text = _normalize_whitespace(paragraph.text or "")
        if not text:
            continue
        chunks.append(text)
        style_name = (paragraph.style.name or "").lower() if paragraph.style else ""
        if not first_heading and (
            style_name.startswith("heading")
            or "title" in style_name
            or "título" in style_name
        ):
            first_heading = text

    for table in document.tables:
        for row in table.rows:
            seen_cells: set[int] = set()
            row_values: list[str] = []
            for cell in row.cells:
                cell_id = id(cell._tc)
                if cell_id in seen_cells:
                    continue
                seen_cells.add(cell_id)
                cell_text = _normalize_whitespace(cell.text or "")
                if cell_text:
                    row_values.append(cell_text)
            if row_values:
                chunks.append(" ".join(row_values))

    return _clean_extracted_text(" ".join(chunks)), first_heading


def _import_docx_stream(
    stream: str | io.BytesIO,
    *,
    path: Path,
    category: str,
    source_url: str | None,
    domain: str | None,
    default_url: str | None,
    title: str | None,
    require_spanish: bool,
    min_content_length: int,
) -> dict:
    """Extrae texto en español y metadatos desde una ruta o stream DOCX."""
    try:
        document = DocxDocument(stream)
        clean_content, first_heading = _extract_docx_text_and_heading(document)
        core_props = document.core_properties
        meta_title = _normalize_whitespace(str(core_props.title or ""))
        raw_date = core_props.modified or core_props.created
    except (PackageNotFoundError, OSError, ValueError, KeyError, Exception) as exc:
        raise DocumentImportError(f"Error al leer el DOCX '{path.name}': {exc}") from exc

    resolved_title = (
        _normalize_whitespace(title)
        if isinstance(title, str) and title.strip()
        else (meta_title or first_heading or _title_from_path(path))
    )
    published_at = _format_utc_datetime(raw_date) if isinstance(raw_date, datetime) else _fallback_file_datetime(path)

    return _build_solr_document(
        path=path,
        title=resolved_title,
        content=clean_content,
        doc_type="docx",
        published_at=published_at,
        category=category,
        source_url=source_url,
        domain=domain,
        default_url=default_url,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def import_docx(
    file_path: str | Path,
    category: str = "general",
    source_url: str | None = None,
    domain: str | None = None,
    title: str | None = None,
    require_spanish: bool = True,
    min_content_length: int = 50,
) -> dict:
    """Extrae título, texto en español y metadatos de un archivo DOCX para Solr."""
    path = _validate_readable_file(file_path, expected_ext=".docx")
    return _import_docx_stream(
        str(path),
        path=path,
        category=category,
        source_url=source_url,
        domain=domain,
        default_url=None,
        title=title,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def import_bytes(
    data: bytes,
    filename: str,
    category: str = "general",
    source_url: str | None = None,
    domain: str | None = None,
    title: str | None = None,
    require_spanish: bool = True,
    min_content_length: int = 50,
) -> dict:
    """Importa un documento PDF o DOCX desde bytes en memoria para carga vía API/web."""
    if not data:
        raise DocumentImportError("El archivo recibido está vacío.")

    safe_name = Path(filename or "").name.strip()
    if not safe_name:
        raise DocumentImportError("El nombre del archivo no puede estar vacío.")

    virtual_path = Path(safe_name)
    ext = virtual_path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise DocumentImportError(
            f"Tipo de archivo no soportado '{ext or '(sin extensión)'}' en '{safe_name}'."
        )

    default_url = f"file:///uploads/{quote(safe_name)}"
    buffer = io.BytesIO(data)
    if ext == ".pdf":
        return _import_pdf_stream(
            buffer,
            path=virtual_path,
            category=category,
            source_url=source_url,
            domain=domain,
            default_url=default_url,
            title=title,
            require_spanish=require_spanish,
            min_content_length=min_content_length,
        )
    return _import_docx_stream(
        buffer,
        path=virtual_path,
        category=category,
        source_url=source_url,
        domain=domain,
        default_url=default_url,
        title=title,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def import_document(
    file_path: str | Path,
    category: str = "general",
    source_url: str | None = None,
    domain: str | None = None,
    title: str | None = None,
    require_spanish: bool = True,
    min_content_length: int = 50,
) -> dict:
    """Importa un archivo PDF o DOCX según su extensión y lo normaliza al esquema Solr."""
    path = _validate_readable_file(file_path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        return import_pdf(
            path,
            category=category,
            source_url=source_url,
            domain=domain,
            title=title,
            require_spanish=require_spanish,
            min_content_length=min_content_length,
        )
    return import_docx(
        path,
        category=category,
        source_url=source_url,
        domain=domain,
        title=title,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
    )


def import_files(
    file_paths: Iterable[str | Path],
    *,
    category: str = "general",
    domain: str | None = None,
    solr_url: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    index_to_solr: bool = True,
    verify_count: bool = True,
    require_spanish: bool = True,
    min_content_length: int = 50,
    indexer: SolrIndexer | None = None,
) -> ImportResult:
    """Procesa múltiples archivos PDF/DOCX y opcionalmente los indexa en Apache Solr."""
    result = ImportResult()

    for raw_path in file_paths:
        result.files_scanned += 1
        try:
            doc = import_document(
                raw_path,
                category=category,
                domain=domain,
                require_spanish=require_spanish,
                min_content_length=min_content_length,
            )
            result.documents.append(doc)
        except DocumentImportError as exc:
            result.documents_discarded += 1
            result.discarded_reasons.append(str(exc))
            logger.warning("%s", exc)

    result.documents_extracted = len(result.documents)

    if not index_to_solr or not result.documents:
        return result

    active_indexer = indexer or SolrIndexer(solr_url=solr_url, batch_size=batch_size)
    index_res: IndexResult = active_indexer.index_documents(result.documents, commit=True)

    result.documents_indexed = index_res.documents_indexed
    result.documents_discarded += index_res.documents_discarded
    result.batches_sent = index_res.batches_sent
    result.batches_failed = index_res.batches_failed
    result.suggest_rebuilt = index_res.suggest_rebuilt
    result.errors.extend(index_res.errors)
    result.discarded_reasons.extend(index_res.discarded_reasons)

    if verify_count:
        try:
            result.solr_total_count = active_indexer.count_documents("*:*")
        except RuntimeError as exc:
            result.errors.append(str(exc))

    return result


def import_directory(
    directory: str | Path,
    *,
    recursive: bool = True,
    category: str = "general",
    domain: str | None = None,
    solr_url: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    index_to_solr: bool = True,
    verify_count: bool = True,
    require_spanish: bool = True,
    min_content_length: int = 50,
    indexer: SolrIndexer | None = None,
) -> ImportResult:
    """Escanea un directorio en busca de PDF/DOCX y los ingesta en Solr mediante SolrIndexer."""
    base_dir = Path(directory)
    if not base_dir.exists() or not base_dir.is_dir():
        raise DocumentImportError(f"El directorio no existe o no es válido: '{base_dir}'.")

    iterator = base_dir.rglob("*") if recursive else base_dir.iterdir()
    candidate_files = sorted(
        path
        for path in iterator
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    return import_files(
        candidate_files,
        category=category,
        domain=domain,
        solr_url=solr_url,
        batch_size=batch_size,
        index_to_solr=index_to_solr,
        verify_count=verify_count,
        require_spanish=require_spanish,
        min_content_length=min_content_length,
        indexer=indexer,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Importa documentos PDF y DOCX en español hacia Apache Solr 10."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="Archivos (.pdf/.docx) o directorios a importar.",
    )
    parser.add_argument("--category", default="general", help="Categoría en Solr (category_s).")
    parser.add_argument("--domain", default=None, help="Dominio lógico para domain_s (default: local).")
    parser.add_argument("--solr-url", default=None, help="URL base del core Solr (default: SOLR_URL).")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Tamaño de lote para /update.")
    parser.add_argument("--no-recursive", action="store_true", help="No recorrer subdirectorios.")
    parser.add_argument("--dry-run", action="store_true", help="Extrae y valida sin indexar en Solr.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = _parse_args(argv)

    files_to_import: list[Path] = []
    for raw_target in args.paths:
        target = Path(raw_target)
        if target.is_dir():
            iterator = target.rglob("*") if not args.no_recursive else target.iterdir()
            files_to_import.extend(
                sorted(p for p in iterator if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)
            )
        else:
            files_to_import.append(target)

    result = import_files(
        files_to_import,
        category=args.category,
        domain=args.domain,
        solr_url=args.solr_url,
        batch_size=args.batch_size,
        index_to_solr=not args.dry_run,
        verify_count=not args.dry_run,
    )

    print(
        f"Importación finalizada | escaneados={result.files_scanned} | "
        f"extraídos={result.documents_extracted} | indexados={result.documents_indexed} | "
        f"descartados={result.documents_discarded} | total_solr={result.solr_total_count}"
    )
    if result.discarded_reasons:
        for reason in result.discarded_reasons[:10]:
            print(f"  [DESCARTADO] {reason}")
    if result.errors:
        for err in result.errors[:10]:
            print(f"  [ERROR] {err}")

    if args.dry_run:
        return 0 if result.documents_extracted > 0 and not result.errors else 1
    return 0 if result.documents_indexed > 0 and not result.errors else 1


if __name__ == "__main__":
    sys.exit(main())
