import os
import json
import httpx
from mcp.server import Server
from mcp.server.sse import SseServerTransport
from mcp.types import Tool, TextContent
from starlette.applications import Starlette
from starlette.routing import Route, Mount
from starlette.requests import Request
import uvicorn

OUTLINE_URL = os.environ["OUTLINE_URL"].rstrip("/")
OUTLINE_TOKEN = os.environ["OUTLINE_API_TOKEN"]

HEADERS = {
    "Authorization": f"Bearer {OUTLINE_TOKEN}",
    "Content-Type": "application/json",
    "Accept": "application/json",
}

app = Server("outline-mcp")


def outline_post(endpoint: str, payload: dict) -> dict:
    url = f"{OUTLINE_URL}/api/{endpoint}"
    with httpx.Client(timeout=15) as client:
        resp = client.post(url, headers=HEADERS, json=payload)
        resp.raise_for_status()
        return resp.json()


@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_documents",
            description=(
                "Busca documentos en Outline usando texto libre. "
                "Devuelve título, resumen y URL de cada resultado."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Texto a buscar en Outline",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Máximo de resultados (default: 10, max: 25)",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="read_document",
            description=(
                "Lee el contenido completo de un documento de Outline dado su ID o URL. "
                "Devuelve el texto en Markdown."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID del documento (UUID) o su URL completa de Outline",
                    },
                },
                "required": ["document_id"],
            },
        ),
        Tool(
            name="list_collections",
            description="Lista todas las colecciones (espacios) de Outline disponibles.",
            inputSchema={
                "type": "object",
                "properties": {},
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    if name == "search_documents":
        return await _search_documents(arguments)
    elif name == "read_document":
        return await _read_document(arguments)
    elif name == "list_collections":
        return await _list_collections()
    else:
        return [TextContent(type="text", text=f"Tool desconocida: {name}")]


async def _search_documents(args: dict) -> list[TextContent]:
    query = args["query"]
    limit = min(args.get("limit", 10), 25)

    try:
        data = outline_post("documents.search", {"query": query, "limit": limit})
        results = data.get("data", [])

        if not results:
            return [TextContent(type="text", text=f"No se encontraron documentos para: '{query}'")]

        lines = [f"**Resultados para '{query}'** ({len(results)} encontrados)\n"]
        for item in results:
            doc = item.get("document", {})
            title = doc.get("title", "Sin título")
            doc_id = doc.get("id", "")
            url = doc.get("url", "")
            full_url = f"{OUTLINE_URL}{url}" if url.startswith("/") else url
            context = item.get("context", "").strip().replace("\n", " ")
            summary = context[:200] + "..." if len(context) > 200 else context

            lines.append(f"### {title}")
            lines.append(f"- **ID**: `{doc_id}`")
            lines.append(f"- **URL**: {full_url}")
            if summary:
                lines.append(f"- **Extracto**: {summary}")
            lines.append("")

        return [TextContent(type="text", text="\n".join(lines))]

    except httpx.HTTPStatusError as e:
        return [TextContent(type="text", text=f"Error HTTP {e.response.status_code}: {e.response.text}")]
    except Exception as e:
        return [TextContent(type="text", text=f"Error al buscar: {str(e)}")]


async def _read_document(args: dict) -> list[TextContent]:
    doc_id = args["document_id"]

    # Si pasan una URL completa, extraemos el ID del final
    if doc_id.startswith("http"):
        # Las URLs de Outline terminan en /doc-titulo-<id>
        parts = doc_id.rstrip("/").split("-")
        doc_id = parts[-1] if parts else doc_id

    try:
        data = outline_post("documents.info", {"id": doc_id})
        doc = data.get("data", {})

        title = doc.get("title", "Sin título")
        text = doc.get("text", "")
        updated_at = doc.get("updatedAt", "")
        url = doc.get("url", "")
        full_url = f"{OUTLINE_URL}{url}" if url.startswith("/") else url
        collection_id = doc.get("collectionId", "")

        header = (
            f"# {title}\n\n"
            f"**URL**: {full_url}  \n"
            f"**Última actualización**: {updated_at}  \n"
            f"**Colección ID**: {collection_id}\n\n"
            f"---\n\n"
        )

        return [TextContent(type="text", text=header + text)]

    except httpx.HTTPStatusError as e:
        return [TextContent(type="text", text=f"Error HTTP {e.response.status_code}: {e.response.text}")]
    except Exception as e:
        return [TextContent(type="text", text=f"Error al leer documento: {str(e)}")]


async def _list_collections() -> list[TextContent]:
    try:
        data = outline_post("collections.list", {"limit": 100})
        collections = data.get("data", [])

        if not collections:
            return [TextContent(type="text", text="No se encontraron colecciones.")]

        lines = [f"**Colecciones de Outline** ({len(collections)} total)\n"]
        for col in collections:
            name = col.get("name", "Sin nombre")
            col_id = col.get("id", "")
            description = col.get("description", "")
            lines.append(f"- **{name}** (`{col_id}`)")
            if description:
                lines.append(f"  {description}")

        return [TextContent(type="text", text="\n".join(lines))]

    except httpx.HTTPStatusError as e:
        return [TextContent(type="text", text=f"Error HTTP {e.response.status_code}: {e.response.text}")]
    except Exception as e:
        return [TextContent(type="text", text=f"Error al listar colecciones: {str(e)}")]


# --- Starlette app con SSE ---

sse_transport = SseServerTransport("/messages/")


async def handle_sse(request: Request):
    async with sse_transport.connect_sse(
        request.scope, request.receive, request._send
    ) as streams:
        await app.run(streams[0], streams[1], app.create_initialization_options())


async def handle_health(request: Request):
    from starlette.responses import JSONResponse
    return JSONResponse({"status": "ok", "server": "outline-mcp"})


starlette_app = Starlette(
    routes=[
        Route("/health", handle_health),
        Route("/sse", handle_sse),
        Mount("/messages/", app=sse_transport.handle_post_message),
    ]
)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(starlette_app, host="0.0.0.0", port=port)
