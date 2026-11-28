"""Pruebas unitarias para limpieza, normalización de fechas, filtro de longitud y catálogo de semillas."""

from unittest.mock import MagicMock

import requests

from crawler.indexer import SolrIndexer
from crawler.parser import _normalize_whitespace, _parse_iso_datetime, is_spanish_content, parse_html
from crawler.pipeline import DEFAULT_SEED_CATALOG, run_catalog_crawl
from crawler.spider import CrawlResult


def test_normalize_whitespace_cleans_special_characters_and_unicode():
    raw = "Café\u200b con\xad leche \ufeff •  información\u00a0 útil  ,  en español  ! "
    cleaned = _normalize_whitespace(raw)
    assert cleaned == "Café con leche información útil, en español!"


def test_parse_iso_datetime_normalizes_multiple_date_formats_to_utc():
    assert _parse_iso_datetime("2026-11-28T15:30:00-06:00") == "2026-11-28T21:30:00Z"
    assert _parse_iso_datetime("28/11/2026") == "2026-11-28T00:00:00Z"
    assert _parse_iso_datetime("28-11-2026 10:15:00") == "2026-11-28T10:15:00Z"
    assert _parse_iso_datetime("Fri, 20 Nov 2026 14:30:00 GMT") == "2026-11-20T14:30:00Z"
    assert _parse_iso_datetime("28 de noviembre de 2026") == "2026-11-28T00:00:00Z"
    assert _parse_iso_datetime("fecha-invalida") is None


def test_is_spanish_content_rejects_short_pages_and_navigation_menus():
    menu_text = "Inicio Noticias Ciencia Tecnología Contacto Mapa Ayuda"
    assert not is_spanish_content("<html lang='es'></html>", menu_text, min_length=200)
    assert not is_spanish_content("<html lang='es'></html>", "Inicio de la web y el menú", min_length=10, min_words=12)

    valid_html = """
    <html lang="es">
      <head>
        <title>Ciencia en Español</title>
        <meta name="pubdate" content="28/11/2026" />
      </head>
      <body>
        <nav>Inicio | Ciencia | Contacto</nav>
        <main>
          <p>La investigación científica en América Latina impulsa proyectos sobre energías
          limpias, recuperación de información y preservación de ecosistemas estratégicos
          mediante colaboración universitaria abierta.</p>
        </main>
      </body>
    </html>
    """
    doc = parse_html(valid_html, "https://ciencia.ejemplo.mx/nota-1", category="Ciencia")
    assert doc["published_at_dt"] == "2026-11-28T00:00:00Z"
    assert "Inicio" not in doc["content"]
    assert is_spanish_content(valid_html, doc["content"], min_length=150)


def test_parse_html_handles_xhtml_xml_declaration_without_warnings():
    xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html lang="es"><head><title>Portal Educativo</title></head>'
        "<body><main><p>Contenido educativo oficial en español sobre ciencia, "
        "tecnología y programas académicos para estudiantes universitarios.</p></main></body></html>"
    )
    doc = parse_html(xhtml, "https://educacion.ejemplo.mx/inicio", category="Educación")
    assert doc["title"] == "Portal Educativo"
    assert doc["category_s"] == "Educación"
    assert "Portal" not in doc["content"]
    assert "Contenido educativo oficial en español" in doc["content"]


def test_run_catalog_crawl_assigns_categories_and_deduplicates():
    assert len(DEFAULT_SEED_CATALOG) >= 6
    assert len({cat for cat, _ in DEFAULT_SEED_CATALOG}) >= 4

    fake_spider = MagicMock()
    fake_spider.crawl.side_effect = [
        CrawlResult(
            seed_url="https://ciencia.unam.mx/",
            pages_crawled=2,
            documents=[
                {
                    "id": "https://ciencia.unam.mx/nota-1",
                    "title": "Nota de ciencia",
                    "content": "Contenido extenso en español sobre investigación científica y energías limpias.",
                    "url": "https://ciencia.unam.mx/nota-1",
                    "domain_s": "ciencia.unam.mx",
                    "category_s": "Ciencia",
                    "doc_type_s": "html",
                    "published_at_dt": "2026-11-28T00:00:00Z",
                }
            ],
        ),
        CrawlResult(
            seed_url="https://docs.python.org/es/3/tutorial/index.html",
            pages_crawled=2,
            documents=[
                {
                    "id": "https://docs.python.org/es/3/tutorial/index.html",
                    "title": "Tutorial de Python",
                    "content": "Documentación oficial en español sobre estructuras de datos y módulos en Python.",
                    "url": "https://docs.python.org/es/3/tutorial/index.html",
                    "domain_s": "docs.python.org",
                    "category_s": "Tecnología",
                    "doc_type_s": "html",
                    "published_at_dt": "2026-11-28T00:00:00Z",
                }
            ],
        ),
    ]

    session = MagicMock(spec=requests.Session)
    post_resp = MagicMock(spec=requests.Response)
    post_resp.status_code = 200
    post_resp.json.return_value = {"responseHeader": {"status": 0}}
    session.post.return_value = post_resp

    get_suggest = MagicMock(spec=requests.Response)
    get_suggest.status_code = 200
    get_suggest.json.return_value = {"responseHeader": {"status": 0}}

    get_count = MagicMock(spec=requests.Response)
    get_count.status_code = 200
    get_count.json.return_value = {"response": {"numFound": 80}}

    session.get.side_effect = [get_suggest, get_count]

    indexer = SolrIndexer(solr_url="http://solr:8983/solr/buscador_es", session=session)
    result = run_catalog_crawl(
        catalog=[
            ("Ciencia", "https://ciencia.unam.mx/"),
            ("Tecnología", "https://docs.python.org/es/3/tutorial/index.html"),
        ],
        per_seed_pages=5,
        max_depth=1,
        spider=fake_spider,
        indexer=indexer,
    )

    assert result.pages_crawled == 4
    assert result.documents_indexed == 2
    assert result.solr_total_count == 80
    sent_docs = session.post.call_args.kwargs["json"]
    assert {d["category_s"] for d in sent_docs} == {"Ciencia", "Tecnología"}
    assert {d["domain_s"] for d in sent_docs} == {"ciencia.unam.mx", "docs.python.org"}
