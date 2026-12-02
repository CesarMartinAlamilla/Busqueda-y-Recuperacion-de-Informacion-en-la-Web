# Busqueda-y-Recuperacion-de-Informacion-en-la-Web
Proyecto de materia optativa

## Equipo: **Los más WEB**

Integrantes:
  - **Martín Alamilla Cesar Adrian** -  [LinkedIn](https://www.linkedin.com/in/cesar-m-alamilla/) | [Github](https://github.com/CesarMartinAlamilla)
  - **Hernandez Sanchez Yovani Gabriel** - [LinkedIn](https://www.linkedin.com/in/yovanigabrielhernandezsanchez/) | [Github](https://github.com/YovaniHernandez)
  - **Salazar Bastarrachea Gael Francisco** - [LinkedIn](https://www.linkedin.com/in/gael-salazar-bastarrachea/) | [GitHub](https://github.com/Shadowboss1214)

<div style="display:flex; justify-content:center; gap:20px;">
    <img src="https://github.com/user-attachments/assets/ce3bd324-4cb5-41e9-9444-ed15a78a8d0c" alt= "Cesar Adrian" width = "250" />
    <img src="https://github.com/user-attachments/assets/8ce0ed1e-405d-45a4-89b3-3e8f1e0522ed" alt="Hernandez Yovani" width="300" />
    <img src="https://github.com/user-attachments/assets/9f3dc245-b0f9-4123-a078-c30e898df8d4" alt="Salazar Gael" width="250" />
</div>


<img width="1844" height="791" alt="image" src="https://github.com/user-attachments/assets/4352a3cd-ccac-4b28-90ec-282392e4d39c" />
<img width="1877" height="853" alt="image" src="https://github.com/user-attachments/assets/c5a6f1aa-a8ab-47ae-9a09-b6a6ea30968d" />

---

## Descripción general

**Huss Huss** es un sistema de búsqueda y recuperación de información en español construido sobre **Apache Solr 10**, **FastAPI** y un módulo de ingesta en **Python 3.11**, orquestado con Docker Compose. Permite indexar páginas web HTML mediante rastreo BFS y documentos locales en formato PDF o DOCX, consultar el corpus en modo de relevancia ponderada o booleana, filtrar mediante facetas dinámicas y exportar los resultados en XML UTF-8.

---

## Arquitectura

El sistema sigue una arquitectura modular en capas desacopladas (documentada en [docs/adr.md](docs/adr.md)), ejecutada dentro de una red interna de Docker (`solr_net`) con dos servicios principales:

```mermaid
flowchart TB
    U["Usuario / Navegador o Cliente HTTP"] --> UI["Interfaz Web (api/templates/index.html)"]
    U --> API["API REST FastAPI (api/main.py :8000)"]
    UI --> API

    API --> SE["Motor de Búsqueda (search_engine/)"]
    API --> CR["Ingesta y Crawling (crawler/)"]

    subgraph SE_MOD["search_engine/"]
        QB["QueryBuilder: sanitización eDisMax y booleana"]
        SC["SolrSearchClient: /select, /suggest, /spell"]
        XE["XMLExporter: serialización XML UTF-8"]
    end

    subgraph CR_MOD["crawler/"]
        SP["WebSpider: rastreo BFS y robots.txt"]
        PA["Parser: limpieza DOM y filtro de idioma español"]
        IM["Importers: extracción de texto PDF/DOCX"]
        IX["SolrIndexer: validación, SHA-256 y lotes (/update)"]
    end

    SE --> SE_MOD
    CR --> CR_MOD

    SC --> SOLR["Apache Solr 10 (solr-ri :8983 / core buscador_es)"]
    IX --> SOLR
    CFG["config/ (esquema, sinónimos, stopwords, overlay)"] -. aprovisiona .-> SOLR
```

### Componentes principales

1. **Capa de Presentación (`Sistema_busqueda_recuperacion/api/templates/index.html`)**
   - Interfaz web en español con soporte para modo claro y oscuro persistido en `localStorage`.
   - Selector de modo de búsqueda (**Relevancia ponderada** y **Booleano**), sugerencias de autocompletado en vivo, banner de corrección ortográfica (`¿Quisiste decir ...?`), cajón desplegable de facetas (`Refinar`), exportación XML completa o por selección individual y modales para lanzar rastreo web e importar archivos `.pdf` / `.docx`.

2. **Capa de API REST (`Sistema_busqueda_recuperacion/api/`)**
   - `main.py`: expone los endpoints HTTP sobre FastAPI y sirve la interfaz HTML en `/`.
   - `schemas.py`: define los contratos de entrada y salida validados con Pydantic.
   - `mocks.py`: contiene datos y lógica simulada en memoria utilizada durante el desarrollo inicial de los contratos REST.

3. **Motor de Búsqueda y NLP (`Sistema_busqueda_recuperacion/search_engine/` y `config/`)**
   - `query_builder.py`: sanitiza consultas libres para `eDisMax` (balanceo de comillas y limpieza de caracteres conflictivos) y normaliza consultas booleanas (`AND`, `OR`, `NOT`, paréntesis balanceados, limpieza de operadores colgantes y prefijo `*:*` ante consultas puramente negativas).
   - `client.py`: implementa `SolrSearchClient` contra el core `buscador_es` con relevancia ponderada (`qf=title^3.5 category_s^2.0 content^1.0`, `pf=title^5.0 content^2.0`), snippets resaltados (`<mark>...</mark>`, `hl.fragsize=180`, hasta 3 fragmentos), facetas dinámicas, autocompletado por `/suggest` y corrección ortográfica automática por `/spell` cuando la búsqueda retorna 0 o 1 resultado.
   - `xml_exporter.py`: transforma respuestas del buscador en XML UTF-8 bien formado (`XMLExporter`).

4. **Capa de Ingesta (`Sistema_busqueda_recuperacion/crawler/`)**
   - `spider.py`: rastreador BFS (`WebSpider`) con límite de páginas y profundidad, espera configurable entre peticiones, control de dominio, soporte de codificación y verificación de `robots.txt`.
   - `parser.py`: limpia el árbol HTML con BeautifulSoup (`lxml`), descarta elementos de ruido (`nav`, `footer`, `header`, `script`, `style`, `aside`, formularios y banners), prioriza `<main>` o `<article>`, normaliza fechas a UTC ISO-8601 y valida que el contenido esté en español y supere la longitud mínima (`is_spanish_content`).
   - `importers.py`: extrae texto, encabezados, tablas y metadatos de archivos `.pdf` (`pypdf`) y `.docx` (`python-docx`) tanto desde disco/CLI como desde bytes en Base64 vía API (`/api/import`).
   - `indexer.py` y `pipeline.py`: validan los campos obligatorios, generan un `id` determinista mediante SHA-256 sobre la URL normalizada, envían lotes de 25 documentos a `/update?commit=true` y reconstruyen el índice de `/suggest`.

5. **Infraestructura (`Sistema_busqueda_recuperacion/docker-compose.yml` y `Dockerfile`)**
   - `solr`: imagen oficial `solr:10.0.0` (contenedor `solr-ri`), expone el puerto `8983`, monta el volumen persistente `solr_data` y copia los archivos de `config/` al core `buscador_es` al arrancar.
   - `web`: imagen `python:3.11-slim` (contenedor `buscador-web`), expone el puerto `8000`, ejecuta `uvicorn api.main:app` y espera a que el `healthcheck` de `solr` esté saludable usando `SOLR_URL=http://solr:8983/solr/buscador_es`.

### Esquema del índice (`buscador_es`) y análisis en español

Todos los documentos indexados (HTML, PDF y DOCX) siguen el mismo contrato de campos configurado en `config/managed-schema.xml` y `config/configoverlay.json`:

| Campo | Tipo en Solr | Función en el sistema |
| :--- | :--- | :--- |
| `id` | `string` (uniqueKey) | Hash SHA-256 de la URL canónica (o URI de carga). |
| `title` | `text_es` | Título del documento; mayor peso en relevancia (`^3.5`) y soporte de snippets (`termVectors`). |
| `content` | `text_es` | Texto limpio en español del cuerpo del documento (`^1.0`), indexado con posiciones/offsets para resaltado. |
| `url` | `string` | URL o URI origen del documento. |
| `domain_s` | `string` (`docValues`) | Dominio de origen (o `local` para archivos subidos); usado como faceta. |
| `category_s` | `string` (`docValues`) | Categoría asignada (`Tecnología`, `Ciencia`, `Académico`, etc.); peso `^2.0` y faceta. |
| `doc_type_s` | `string` (`docValues`) | Tipo de documento (`html`, `pdf`, `docx`); usado como faceta. |
| `published_at_dt` | `pdate` | Fecha de publicación normalizada en UTC (`YYYY-MM-DDTHH:MM:SSZ`). |
| `suggest_text` | `text_es_trigram` | Campo multivaluado alimentado desde `title` y `category_s` para autocompletado. |
| `_text_` | `text_es` | Campo por defecto alimentado desde `title` y `content`, usado también por el corrector ortográfico. |

El analizador **`text_es`** ejecuta:
1. `StandardTokenizerFactory` (tokenización).
2. `LowerCaseFilterFactory` (minúsculas).
3. `ASCIIFoldingFilterFactory` (normalización de tildes y diacríticos).
4. `StopFilterFactory` usando `config/stopwords_es.txt`.
5. `SynonymGraphFilterFactory` usando `config/sinonimos.txt` en tiempo de consulta (`expand="true"`).
6. `SnowballPorterFilterFactory` para lematización (`language="Spanish"`).

Para autocompletado, **`text_es_trigram`** aplica `EdgeNGramFilterFactory` (`minGramSize="3"`, `maxGramSize="15"`) y alimenta el componente `spanishSuggester` (`AnalyzingInfixLookupFactory`) en `/suggest`. La corrección ortográfica utiliza `DirectSolrSpellChecker` en `/spell`.

---

## Estructura de carpetas

```text
Proyecto_final/
├── README.md                                        # Documentación principal del proyecto
├── docs/
│   ├── adr.md                                       # Registro de decisiones arquitectónicas (ADR-0001)
│   ├── Proyecto                                     # Especificación y rúbrica de evaluación del proyecto
│   └── CronogramadeDesarrolloSistemadeBúsquedayRecuperación.pdf
└── Sistema_busqueda_recuperacion/
    ├── Dockerfile                                   # Imagen Python 3.11 para la API y módulos de ingesta
    ├── docker-compose.yml                           # Orquestación de Apache Solr 10 y servicio web FastAPI
    ├── requirements.txt                             # Dependencias Python (FastAPI, Uvicorn, BS4, pypdf, etc.)
    ├── api/
    │   ├── __init__.py
    │   ├── main.py                                  # Endpoints REST y servidor de plantilla HTML
    │   ├── mocks.py                                 # Implementación simulada en memoria para pruebas tempranas
    │   ├── schemas.py                               # Modelos Pydantic de petición y respuesta
    │   └── templates/
    │       └── index.html                           # Interfaz web interactiva de búsqueda ("Huss Huss")
    ├── config/
    │   ├── configoverlay.json                       # Handlers (/select, /suggest, /spell) y componentes Solr
    │   ├── managed-schema.xml                       # Esquema oficial del core buscador_es
    │   ├── sinonimos.txt                            # Diccionario semántico de sinónimos en español
    │   ├── solrconfig.xml                           # Configuración base del core Solr 10
    │   └── stopwords_es.txt                         # Lista de palabras vacías en español
    ├── crawler/
    │   ├── __init__.py
    │   ├── importers.py                             # Importador y CLI para documentos PDF y DOCX
    │   ├── indexer.py                               # Indexación por lotes en Solr y generación de ID SHA-256
    │   ├── parser.py                                # Limpieza DOM, extracción de fechas y detector de español
    │   ├── pipeline.py                              # Orquestador CLI/programático (WebSpider + SolrIndexer)
    │   └── spider.py                                # Rastreador HTML BFS con soporte de robots.txt
    ├── scripts/
    │   ├── setup_solr.py                            # Aprovisionamiento programático del esquema y handlers Solr
    │   ├── verificar_fase1.py                       # Validación de esquema, analizador español, suggest y spell
    │   └── verificar_fase2_search.py                # Validación del cliente de búsqueda, booleanos, facetas y XML
    ├── search_engine/
    │   ├── __init__.py
    │   ├── client.py                                # Cliente SolrSearchClient (eDisMax, boolean, facetas, hl, spell)
    │   ├── query_builder.py                         # Sanitizador y constructor de consultas libres y booleanas
    │   └── xml_exporter.py                          # Serializador de resultados de búsqueda a XML UTF-8
    └── tests/
        ├── test_completo.py                         # Suite E2E contra Solr y FastAPI (9 requisitos + 2 extras)
        ├── test_crawler_importers.py                # Pruebas unitarias de importación PDF/DOCX y endpoints de ingesta
        ├── test_crawler_indexer.py                  # Pruebas unitarias de SolrIndexer y run_crawl_pipeline
        └── test_crawler_parser.py                   # Pruebas unitarias de limpieza HTML, fechas e idioma español
```

---

## Ejecución

### Requisitos previos

- **Docker** y **Docker Compose** (v2).
- Opcional para ejecución local fuera de contenedores: **Python 3.11+**.

### 1. Levantar los servicios con Docker Compose

Desde la carpeta `Sistema_busqueda_recuperacion/`:

```bash
cd Sistema_busqueda_recuperacion
docker compose up -d --build
```

Al iniciar:
1. El servicio `solr` (`solr:10.0.0`, contenedor `solr-ri`) precrea el core `buscador_es` y copia automáticamente los archivos de `config/` (`managed-schema.xml`, `solrconfig.xml`, `configoverlay.json`, `sinonimos.txt`, `stopwords_es.txt`) dentro del contenedor.
2. Cuando el `healthcheck` de Solr responde `OK`, arranca el servicio `web` (`buscador-web`) en el puerto `8000`.

Accesos disponibles:
- **Interfaz web:** `http://localhost:8000`
- **Documentación interactiva OpenAPI (Swagger):** `http://localhost:8000/docs`
- **Estado de salud API y Solr:** `http://localhost:8000/health`
- **Panel administrativo de Apache Solr:** `http://localhost:8983/solr/#/buscador_es`

### 2. Aprovisionamiento programático de Solr (opcional)

Como `docker-compose.yml` ya monta y copia los archivos exportados de `config/`, el core inicia configurado. Si necesitas reaplicar el esquema y los manejadores mediante la API de Solr:

```bash
docker compose exec web python scripts/setup_solr.py http://solr:8983/solr/buscador_es
```

### 3. Poblar el índice desde la línea de comandos

Puedes indexar documentos iniciales usando el catálogo multicategoría en español incluido en `crawler/pipeline.py` (9 semillas en categorías como `Tecnología`, `Ciencia`, `Noticias`, `Académico` y `Educación`):

```bash
docker compose exec web python -m crawler.pipeline --use-default-seeds --per-seed-pages 10 --max-depth 1
```

O rastrear una o varias URLs semilla específicas:

```bash
docker compose exec web python -m crawler.pipeline \
  --seed https://es.wikipedia.org/wiki/Inteligencia_artificial \
  --max-pages 20 \
  --max-depth 2 \
  --category Tecnología
```

También puedes importar archivos o carpetas locales `.pdf` y `.docx` (si los archivos están dentro de `Sistema_busqueda_recuperacion/`, son visibles en `/app` dentro del contenedor `web`):

```bash
docker compose exec web python -m crawler.importers ./ruta/a/documentos --category Académico
```

> Usa `--dry-run` en `crawler.importers` para validar extracción e idioma español sin escribir en Solr.

### 4. Ejecutar pruebas y scripts de verificación

Ejecutar toda la suite de `pytest` (unitarias y end-to-end contra Solr activo):

```bash
docker compose exec web pytest -v
```

Ejecutar los scripts de verificación por fase:

```bash
docker compose exec web python scripts/verificar_fase1.py
docker compose exec web python scripts/verificar_fase2_search.py
```

### 5. Detener los servicios

```bash
# Detener contenedores manteniendo los documentos indexados en el volumen solr_data
docker compose down

# Detener contenedores y borrar el volumen del índice
docker compose down -v
```

### Ejecución local de la API sin contenedor `web` (opcional)

Si prefieres correr FastAPI directamente en tu máquina manteniendo Solr en Docker:

```bash
cd Sistema_busqueda_recuperacion
pip install -r requirements.txt
SOLR_URL=http://localhost:8983/solr/buscador_es uvicorn api.main:app --reload --port 8000
```

---

## Cómo usarlo

### Uso desde la interfaz web (`http://localhost:8000`)

1. **Verificar estado y tema visual**
   - En la barra superior derecha, el indicador muestra `Solr` en verde cuando `/health` confirma conexión activa con `buscador_es`.
   - El botón con ícono de luna/sol alterna entre modo claro y modo oscuro.
   - Al hacer clic en el logotipo **BR / Huss Huss**, la vista vuelve al estado inicial y limpia la búsqueda actual.

2. **Agregar contenido desde la interfaz**
   - **Rastrear web:** Haz clic en `Rastrear web` en la cabecera, introduce una URL semilla en español, define `Máx. páginas` (1 a 50 en el diálogo) y `Profundidad BFS` (0 a 3), y pulsa `Iniciar rastreo hacia Solr`.
   - **Importar PDF o DOCX:** Haz clic en el botón de subida (`Importar`) junto a `Refinar`, selecciona un archivo `.pdf` o `.docx` en español, asigna una categoría (por defecto `Académico`) y opcionalmente un título, y pulsa `Subir e indexar en Solr`.

3. **Buscar y consultar resultados**
   - **Autocompletado:** Al escribir al menos 2 caracteres en el campo de búsqueda se despliegan sugerencias desde `/api/suggest`, navegables con las flechas del teclado (`↑`, `↓`), `Enter` y `Esc`.
   - **Modo Relevancia ponderada:** Es el modo por defecto. Aplica análisis en español (insensible a tildes y mayúsculas, sin stopwords, con lematización) y expansión de sinónimos (`config/sinonimos.txt`, por ejemplo buscar `coche` recupera documentos que mencionan `automóvil` o `vehículo`). Prioriza coincidencias en título sobre categoría y contenido, mostrando el puntaje (`Score`) en cada tarjeta.
   - **Modo Booleano:** Cambia el selector a `Booleano` para usar operadores `AND`, `OR`, `NOT` y paréntesis `( )`, por ejemplo:
     - `(inteligencia OR robotica) AND astronomia`
     - `energia NOT nuclear`
   - **Corrección ortográfica:** Ante consultas con errores tipográficos y baja o nula coincidencia, aparece el aviso `¿Quisiste decir ...?` con un botón para ejecutar la consulta sugerida.
   - **Snippets:** Cada resultado resalta los términos coincidentes con `<mark>` e indica dominio, tipo de archivo (`HTML`, `PDF`, `DOCX`) y categoría.

4. **Refinar por facetas**
   - Haz clic en `Refinar` para abrir las columnas de **Dominio**, **Categoría** y **Tipo de documento**.
   - Seleccionar uno o varios valores aplica filtros combinados (`fq`), muestra chips activos arriba de los resultados y actualiza tanto los documentos como los conteos facetados.

5. **Exportar resultados en XML**
   - **Ver XML:** Abre en una nueva pestaña el XML completo de la búsqueda actual (`/api/search/xml`).
   - **Descargar XML:** Activa las casillas de selección en las tarjetas de resultados para marcar documentos específicos (o usar `Seleccionar todos`) y descargar el archivo `resultados_busqueda.xml`.

### Uso desde la API REST

Todos los endpoints están documentados interactivamente en `http://localhost:8000/docs`.

| Método y ruta | Descripción | Parámetros principales |
| :--- | :--- | :--- |
| `GET /` | Devuelve la interfaz web HTML. | Ninguno |
| `GET /health` | Verifica estado de la API y ping al core Solr. | Ninguno |
| `GET /api/search` | Búsqueda en JSON con facetas, snippets y `did_you_mean`. | `q` (requerido), `mode` (`weighted` \| `boolean`), `fq` (repetible `campo:valor`), `rows` (1-100), `start` (>=0) |
| `GET /api/search/xml` | Exporta resultados de búsqueda en XML UTF-8. | Mismos parámetros de `/api/search`, más `ids` (repetible) y `download` (`true` \| `false`) |
| `GET /api/suggest` | Sugerencias de autocompletado desde `spanishSuggester`. | `prefix` (requerido), `limit` (1-20, default `10`) |
| `POST /api/crawl` | Ejecuta rastreo HTML BFS e indexa lotes en Solr. | JSON: `seed_url`, `max_pages` (1-200), `max_depth` (0-5) |
| `POST /api/import` | Decodifica Base64 de un PDF/DOCX y lo indexa en Solr. | JSON: `filename`, `content_base64`, `category`, `title`, `source_url`, `domain` |
| `GET /api/corpus` | Inspecciona documentos almacenados y facetas reales en Solr. | `q` (default `*:*`), `doc_type` (`html`\|`pdf`\|`docx`), `category`, `rows` (1-100) |

#### Ejemplos rápidos con `curl`

Búsqueda ponderada filtrada por faceta:

```bash
curl "http://localhost:8000/api/search?q=inteligencia+artificial&mode=weighted&fq=doc_type_s:html&rows=5"
```

Búsqueda booleana y exportación a archivo XML:

```bash
curl -o resultados.xml "http://localhost:8000/api/search/xml?q=(energia+OR+solar)+NOT+carbon&mode=boolean&download=true"
```

Lanzar rastreo web vía API:

```bash
curl -X POST "http://localhost:8000/api/crawl" \
  -H "Content-Type: application/json" \
  -d '{"seed_url":"https://es.wikipedia.org/wiki/Recuperaci%C3%B3n_de_informaci%C3%B3n","max_pages":10,"max_depth":1}'
```

Consultar sugerencias de autocompletado:

```bash
curl "http://localhost:8000/api/suggest?prefix=intel&limit=5"
```
