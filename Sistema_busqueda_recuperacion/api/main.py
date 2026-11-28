"""API REST del Sistema de Búsqueda y Recuperación en Español."""

import base64
import binascii
import os

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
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

SOLR_URL = os.getenv("SOLR_URL", "http://solr:8983/solr/buscador_es")
ALLOWED_FACET_FIELDS = {"domain_s", "category_s", "doc_type_s"}

app = FastAPI(
    title="Sistema de Búsqueda y Recuperación en Español",
    description="API REST para búsqueda ponderada/booleana, autocompletado, facetas e ingesta.",
    version="0.2.0",
)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Interfaz web operativa para ingesta PDF/DOCX, rastreo y verificación del corpus en Solr."""
    html = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Buscador Web en Español — Ingesta y Corpus Solr</title>
  <style>
    :root { --bg: #f8fafc; --card: #ffffff; --border: #e2e8f0; --text: #0f172a; --muted: #475569; --primary: #2563eb; --primary-dark: #1d4ed8; --ok-bg: #ecfdf5; --ok-border: #10b981; --err-bg: #fef2f2; --err-border: #ef4444; }
    * { box-sizing: border-box; }
    body { font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 1.5rem; }
    .container { max-width: 1080px; margin: 0 auto; display: grid; gap: 1.25rem; }
    header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 1rem; }
    h1 { margin: 0; font-size: 1.5rem; }
    .nav-links a { color: var(--primary); text-decoration: none; font-weight: 600; margin-left: 1rem; font-size: 0.92rem; }
    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 1.25rem; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 1.25rem; box-shadow: 0 1px 2px rgba(0,0,0,0.04); }
    .card h2 { margin: 0 0 0.75rem; font-size: 1.12rem; }
    label { display: block; font-size: 0.85rem; font-weight: 600; margin: 0.65rem 0 0.25rem; color: var(--muted); }
    input[type="text"], input[type="url"], input[type="number"], input[type="file"], select {
      width: 100%; padding: 0.55rem 0.7rem; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 0.92rem; background: #fff;
    }
    button {
      margin-top: 0.85rem; background: var(--primary); color: #fff; border: none; border-radius: 6px;
      padding: 0.6rem 1rem; font-weight: 600; cursor: pointer; font-size: 0.92rem;
    }
    button:hover { background: var(--primary-dark); }
    button:disabled { opacity: 0.6; cursor: wait; }
    .btn-secondary { background: #e2e8f0; color: var(--text); margin-top: 0; padding: 0.4rem 0.75rem; font-size: 0.84rem; }
    .btn-secondary:hover { background: #cbd5e1; }
    .btn-secondary.active { background: var(--primary); color: #fff; }
    .status-box { margin-top: 0.85rem; padding: 0.75rem; border-radius: 6px; font-size: 0.88rem; display: none; }
    .status-ok { display: block; background: var(--ok-bg); border: 1px solid var(--ok-border); }
    .status-err { display: block; background: var(--err-bg); border: 1px solid var(--err-border); }
    .toolbar { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; margin-bottom: 0.85rem; }
    .toolbar input[type="text"] { flex: 1; min-width: 220px; }
    .badges { display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0.5rem 0 0.85rem; }
    .badge { background: #eff6ff; color: #1e40af; border: 1px solid #bfdbfe; border-radius: 999px; padding: 0.2rem 0.65rem; font-size: 0.8rem; font-weight: 600; }
    .badge.pdf { background: #fef3c7; color: #92400e; border-color: #fde68a; }
    .badge.docx { background: #ede9fe; color: #5b21b6; border-color: #ddd6fe; }
    .doc-list { display: grid; gap: 0.7rem; }
    .doc-item { border: 1px solid var(--border); border-radius: 8px; padding: 0.8rem; background: #fcfcfd; }
    .doc-title { font-weight: 700; font-size: 0.98rem; margin-bottom: 0.25rem; }
    .doc-meta { font-size: 0.8rem; color: var(--muted); margin-bottom: 0.35rem; display: flex; flex-wrap: wrap; gap: 0.5rem; }
    .doc-preview { font-size: 0.88rem; color: #334155; line-height: 1.4; }
    code { background: #f1f5f9; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.82rem; word-break: break-all; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Buscador Web en Español — Panel de Ingesta y Corpus</h1>
        <div id="healthLine" style="font-size:0.86rem;color:#475569;margin-top:0.25rem;">Verificando conexión con Solr...</div>
      </div>
      <div class="nav-links">
        <a href="/docs">/docs (Swagger)</a>
        <a href="/health">/health</a>
      </div>
    </header>

    <div class="grid-2">
      <section class="card">
        <h2>Subir documento PDF o DOCX al corpus</h2>
        <form id="importForm">
          <label for="docFile">Archivo (.pdf o .docx en español)</label>
          <input id="docFile" type="file" accept=".pdf,.docx" required />

          <label for="docCategory">Categoría (<code>category_s</code>)</label>
          <input id="docCategory" type="text" value="Académico" list="categoryOptions" required />
          <datalist id="categoryOptions">
            <option value="Académico"></option>
            <option value="Tecnología"></option>
            <option value="Ciencia"></option>
            <option value="Noticias"></option>
            <option value="Educación"></option>
          </datalist>

          <label for="docTitle">Título personalizado (opcional)</label>
          <input id="docTitle" type="text" placeholder="Si se omite, se extrae de metadatos o nombre" />

          <button id="importBtn" type="submit">Subir e indexar en Solr</button>
        </form>
        <div id="importResult" class="status-box"></div>
      </section>

      <section class="card">
        <h2>Rastrear sitio web en español (<code>POST /api/crawl</code>)</h2>
        <form id="crawlForm">
          <label for="seedUrl">URL semilla</label>
          <input id="seedUrl" type="url" value="https://ciencia.unam.mx/" required />
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.75rem;">
            <div>
              <label for="maxPages">Máx. páginas</label>
              <input id="maxPages" type="number" min="1" max="50" value="3" />
            </div>
            <div>
              <label for="maxDepth">Profundidad</label>
              <input id="maxDepth" type="number" min="0" max="3" value="1" />
            </div>
          </div>
          <button id="crawlBtn" type="submit">Ejecutar rastreo hacia Solr</button>
        </form>
        <div id="crawlResult" class="status-box"></div>
      </section>
    </div>

    <section class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;margin-bottom:0.75rem;">
        <h2 style="margin:0;">Corpus actual en Apache Solr (<span id="totalCount">0</span> documentos)</h2>
        <button type="button" class="btn-secondary" onclick="loadCorpus()">Actualizar</button>
      </div>
      <div class="toolbar">
        <input id="searchInput" type="text" placeholder="Buscar en el corpus (ej. título, tema, palabra clave o *:*)" />
        <button type="button" style="margin-top:0;" onclick="loadCorpus()">Buscar</button>
      </div>
      <div class="toolbar">
        <button type="button" class="btn-secondary active" data-type="" onclick="setTypeFilter(this)">Todos</button>
        <button type="button" class="btn-secondary" data-type="pdf" onclick="setTypeFilter(this)">Solo PDF</button>
        <button type="button" class="btn-secondary" data-type="docx" onclick="setTypeFilter(this)">Solo DOCX</button>
        <button type="button" class="btn-secondary" data-type="html" onclick="setTypeFilter(this)">Solo HTML</button>
      </div>
      <div id="facetBadges" class="badges"></div>
      <div id="docList" class="doc-list"></div>
    </section>
  </div>

  <script>
    let currentDocType = "";

    function escapeHtml(str) {
      return String(str ?? "").replace(/[&<>"']/g, (ch) => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
      ));
    }

    function arrayBufferToBase64(buffer) {
      const bytes = new Uint8Array(buffer);
      let binary = "";
      const chunkSize = 0x8000;
      for (let i = 0; i < bytes.length; i += chunkSize) {
        binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
      }
      return btoa(binary);
    }

    async function loadHealth() {
      try {
        const res = await fetch("/health");
        const data = await res.json();
        document.getElementById("healthLine").innerHTML =
          `Solr: <strong>${escapeHtml(data.solr_status)}</strong> · <code>${escapeHtml(data.solr_url)}</code>`;
      } catch (err) {
        document.getElementById("healthLine").textContent = "Error consultando /health";
      }
    }

    function setTypeFilter(btn) {
      document.querySelectorAll("[data-type]").forEach((el) => el.classList.remove("active"));
      btn.classList.add("active");
      currentDocType = btn.getAttribute("data-type") || "";
      loadCorpus();
    }

    async function loadCorpus() {
      const q = document.getElementById("searchInput").value.trim() || "*:*";
      const params = new URLSearchParams({ q, rows: "25" });
      if (currentDocType) params.set("doc_type", currentDocType);

      const listEl = document.getElementById("docList");
      const badgesEl = document.getElementById("facetBadges");
      try {
        const res = await fetch(`/api/corpus?${params.toString()}`);
        const data = await res.json();
        if (!res.ok) {
          listEl.innerHTML = `<div class="status-box status-err">${escapeHtml(data.detail || "Error consultando Solr")}</div>`;
          return;
        }
        document.getElementById("totalCount").textContent = data.total;

        const badges = [];
        for (const item of (data.facets.doc_type_s || [])) {
          badges.push(`<span class="badge ${escapeHtml(item.value)}">${escapeHtml(item.value.toUpperCase())}: ${item.count}</span>`);
        }
        for (const item of (data.facets.category_s || [])) {
          badges.push(`<span class="badge">${escapeHtml(item.value)}: ${item.count}</span>`);
        }
        badgesEl.innerHTML = badges.join("");

        if (!data.documents.length) {
          listEl.innerHTML = `<p style="color:#64748b;margin:0.5rem 0;">No hay documentos que coincidan con este filtro.</p>`;
          return;
        }
        listEl.innerHTML = data.documents.map((doc) => `
          <article class="doc-item">
            <div class="doc-title">${escapeHtml(doc.title)}</div>
            <div class="doc-meta">
              <span class="badge ${escapeHtml(doc.doc_type_s)}">${escapeHtml(doc.doc_type_s.toUpperCase())}</span>
              <span>Categoría: <strong>${escapeHtml(doc.category_s)}</strong></span>
              <span>Dominio: <strong>${escapeHtml(doc.domain_s)}</strong></span>
              <span>Fecha: <code>${escapeHtml(doc.published_at_dt)}</code></span>
            </div>
            <div class="doc-meta">ID SHA-256: <code>${escapeHtml(doc.id)}</code></div>
            <div class="doc-preview">${escapeHtml(doc.content_preview)}</div>
          </article>
        `).join("");
      } catch (err) {
        listEl.innerHTML = `<div class="status-box status-err">Error de red al consultar /api/corpus</div>`;
      }
    }

    document.getElementById("importForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("docFile");
      const file = fileInput.files[0];
      const box = document.getElementById("importResult");
      const btn = document.getElementById("importBtn");
      if (!file) return;

      btn.disabled = true;
      box.className = "status-box";
      box.textContent = "Procesando e indexando documento...";

      try {
        const buffer = await file.arrayBuffer();
        const payload = {
          filename: file.name,
          content_base64: arrayBufferToBase64(buffer),
          category: document.getElementById("docCategory").value.trim() || "general",
          title: document.getElementById("docTitle").value.trim() || null,
        };
        const res = await fetch("/api/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          box.className = "status-box status-err";
          box.innerHTML = `<strong>No se pudo importar:</strong> ${escapeHtml(data.detail || "Error desconocido")}`;
        } else {
          box.className = "status-box status-ok";
          box.innerHTML = `
            <strong>Indexado correctamente en Solr</strong> (total corpus: <strong>${data.solr_total_count}</strong>)<br/>
            Título: <strong>${escapeHtml(data.title)}</strong> (${escapeHtml(data.doc_type_s.toUpperCase())})<br/>
            ID: <code>${escapeHtml(data.id)}</code><br/>
            Extracto: ${escapeHtml(data.content_preview)}
          `;
          fileInput.value = "";
          document.getElementById("docTitle").value = "";
          await loadCorpus();
        }
      } catch (err) {
        box.className = "status-box status-err";
        box.textContent = `Error al subir el archivo: ${err.message}`;
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("crawlForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const box = document.getElementById("crawlResult");
      const btn = document.getElementById("crawlBtn");
      btn.disabled = true;
      box.className = "status-box";
      box.textContent = "Rastreando e indexando...";
      try {
        const payload = {
          seed_url: document.getElementById("seedUrl").value.trim(),
          max_pages: Number(document.getElementById("maxPages").value) || 3,
          max_depth: Number(document.getElementById("maxDepth").value) || 1,
        };
        const res = await fetch("/api/crawl", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          box.className = "status-box status-err";
          box.textContent = data.detail || "Error al rastrear";
        } else {
          box.className = "status-box status-ok";
          box.textContent = data.message;
          await loadCorpus();
        }
      } catch (err) {
        box.className = "status-box status-err";
        box.textContent = `Error de red: ${err.message}`;
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("searchInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        loadCorpus();
      }
    });

    loadHealth();
    loadCorpus();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html)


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
    clean_q = q.strip()
    if not clean_q:
        raise HTTPException(status_code=400, detail="El parámetro de búsqueda 'q' no puede estar vacío.")

    try:
        normalized_fq = _normalize_fq_filters(fq)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    solr_mode = "boolean" if mode == "boolean" else "edismax"
    page = (start // rows) + 1
    client = SolrSearchClient(base_url=SOLR_URL)

    try:
        raw_res = client.search(
            query=clean_q,
            mode=solr_mode,
            filters=normalized_fq or None,
            page=page,
            page_size=rows,
        )
    except (ValueError,) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando el motor Solr: {exc}") from exc

    if raw_res.get("error"):
        err_msg = str(raw_res["error"])
        status_code = 503 if "conectar" in err_msg.lower() else 502
        raise HTTPException(status_code=status_code, detail=err_msg)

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
