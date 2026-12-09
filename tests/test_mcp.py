"""The MCP server (/mcp): the protocol handshake, and tools that answer exactly
as the /api/v1 calls they wrap."""
import pytest

from tests.test_api_v1 import client, db as _bare_db  # noqa: F401  (fixtures)


@pytest.fixture()
def db(_bare_db):
    # Keyword search needs the full-text indexes, which the API fixture skips.
    from tenders.index_fts import rebuild_fts
    rebuild_fts(_bare_db, full=True)
    return _bare_db


def rpc(client, method, params=None, id=1):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": id, "method": method,
                                  **({"params": params} if params is not None else {})})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    return r.json()


def call(client, name, **args):
    res = rpc(client, "tools/call", {"name": name, "arguments": args})["result"]
    return res


def test_handshake_and_tool_list(client):
    init = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "0"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"] == {"tools": {"listChanged": False}}
    assert "live" in init["instructions"]
    # An unknown version is answered with one we speak.
    assert rpc(client, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    # Notifications get no body.
    r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""
    tools = {t["name"]: t for t in rpc(client, "tools/list")["result"]["tools"]}
    assert set(tools) == {"search_tenders", "get_tender", "search_documents", "get_document_text",
                          "list_organisations", "bulk_data"}
    assert all(t["annotations"]["readOnlyHint"] for t in tools.values())
    assert tools["search_tenders"]["inputSchema"]["properties"]["status"]["items"]["enum"]
    assert rpc(client, "ping")["result"] == {}
    assert rpc(client, "nope")["error"]["code"] == -32601


def test_search_tenders_matches_the_rest_api(client):
    res = call(client, "search_tenders", q="smart street", status=["live"], limit=1)
    data = res["structuredContent"]
    assert data["count"] == 2 and len(data["results"]) == 1
    rest = client.get("/api/v1/tenders", params={"q": "smart street", "status": "live", "limit": 1}).json()
    assert data == rest
    # The next link is the REST call for the following page.
    assert "offset=1" in data["next"] and data["next"].startswith("https://api.reclaim.city/tenders/v1/tenders?")
    # A single string where a list is expected is accepted.
    assert call(client, "search_tenders", status="live")["structuredContent"]["count"] == 3


def test_a_tender_and_its_document_text(client):
    t = call(client, "get_tender", tender_id="2026_CoC_729410_1")["structuredContent"]
    assert t == client.get("/api/v1/tenders/2026_CoC_729410_1").json()
    doc = call(client, "get_document_text", document_id=1, start=0, max_chars=7)["structuredContent"]
    assert doc["text"] == "bitumen" and doc["total_chars"] == 13 and doc["next_start"] == 7
    rest = call(client, "get_document_text", document_id=1, start=7)["structuredContent"]
    assert rest["text"] == " 60/70" and rest["next_start"] is None
    hits = call(client, "search_documents", q="bitumen")["structuredContent"]
    assert hits["count"] == 1 and hits["results"][0]["document_id"] == 1


def test_errors_are_tool_errors_not_crashes(client):
    miss = call(client, "get_tender", tender_id="2026_NONE_1_1")
    assert miss["isError"] and "not found" in miss["content"][0]["text"]
    assert call(client, "get_document_text", document_id=2)["isError"]   # lost: no text
    assert call(client, "search_tenders", status=["open"])["isError"]
    assert call(client, "search_tenders", limit=500)["isError"]
    bad = rpc(client, "tools/call", {"name": "get_tender", "arguments": {}})
    assert bad["error"]["code"] == -32602
    assert rpc(client, "tools/call", {"name": "drop_table", "arguments": {}})["error"]["code"] == -32602
    r = client.post("/mcp", content=b"{not json", headers={"content-type": "application/json"})
    assert r.json()["error"]["code"] == -32700


def test_batch_and_get(client):
    r = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                  {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]).json()
    assert [m["id"] for m in r] == [1, 2]
    assert client.get("/mcp", headers={"accept": "text/event-stream"}).status_code == 405
    assert client.get("/mcp").json()["mcp"].endswith("/mcp")
    old = client.get("/.well-known/mcp/server-card.json").json()
    assert old["transport"]["endpoint"] == "https://api.reclaim.city/tenders/mcp" and len(old["tools"]) == 6


def test_server_card_and_api_catalog(client):
    r = client.get("/mcp/server-card")
    assert r.headers["content-type"] == "application/mcp-server-card+json"
    card = r.json()
    # SEP-2127 / schema v1: required fields and their limits.
    assert card["$schema"] == "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
    assert card["name"].count("/") == 1 and 1 <= len(card["description"]) <= 100 and card["version"]
    assert card["remotes"][0] == {"type": "streamable-http", "url": "https://api.reclaim.city/tenders/mcp",
                                  "supportedProtocolVersions": ["2025-11-25", "2025-06-18", "2025-03-26"]}
    assert "tools" not in card
    assert client.get("/mcp/server-card", headers={"if-none-match": r.headers["etag"]}).status_code == 304
    cat = client.get("/.well-known/api-catalog")
    assert cat.headers["content-type"].startswith("application/linkset+json")
    anchors = [e["anchor"] for e in cat.json()["linkset"]]
    assert "https://api.reclaim.city/tenders/v1" in anchors and "https://api.reclaim.city/tenders/mcp" in anchors
    api = client.get("/api/v1")
    assert 'rel="api-catalog"' in api.headers["link"] and api.json()["mcp"].endswith("/tenders/mcp")
    spec = client.get("/api/v1/openapi.json").json()
    assert spec["servers"][0]["url"] == "https://api.reclaim.city/tenders/v1" and "/tenders" in spec["paths"]


@pytest.mark.parametrize("org", ["Corporation of Chennai"])
def test_organisations_filter(client, org):
    data = call(client, "list_organisations", q="chennai")["structuredContent"]
    assert [r["organisation"] for r in data["results"]] == [org]
