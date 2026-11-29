"""Suite automatizada end-to-end para los 9 requisitos obligatorios y los 2 extras."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
import socket
import threading
import time
import xml.etree.ElementTree as ET

from docx import Document as DocxDocument
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest
import requests
import uvicorn

import api.main as api_main
from search_engine.client import SolrSearchClient

UNIQUE_TAG = "rubricaqbits"

CONTROLLED_DOCS = [
    {
        "id": "rubrica-doc-title",
        "url": "https://ejemplo-rubrica.edu/neurociencia-title",
        "domain_s": "ejemplo-rubrica.edu",
        "category_s": "Astronomía",
        "doc_type_s": "html",
        "published_at_dt": "2026-11-28T10:00:00Z",
        "title": "Neurociencia cuántica aplicada y astronomía",
        "content": (
            "Documento de prueba rubricaqbits sobre neurociencia cuántica, modelos de astronomía "
            "computacional y análisis espectral avanzado en español."
        ),
    },
    {
        "id": "rubrica-doc-content",
        "url": "https://laboratorio-rubrica.mx/neurociencia-content",
        "domain_s": "laboratorio-rubrica.mx",
        "category_s": "Robótica",
        "doc_type_s": "html",
        "published_at_dt": "2026-11-28T11:00:00Z",
        "title": "Sistemas de robótica autónoma e hidráulica",
        "content": (
            "Artículo técnico rubricaqbits dedicado a la robótica, la hidráulica industrial y "
            "aplicaciones experimentales de neurociencia cuántica y astronomía."
        ),
    },
    {
        "id": "rubrica-doc-sinonimo",
        "url": "https://movilidad-rubrica.mx/automovil-electrico",
        "domain_s": "movilidad-rubrica.mx",
        "category_s": "Transporte",
        "doc_type_s": "html",
        "published_at_dt": "2026-11-28T12:00:00Z",
        "title": "El automóvil eléctrico en la ciudad inteligente",
        "content": (
            "Análisis rubricaqbits rubricasinonimovelo sobre el automóvil sostenible, baterías "
            "de estado sólido y transporte limpio sin mencionar la palabra equivalente."
        ),
    },
]


def _resolve_live_solr_url() -> str | None:
    """Detecta una instancia activa de Solr para ejecutar pruebas end-to-end."""
    candidates = [
        os.getenv("SOLR_URL", api_main.SOLR_URL),
        "http://solr:8983/solr/buscador_es",
        "http://localhost:8983/solr/buscador_es",
    ]
    seen: set[str] = set()
    for url in candidates:
        clean = url.rstrip("/")
        if clean in seen:
            continue
        seen.add(clean)
        try:
            resp = requests.get(f"{clean}/admin/ping", timeout=2)
            if resp.ok and resp.json().get("status") == "OK":
                return clean
        except (requests.RequestException, ValueError):
            continue
    return None


def _build_pdf_bytes(title: str, lines: list[str]) -> bytes:
    """Construye un PDF en memoria con texto UTF-8/Latin-1 extraíble mediante pypdf."""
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

    chunks = [b"BT /F1 12 Tf 50 740 Td 16 TL "]
    for idx, line in enumerate(lines):
        if idx > 0:
            chunks.append(b"T* ")
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        chunks.append(b"(" + safe.encode("latin-1", errors="replace") + b") Tj ")
    chunks.append(b"ET")

    stream = DecodedStreamObject()
    stream.set_data(b"".join(chunks))
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": title})

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes(title: str, paragraphs: list[str]) -> bytes:
    """Construye un DOCX válido en memoria mediante python-docx."""
    doc = DocxDocument()
    doc.core_properties.title = title
    doc.add_heading(title, level=1)
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class _StaticSpanishHandler(BaseHTTPRequestHandler):
    """Servidor HTTP mínimo para validar el crawling real desde POST /api/crawl."""

    routes: dict[str, tuple[str, str]] = {}

    def do_GET(self) -> None:
        if self.path == "/robots.txt":
            body = b"User-agent: *\nAllow: /\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        payload = self.routes.get(self.path)
        if payload is None:
            self.send_error(404)
            return

        content_type, html = payload
        raw = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


@contextmanager
def _local_html_server(routes: dict[str, tuple[str, str]]):
    handler = type("RubricStaticHandler", (_StaticSpanishHandler,), {"routes": routes})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()


class _LocalApiClient:
    """Cliente HTTP sobre requests contra un servidor uvicorn efímero sin requerir httpx."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()

    def get(self, path: str, **kwargs):
        return self.session.get(f"{self.base_url}{path}", timeout=15, **kwargs)

    def post(self, path: str, **kwargs):
        return self.session.post(f"{self.base_url}{path}", timeout=30, **kwargs)

    def close(self) -> None:
        self.session.close()


@contextmanager
def _ephemeral_api_client():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        api_main.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base_url}/health", timeout=1).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(0.05)

    client = _LocalApiClient(base_url)
    try:
        yield client
    finally:
        client.close()
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def rubric_env():
    """Indexa documentos de control, entrega el cliente API y limpia todo al finalizar."""
    solr_url = _resolve_live_solr_url()
    if not solr_url:
        pytest.skip("Apache Solr no está disponible para las pruebas end-to-end.")

    prev_env = os.environ.get("SOLR_URL")
    prev_api_url = api_main.SOLR_URL
    os.environ["SOLR_URL"] = solr_url
    api_main.SOLR_URL = solr_url

    client = SolrSearchClient(base_url=solr_url)
    created_ids: set[str] = {doc["id"] for doc in CONTROLLED_DOCS}

    index_resp = client.index_documents(CONTROLLED_DOCS, commit=True)
    assert index_resp.get("responseHeader", {}).get("status") == 0

    requests.get(
        f"{solr_url}/suggest",
        params={
            "suggest": "true",
            "suggest.build": "true",
            "suggest.dictionary": "spanishSuggester",
            "suggest.q": "neuro",
            "wt": "json",
        },
        timeout=5,
    )

    with _ephemeral_api_client() as api_client:
        try:
            yield {
                "solr_url": solr_url,
                "solr_client": client,
                "api_client": api_client,
                "created_ids": created_ids,
            }
        finally:
            deletes: list[str] = sorted(created_ids)
            if deletes:
                requests.post(
                    f"{solr_url}/update?commit=true",
                    json={"delete": deletes},
                    timeout=10,
                )
            requests.post(
                f"{solr_url}/update?commit=true",
                json={"delete": {"query": "rubricacrawluniq OR rubricapdfuniq OR rubricadocxuniq"}},
                timeout=10,
            )
            api_main.SOLR_URL = prev_api_url
            if prev_env is None:
                os.environ.pop("SOLR_URL", None)
            else:
                os.environ["SOLR_URL"] = prev_env


def test_01_crawling_html_end_to_end(rubric_env):
    """Punto 1: Crawling HTML limpio desde URL semilla e indexación en Solr."""
    routes = {
        "/": (
            "text/html",
            """<!doctype html>
            <html lang="es">
              <head><title>Portal Rubrica Ciencia</title></head>
              <body>
                <nav>MENU_RUIDO_IGNORAR</nav>
                <script>console.log("SCRIPT_RUIDO_IGNORAR");</script>
                <main>
                  <p>Investigación abierta rubricacrawluniq sobre recuperación de información
                  en español, procesamiento del lenguaje natural y bibliotecas digitales
                  universitarias para evaluación académica continua mediante modelos de
                  relevancia ponderada e indexación documental en Apache Solr.</p>
                  <a href="/energia">Ver artículo de energía</a>
                </main>
              </body>
            </html>""",
        ),
        "/energia": (
            "text/html",
            """<!doctype html>
            <html lang="es">
              <head><title>Energía Renovable en México</title></head>
              <body>
                <article>
                  <p>La transición energética rubricacrawluniq combina generación solar
                  distribuida, almacenamiento inteligente y redes eléctricas resilientes en
                  comunidades científicas e industriales del país, impulsando proyectos de
                  innovación tecnológica sostenible y monitoreo ambiental continuo.</p>
                </article>
              </body>
            </html>""",
        ),
    }

    with _local_html_server(routes) as base_url:
        resp = rubric_env["api_client"].post(
            "/api/crawl",
            json={"seed_url": f"{base_url}/", "max_pages": 2, "max_depth": 1},
        )

    assert resp.status_code == 200
    body = resp.json()

    assert body["status"] == "ok"
    assert body["pages_crawled"] == 2
    assert body["documents_indexed"] == 2
    assert body["documents_discarded"] == 0

    search_resp = rubric_env["api_client"].get(
        "/api/search",
        params={"q": "rubricacrawluniq", "mode": "weighted", "rows": 5},
    )
    assert search_resp.status_code == 200
    data = search_resp.json()
    rubric_env["created_ids"].update(item["id"] for item in data["results"])
    assert data["total"] >= 2
    combined_snippets = " ".join(item["snippet"] for item in data["results"])
    assert "MENU_RUIDO_IGNORAR" not in combined_snippets
    assert "SCRIPT_RUIDO_IGNORAR" not in combined_snippets


def test_02_preprocesamiento_texto_espanol(rubric_env):
    """Punto 2: Tokenización, acentos, stopwords y lematización en español."""
    resp = requests.get(
        f"{rubric_env['solr_url']}/analysis/field",
        params={
            "analysis.fieldtype": "text_es",
            "analysis.fieldvalue": "Los automóviles eléctricos investigan la energía",
            "wt": "json",
        },
        timeout=5,
    )
    assert resp.status_code == 200
    tokens = [
        tok["text"]
        for tok in resp.json()["analysis"]["field_types"]["text_es"]["index"][-1]
    ]
    assert "los" not in tokens
    assert "la" not in tokens
    assert "energi" in tokens
    assert "automovil" in tokens or "vehicul" in tokens

    tri_resp = requests.get(
        f"{rubric_env['solr_url']}/analysis/field",
        params={
            "analysis.fieldtype": "text_es_trigram",
            "analysis.fieldvalue": "neurociencia",
            "wt": "json",
        },
        timeout=5,
    )
    assert tri_resp.status_code == 200
    trigrams = [
        tok["text"]
        for tok in tri_resp.json()["analysis"]["field_types"]["text_es_trigram"]["index"][-1]
    ]
    assert "neu" in trigrams


def test_03_busqueda_booleana(rubric_env):
    """Punto 3: Operadores booleanos AND, OR, NOT, paréntesis y tolerancia a sintaxis."""
    api = rubric_env["api_client"]

    res_and = api.get("/api/search", params={"q": f"{UNIQUE_TAG} AND astronomia", "mode": "boolean"})
    assert res_and.status_code == 200
    ids_and = {item["id"] for item in res_and.json()["results"]}
    assert "rubrica-doc-title" in ids_and
    assert "rubrica-doc-sinonimo" not in ids_and

    res_or = api.get("/api/search", params={"q": "astronomia OR hidraulica", "mode": "boolean"})
    assert res_or.status_code == 200
    ids_or = {item["id"] for item in res_or.json()["results"]}
    assert {"rubrica-doc-title", "rubrica-doc-content"}.issubset(ids_or)

    res_not = api.get("/api/search", params={"q": f"{UNIQUE_TAG} AND astronomia NOT robotica", "mode": "boolean"})
    assert res_not.status_code == 200
    ids_not = {item["id"] for item in res_not.json()["results"]}
    assert "rubrica-doc-title" in ids_not
    assert "rubrica-doc-content" not in ids_not

    res_group = api.get(
        "/api/search",
        params={"q": "(astronomia OR hidraulica) AND robotica", "mode": "boolean"},
    )
    assert res_group.status_code == 200
    ids_group = {item["id"] for item in res_group.json()["results"]}
    assert "rubrica-doc-content" in ids_group
    assert "rubrica-doc-title" not in ids_group

    res_bad = api.get("/api/search", params={"q": "((astronomia AND robotica", "mode": "boolean"})
    assert res_bad.status_code == 200


def test_04_relevancia_ponderada(rubric_env):
    """Punto 4: Ponderación eDisMax dando mayor score cuando coincide en title que en content."""
    resp = rubric_env["api_client"].get(
        "/api/search",
        params={"q": "neurociencia cuantica", "mode": "weighted", "rows": 10},
    )
    assert resp.status_code == 200
    scores = {item["id"]: item["score"] for item in resp.json()["results"]}
    assert "rubrica-doc-title" in scores and "rubrica-doc-content" in scores
    assert scores["rubrica-doc-title"] > scores["rubrica-doc-content"] > 0


def test_05_sugerencias_llenado(rubric_env):
    """Punto 5: Autocompletado en tiempo real (/api/suggest)."""
    resp = rubric_env["api_client"].get("/api/suggest", params={"prefix": "neuro", "limit": 8})
    assert resp.status_code == 200
    suggestions = resp.json()["suggestions"]
    assert len(suggestions) > 0
    assert any("neurociencia" in s.lower() for s in suggestions)


def test_06_sugerencias_correccion(rubric_env):
    """Punto 6: Corrección ortográfica automática (did_you_mean)."""
    api = rubric_env["api_client"]
    resp = api.get("/api/search", params={"q": "neurosiencia", "mode": "weighted"})
    assert resp.status_code == 200
    suggestion = resp.json()["did_you_mean"]
    assert suggestion is not None
    assert suggestion.lower().startswith("neurocien")

    corrected = api.get("/api/search", params={"q": suggestion, "mode": "weighted"})
    assert corrected.status_code == 200
    assert corrected.json()["total"] >= 1


def test_07_busqueda_facetada(rubric_env):
    """Punto 7: Facetas dinámicas y filtrado combinado fq."""
    api = rubric_env["api_client"]

    base = api.get("/api/search", params={"q": UNIQUE_TAG, "mode": "weighted"}).json()
    domains = {f["value"]: f["count"] for f in base["facets"]["domain_s"]}
    categories = {f["value"]: f["count"] for f in base["facets"]["category_s"]}
    doc_types = {f["value"]: f["count"] for f in base["facets"]["doc_type_s"]}

    assert domains.get("ejemplo-rubrica.edu", 0) >= 1
    assert categories.get("Astronomía", 0) >= 1
    assert doc_types.get("html", 0) >= 3

    filtered = api.get(
        "/api/search",
        params={"q": UNIQUE_TAG, "mode": "weighted", "fq": ["category_s:Astronomía"]},
    ).json()
    assert filtered["total"] >= 1
    assert all(item["category_s"] == "Astronomía" for item in filtered["results"])
    filtered_cats = {f["value"] for f in filtered["facets"]["category_s"]}
    assert "Astronomía" in filtered_cats


def test_08_resultados_con_snippets(rubric_env):
    """Punto 8: Snippets contextuales con términos resaltados mediante <mark>."""
    resp = rubric_env["api_client"].get(
        "/api/search",
        params={"q": "neurociencia", "mode": "weighted"},
    )
    assert resp.status_code == 200
    snippets = [item["snippet"] for item in resp.json()["results"]]
    assert any("<mark>" in snippet and "</mark>" in snippet for snippet in snippets)


def test_09_expansion_semantica_sinonimos(rubric_env):
    """Punto 9: Expansión semántica en español usando config/sinonimos.txt."""
    resp = rubric_env["api_client"].get(
        "/api/search",
        params={"q": "coche AND rubricasinonimovelo", "mode": "boolean"},
    )
    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()["results"]}
    assert "rubrica-doc-sinonimo" in ids


def test_10_extra_importacion_pdf_docx(rubric_env):
    """Extra 1 (+2 pts): Importación de documentos PDF y DOCX mediante POST /api/import."""
    api = rubric_env["api_client"]

    pdf_bytes = _build_pdf_bytes(
        "Informe PDF Rubrica Español",
        [
            "Documento PDF rubricapdfuniq sobre indexación documental en español.",
            "Incluye análisis morfológico y recuperación eficiente en Apache Solr.",
        ],
    )
    docx_bytes = _build_docx_bytes(
        "Memoria DOCX Rubrica Español",
        [
            "Documento DOCX rubricadocxuniq redactado en español para pruebas de facetas.",
            "Valida la extracción de párrafos y la integración con el índice principal.",
        ],
    )

    resp_pdf = api.post(
        "/api/import",
        json={
            "filename": "rubrica_prueba.pdf",
            "content_base64": base64.b64encode(pdf_bytes).decode("ascii"),
            "category": "Académico",
        },
    )
    assert resp_pdf.status_code == 200
    pdf_data = resp_pdf.json()
    rubric_env["created_ids"].add(pdf_data["id"])
    assert pdf_data["doc_type_s"] == "pdf"
    assert pdf_data["status"] == "ok"

    resp_docx = api.post(
        "/api/import",
        json={
            "filename": "rubrica_prueba.docx",
            "content_base64": base64.b64encode(docx_bytes).decode("ascii"),
            "category": "Académico",
        },
    )
    assert resp_docx.status_code == 200
    docx_data = resp_docx.json()
    rubric_env["created_ids"].add(docx_data["id"])
    assert docx_data["doc_type_s"] == "docx"
    assert docx_data["status"] == "ok"

    search_pdf = api.get(
        "/api/search",
        params={"q": "rubricapdfuniq", "fq": ["doc_type_s:pdf"]},
    )
    assert search_pdf.status_code == 200
    assert any(item["id"] == pdf_data["id"] for item in search_pdf.json()["results"])

    search_docx = api.get(
        "/api/search",
        params={"q": "rubricadocxuniq", "fq": ["doc_type_s:docx"]},
    )
    assert search_docx.status_code == 200
    assert any(item["id"] == docx_data["id"] for item in search_docx.json()["results"])


def test_11_extra_exportacion_xml(rubric_env):
    """Extra 2 (+2 pts): Servicio web XML completo, descarga selectiva por IDs y validación."""
    api = rubric_env["api_client"]

    full_resp = api.get("/api/search/xml", params={"q": UNIQUE_TAG, "rows": 10})
    assert full_resp.status_code == 200
    assert "application/xml" in full_resp.headers["content-type"]

    full_root = ET.fromstring(full_resp.content)
    assert int(full_root.findtext(".//total") or "0") >= 3
    assert full_root.find(".//facets") is not None
    assert len(full_root.findall(".//document")) >= 3

    sel_resp = api.get(
        "/api/search/xml",
        params=[
            ("q", UNIQUE_TAG),
            ("ids", "rubrica-doc-title"),
            ("ids", "rubrica-doc-sinonimo"),
            ("download", "true"),
        ],
    )
    assert sel_resp.status_code == 200
    assert sel_resp.headers.get("content-disposition") == 'attachment; filename="resultados_busqueda.xml"'
    sel_root = ET.fromstring(sel_resp.content)
    sel_ids = {doc.attrib.get("id") for doc in sel_root.findall(".//document")}
    assert sel_ids == {"rubrica-doc-title", "rubrica-doc-sinonimo"}

    bad_resp = api.get("/api/search/xml", params={"q": UNIQUE_TAG, "ids": ""})
    assert bad_resp.status_code == 400
