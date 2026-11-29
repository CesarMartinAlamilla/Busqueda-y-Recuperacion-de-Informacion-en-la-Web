"""API REST del Sistema de Búsqueda y Recuperación en Español."""

import base64
import binascii
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
import requests

from api.schemas import (
    CorpusDocumentItem,
    CorpusStatusResponse,
    CrawlRequest,
    CrawlResponse,
    FacetItem,
    ImportDocumentRequest,
    ImportDocumentResponse,
    SearchFacets,
    SearchMode,
    SearchResponse,
    SearchResultItem,
    SuggestResponse,
)
from crawler.importers import DocumentImportError, import_bytes
from crawler.indexer import SolrIndexer
from crawler.pipeline import run_crawl_pipeline
from search_engine.client import SolrSearchClient
from search_engine.xml_exporter import export_to_xml_bytes

SOLR_URL = os.getenv("SOLR_URL", "http://solr:8983/solr/buscador_es")
ALLOWED_FACET_FIELDS = {"domain_s", "category_s", "doc_type_s"}
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

app = FastAPI(
    title="Sistema de Búsqueda y Recuperación en Español",
    description="API REST para búsqueda ponderada/booleana, autocompletado, facetas e ingesta.",
    version="0.2.0",
)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Sirve la interfaz web interactiva de búsqueda desde api/templates/index.html."""
    template_path = TEMPLATES_DIR / "index.html"
    if not template_path.is_file():
        raise HTTPException(status_code=500, detail="Plantilla index.html no encontrada.")
    return HTMLResponse(content=template_path.read_text(encoding="utf-8"))


@app.get("/health")
def health() -> dict:
    """Verifica disponibilidad del servicio web y conexión con Solr."""
    solr_ping_url = f"{SOLR_URL.rstrip('/')}/admin/ping"
    try:
        resp = requests.get(solr_ping_url, timeout=3)
        if resp.ok:
            try:
                solr_status = resp.json().get("status", "UNKNOWN")
            except ValueError:
                solr_status = "INVALID_RESPONSE"
        else:
            solr_status = f"HTTP {resp.status_code}"
    except requests.RequestException as exc:
        solr_status = f"UNREACHABLE: {exc}"

    return {
        "status": "ok",
        "solr_url": SOLR_URL,
        "solr_status": solr_status,
    }


def _normalize_fq_filters(fq_list: list[str] | None) -> list[str]:
    """Valida filtros facetados campo:valor y escapa valores para Solr."""
    if not fq_list:
        return []
    normalized: list[str] = []
    for raw_filter in fq_list:
        if ":" not in raw_filter:
            raise ValueError(f"Filtro facetado inválido '{raw_filter}'. Usa formato campo:valor.")
        field, value = raw_filter.split(":", 1)
        field = field.strip()
        value = value.strip()
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        if field not in ALLOWED_FACET_FIELDS or not value:
            raise ValueError(
                f"Campo o valor de faceta no permitido en '{raw_filter}'. "
                f"Campos válidos: {', '.join(sorted(ALLOWED_FACET_FIELDS))}."
            )
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        normalized.append(f'{field}:"{escaped}"')
    return normalized


def _dict_to_facet_items(facet_map: object) -> list[FacetItem]:
    """Convierte el diccionario {valor: conteo} de SolrSearchClient a list[FacetItem]."""
    if not isinstance(facet_map, dict):
        return []
    return [FacetItem(value=str(k), count=int(v)) for k, v in facet_map.items()]


def _execute_solr_search(
    q: str,
    mode: SearchMode,
    fq: list[str] | None,
    rows: int,
    start: int,
    ids: list[str] | None = None,
) -> tuple[str, dict]:
    """Valida parámetros de consulta y ejecuta búsqueda en SolrSearchClient."""
    clean_q = q.strip()
    if not clean_q:
        raise HTTPException(status_code=400, detail="El parámetro de búsqueda 'q' no puede estar vacío.")

    try:
        normalized_fq = _normalize_fq_filters(fq)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    effective_rows = rows
    page = (start // rows) + 1
    if ids is not None:
        clean_ids = [doc_id.strip() for doc_id in ids if doc_id and doc_id.strip()]
        if not clean_ids:
            raise HTTPException(
                status_code=400,
                detail="Debes seleccionar al menos un documento para exportar en XML.",
            )
        escaped_ids = []
        for doc_id in clean_ids:
            escaped = doc_id.replace("\\", "\\\\").replace('"', '\\"')
            escaped_ids.append(f'"{escaped}"')
        normalized_fq.append(f"id:({' OR '.join(escaped_ids)})")
        page = 1
        effective_rows = max(rows, len(clean_ids))

    solr_mode = "boolean" if mode == "boolean" else "edismax"
    client = SolrSearchClient(base_url=SOLR_URL)

    try:
        raw_res = client.search(
            query=clean_q,
            mode=solr_mode,
            filters=normalized_fq or None,
            page=page,
            page_size=effective_rows,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando el motor Solr: {exc}") from exc

    if raw_res.get("error"):
        err_msg = str(raw_res["error"])
        status_code = 503 if "conectar" in err_msg.lower() else 502
        raise HTTPException(status_code=status_code, detail=err_msg)

    return clean_q, raw_res


@app.get("/api/search", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1, description="Consulta de búsqueda en español."),
    mode: SearchMode = Query(
        default="weighted",
        description="Modo de búsqueda: weighted (relevancia ponderada) o boolean.",
    ),
    fq: list[str] | None = Query(
        default=None,
        description="Filtros facetados en formato campo:valor (ej. domain_s:ciencia.gob.mx).",
    ),
    rows: int = Query(default=10, ge=1, le=100, description="Cantidad de resultados por página."),
    start: int = Query(default=0, ge=0, description="Desplazamiento inicial para paginación."),
) -> SearchResponse:
    """Ejecuta búsqueda real en Solr 10 con facetas, snippets y sugerencia ortográfica."""
    clean_q, raw_res = _execute_solr_search(q=q, mode=mode, fq=fq, rows=rows, start=start)

    raw_facets = raw_res.get("facets", {})
    facets = SearchFacets(
        domain_s=_dict_to_facet_items(raw_facets.get("domain_s")),
        category_s=_dict_to_facet_items(raw_facets.get("category_s")),
        doc_type_s=_dict_to_facet_items(raw_facets.get("doc_type_s")),
    )

    results = [
        SearchResultItem(
            id=str(doc.get("id", "")),
            title=str(doc.get("title", "")),
            url=str(doc.get("url", "")),
            domain_s=str(doc.get("domain_s", "")),
            category_s=str(doc.get("category_s", "")),
            doc_type_s=str(doc.get("doc_type_s", "")),
            published_at_dt=str(doc.get("published_at_dt", "")),
            score=max(0.0, float(doc.get("score") or 0.0)),
            snippet=str(doc.get("snippet", "")),
        )
        for doc in raw_res.get("results", [])
    ]

    return SearchResponse(
        query=clean_q,
        mode=mode,
        total=int(raw_res.get("total", 0)),
        elapsed_ms=max(0, int(raw_res.get("query_time_ms", 0))),
        results=results,
        facets=facets,
        did_you_mean=raw_res.get("did_you_mean"),
    )


@app.get("/api/search/xml")
def search_xml(
    q: str = Query(..., min_length=1, description="Consulta de búsqueda en español."),
    mode: SearchMode = Query(
        default="weighted",
        description="Modo de búsqueda: weighted (relevancia ponderada) o boolean.",
    ),
    fq: list[str] | None = Query(
        default=None,
        description="Filtros facetados en formato campo:valor.",
    ),
    rows: int = Query(default=10, ge=1, le=100, description="Cantidad de resultados por página."),
    start: int = Query(default=0, ge=0, description="Desplazamiento inicial para paginación."),
    ids: list[str] | None = Query(default=None, description="IDs seleccionados para exportar en XML."),
    download: bool = Query(default=False, description="Si es true, fuerza descarga como archivo XML."),
) -> Response:
    """Exporta la respuesta de búsqueda en formato XML UTF-8 bien formado."""
    _clean_q, raw_res = _execute_solr_search(q=q, mode=mode, fq=fq, rows=rows, start=start, ids=ids)
    xml_bytes = export_to_xml_bytes(raw_res, pretty=True)
    headers = {}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="resultados_busqueda.xml"'
    return Response(content=xml_bytes, media_type="application/xml; charset=utf-8", headers=headers)


@app.get("/api/suggest", response_model=SuggestResponse)
def suggest(
    prefix: str = Query(..., min_length=1, description="Prefijo o subcadena para autocompletado."),
    limit: int = Query(default=10, ge=1, le=20, description="Número máximo de sugerencias."),
) -> SuggestResponse:
    """Retorna sugerencias reales desde Solr SuggestComponent (/suggest)."""
    clean_prefix = prefix.strip()
    if not clean_prefix:
        raise HTTPException(status_code=400, detail="El parámetro 'prefix' no puede estar vacío.")

    client = SolrSearchClient(base_url=SOLR_URL)
    suggestions = client.autocomplete(prefix=clean_prefix, count=limit)
    if not suggestions and not client.ping():
        raise HTTPException(
            status_code=503,
            detail="El servicio Solr no está disponible para sugerencias.",
        )
    return SuggestResponse(prefix=clean_prefix, suggestions=suggestions)


@app.post("/api/crawl", response_model=CrawlResponse)
def crawl(payload: CrawlRequest) -> CrawlResponse:
    """Inicia un rastreo HTML desde una URL semilla e indexa los resultados en Solr."""
    try:
        pipeline_result = run_crawl_pipeline(
            seed_urls=str(payload.seed_url),
            max_pages=payload.max_pages,
            max_depth=payload.max_depth,
            solr_url=SOLR_URL,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=f"No se pudo conectar con Solr: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error ejecutando el rastreo: {exc}") from exc

    if pipeline_result.documents_indexed == 0 and pipeline_result.errors:
        detail = "; ".join(pipeline_result.errors)
        lowered = detail.lower()
        status_code = 503 if ("solr" in lowered and ("conectar" in lowered or "connection" in lowered)) else 502
        raise HTTPException(status_code=status_code, detail=detail)

    return CrawlResponse(**pipeline_result.to_crawl_response_dict())


@app.post("/api/import", response_model=ImportDocumentResponse)
def import_uploaded_document(payload: ImportDocumentRequest) -> ImportDocumentResponse:
    """Recibe un PDF o DOCX en Base64 desde el navegador/API, extrae texto en español y lo indexa en Solr."""
    raw_b64 = payload.content_base64.strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]

    try:
        file_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Contenido Base64 inválido: {exc}") from exc

    try:
        doc = import_bytes(
            file_bytes,
            filename=payload.filename,
            category=payload.category,
            source_url=payload.source_url,
            domain=payload.domain,
            title=payload.title,
        )
    except DocumentImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    indexer = SolrIndexer(solr_url=SOLR_URL)
    index_res = indexer.index_documents([doc], commit=True)
    if index_res.batches_failed > 0 or index_res.documents_indexed == 0:
        detail = "; ".join(index_res.errors or index_res.discarded_reasons) or "Error indexando en Solr."
        raise HTTPException(status_code=502, detail=detail)

    try:
        total_docs = indexer.count_documents("*:*")
    except RuntimeError:
        total_docs = 0

    content = doc["content"]
    preview = f"{content[:220].rstrip()}..." if len(content) > 220 else content
    return ImportDocumentResponse(
        status="ok",
        id=doc["id"],
        title=doc["title"],
        url=doc["url"],
        domain_s=doc["domain_s"],
        category_s=doc["category_s"],
        doc_type_s=doc["doc_type_s"],
        published_at_dt=doc["published_at_dt"],
        content_preview=preview,
        solr_total_count=total_docs,
        message=f"Documento '{doc['title']}' ({doc['doc_type_s'].upper()}) indexado en buscador_es.",
    )


def _parse_solr_facet_items(flat_list: object) -> list[FacetItem]:
    """Convierte el arreglo alternado [valor, conteo, ...] de Solr en FacetItem."""
    if not isinstance(flat_list, list):
        return []
    items: list[FacetItem] = []
    for idx in range(0, len(flat_list) - 1, 2):
        items.append(FacetItem(value=str(flat_list[idx]), count=int(flat_list[idx + 1])))
    return items


@app.get("/api/corpus", response_model=CorpusStatusResponse)
def get_corpus_status(
    q: str = Query(default="*:*", description="Consulta en español o *:* para listar recientes."),
    doc_type: str | None = Query(default=None, description="Filtrar por tipo: html, pdf o docx."),
    category: str | None = Query(default=None, description="Filtrar por categoría (category_s)."),
    rows: int = Query(default=20, ge=1, le=100, description="Máximo de documentos a mostrar."),
) -> CorpusStatusResponse:
    """Consulta en vivo los documentos y facetas reales almacenados en Apache Solr."""
    clean_q = q.strip() or "*:*"
    params: list[tuple[str, str]] = [
        ("wt", "json"),
        ("q", clean_q),
        ("rows", str(rows)),
        ("fl", "id,title,url,domain_s,category_s,doc_type_s,published_at_dt,content"),
        ("facet", "true"),
        ("facet.mincount", "1"),
        ("facet.field", "domain_s"),
        ("facet.field", "category_s"),
        ("facet.field", "doc_type_s"),
    ]
    if clean_q == "*:*":
        params.append(("sort", "published_at_dt desc"))
    else:
        params.extend([
            ("defType", "edismax"),
            ("qf", "title^3.5 category_s^2.0 content^1.0"),
            ("sort", "score desc"),
        ])

    if doc_type and doc_type.strip():
        safe_type = doc_type.strip().replace('"', "")
        params.append(("fq", f'doc_type_s:"{safe_type}"'))
    if category and category.strip():
        safe_cat = category.strip().replace('"', "")
        params.append(("fq", f'category_s:"{safe_cat}"'))

    select_url = f"{SOLR_URL.rstrip('/')}/select"
    try:
        resp = requests.get(select_url, params=params, timeout=10)
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise HTTPException(status_code=503, detail=f"No se pudo conectar a Solr: {exc}") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando Solr: {exc}") from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Solr respondió HTTP {resp.status_code}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Respuesta JSON inválida desde Solr.") from exc
    solr_response = payload.get("response", {})
    raw_facets = payload.get("facet_counts", {}).get("facet_fields", {})

    facets = SearchFacets(
        domain_s=_parse_solr_facet_items(raw_facets.get("domain_s")),
        category_s=_parse_solr_facet_items(raw_facets.get("category_s")),
        doc_type_s=_parse_solr_facet_items(raw_facets.get("doc_type_s")),
    )

    documents: list[CorpusDocumentItem] = []
    for doc in solr_response.get("docs", []):
        raw_content = str(doc.get("content", "") or "")
        preview = f"{raw_content[:220].rstrip()}..." if len(raw_content) > 220 else raw_content
        documents.append(
            CorpusDocumentItem(
                id=str(doc.get("id", "")),
                title=str(doc.get("title", "")),
                url=str(doc.get("url", "")),
                domain_s=str(doc.get("domain_s", "")),
                category_s=str(doc.get("category_s", "")),
                doc_type_s=str(doc.get("doc_type_s", "")),
                published_at_dt=str(doc.get("published_at_dt", "")),
                content_preview=preview,
            )
        )

    return CorpusStatusResponse(
        total=int(solr_response.get("numFound", 0)),
        facets=facets,
        documents=documents,
    )
