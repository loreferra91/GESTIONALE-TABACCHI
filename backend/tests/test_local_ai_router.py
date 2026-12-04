import asyncio
import base64
import hashlib
import os

from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend import local_ai_router, server


def _client(monkeypatch, database):
    monkeypatch.setattr(server, "db", database)
    monkeypatch.setenv("APP_USERNAME", "desktop-test")
    monkeypatch.setenv("APP_PASSWORD", "desktop-password")
    credentials = base64.b64encode(b"desktop-test:desktop-password").decode()
    return TestClient(server.app), {"Authorization": f"Basic {credentials}"}


def test_ai_routes_exist_only_for_independent_desktop(monkeypatch):
    client, headers = _client(monkeypatch, AsyncMongoMockClient()["ai_disabled"])
    monkeypatch.delenv("GESTIONALE_DESKTOP_STANDALONE_MODE", raising=False)
    monkeypatch.delenv("GESTIONALE_DESKTOP_STRICT_MODE", raising=False)
    assert client.get("/api/local-ai/status", headers=headers).status_code == 404
    assert client.post("/api/local-ai/ask", headers=headers, json={"question": "Quanti prodotti?"}).status_code == 404
    assert client.post("/api/local-ai/proposals", headers=headers, json={"type": "minimum_stock", "arguments": {"codice": "A", "minimo": 2}}).status_code == 404
    assert client.post("/api/local-ai/proposals/example/confirm", headers=headers, json={"confirm": True}).status_code == 404


def test_ai_tools_are_bounded_and_read_only():
    database = AsyncMongoMockClient()["ai_tools"]
    asyncio.run(database.prodotti.insert_many([
        {"codice": "A", "descrizione": "Alice" + "x" * 500, "prezzo": 2.5, "giacenza_negozio": 1, "api_key": "hidden"},
        {"codice": "B", "descrizione": "Bob", "prezzo": 3, "giacenza_negozio": 0},
    ]))
    count = asyncio.run(local_ai_router._read_tool(database, "count_records", {"collection": "prodotti"}))
    total = asyncio.run(local_ai_router._read_tool(database, "sum_records", {"collection": "prodotti", "numeric_field": "prezzo"}))
    rows = asyncio.run(local_ai_router._read_tool(database, "find_records", {"collection": "prodotti", "field": "descrizione", "operator": "contains", "value": "Ali", "limit": 20}))
    searched = asyncio.run(local_ai_router._read_tool(database, "search_records", {"collection": "prodotti", "query": "Alice"}))
    described = asyncio.run(local_ai_router._read_tool(database, "describe_collection", {"collection": "prodotti"}))
    overview = asyncio.run(local_ai_router._read_tool(database, "overview_collections", {}))
    assert count["count"] == 2
    assert total["sum"] == "5.5"
    assert len(rows["records"]) == 1
    assert searched["records"][0]["codice"] == "A"
    assert "api_key" not in rows["records"][0]
    assert described["count"] == 2
    assert "api_key" not in described["fields"]
    assert len(described["examples"][0]["descrizione"]) == 120
    assert overview["counts"]["prodotti"] == 2
    assert overview["counts"]["vending"] == 0
    for arguments in (
        {"collection": "backup_snapshot_items"},
        {"collection": "prodotti", "field": "$where", "value": "true"},
        {"collection": "prodotti", "field": "password", "value": "x"},
    ):
        try:
            asyncio.run(local_ai_router._read_tool(database, "find_records", arguments))
        except ValueError:
            pass
        else:
            raise AssertionError(f"Accepted unsafe arguments: {arguments}")
    assert asyncio.run(database.prodotti.count_documents({})) == 2


def test_question_uses_local_model_and_verified_tool_result(monkeypatch):
    database = AsyncMongoMockClient()["ai_question"]
    asyncio.run(database.prodotti.insert_one({"codice": "A", "descrizione": "Test"}))
    client, headers = _client(monkeypatch, database)
    monkeypatch.setenv("GESTIONALE_DESKTOP_STRICT_MODE", "1")
    monkeypatch.setenv("GESTIONALE_DESKTOP_STANDALONE_MODE", "1")
    monkeypatch.setattr(local_ai_router, "_installed_models", lambda: [local_ai_router.DEFAULT_MODEL])
    calls = []

    def fake_ollama(method, path, *, payload=None, timeout=(3, 90)):
        if method == "GET" and path == "/api/ps":
            return {"models": []}
        assert method == "POST" and path == "/api/chat"
        calls.append(payload)
        if len(calls) == 1:
            return {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "count_records", "arguments": {"collection": "prodotti"}}}]}}
        assert payload["messages"][-1]["role"] == "tool"
        assert '"count": 1' in payload["messages"][-1]["content"]
        return {"message": {"role": "assistant", "content": "C'è 1 prodotto."}}

    monkeypatch.setattr(local_ai_router, "_ollama_json", fake_ollama)
    status = client.get("/api/local-ai/status", headers=headers)
    assert status.status_code == 200
    assert status.headers["cache-control"] == "no-store"
    response = client.post("/api/local-ai/ask", headers=headers, json={"question": "Quanti prodotti sono presenti?"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"answer": "C'è 1 prodotto.", "sources": [{"collection": "prodotti", "operation": "count_records"}]}
    assert len(calls) == 2
    cloud = client.post("/api/local-ai/ask", headers=headers, json={"question": "Quanti prodotti?", "model": "remote:cloud"})
    assert cloud.status_code == 503
    assert len(calls) == 2


def test_official_installer_is_verified_before_opening(monkeypatch, tmp_path):
    payload = b"official-installer-test"
    path = tmp_path / "Ollama.dmg"
    monkeypatch.setattr(local_ai_router, "_installer_path", lambda: (path, hashlib.sha256(payload).hexdigest()))

    class Response:
        url = "https://release-assets.githubusercontent.com/installer"
        headers = {"content-length": str(len(payload))}

        def __enter__(self): return self
        def __exit__(self, *_): return None
        def raise_for_status(self): return None
        def iter_content(self, chunk_size): yield payload

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def get(self, url, **kwargs):
            assert url.startswith("https://github.com/ollama/ollama/releases/download/")
            return Response()

    monkeypatch.setattr(local_ai_router, "_session", lambda: Session())
    progress = []
    assert local_ai_router._download_official_installer(lambda completed, total: progress.append((completed, total))) == path
    assert path.read_bytes() == payload
    assert progress[-1] == (len(payload), len(payload))

    path.unlink()
    monkeypatch.setattr(local_ai_router, "_installer_path", lambda: (path, "0" * 64))
    try:
        local_ai_router._download_official_installer(lambda *_: None)
    except RuntimeError as exc:
        assert "SHA-256" in str(exc)
    else:
        raise AssertionError("Accepted an installer with an invalid checksum")
    assert not path.exists()


def test_stock_inconsistency_question_uses_direct_audit_without_model(monkeypatch):
    database = AsyncMongoMockClient()["ai_stock_audit"]
    asyncio.run(database.prodotti.insert_one({
        "codice": "A", "descrizione": "Prodotto A",
        "giacenza_negozio": 2, "giacenza_vending": 3,
    }))
    asyncio.run(database.vending.insert_one({
        "id": "A1", "colonna": "A1", "codice": "A",
        "giacenza": 1, "capacita_max": 5,
    }))
    client, headers = _client(monkeypatch, database)
    monkeypatch.setenv("GESTIONALE_DESKTOP_STRICT_MODE", "1")
    monkeypatch.setenv("GESTIONALE_DESKTOP_STANDALONE_MODE", "1")
    monkeypatch.setattr(local_ai_router, "_installed_models", lambda: [])
    monkeypatch.setattr(local_ai_router, "_ollama_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Ollama should not be called")))
    question = "controlla le giacenze per capire se ci sono delle incongruenze. su prodotti, vending"
    response = client.post("/api/local-ai/ask", headers=headers, json={"question": question, "model": "qwen3.5:4b"})
    assert response.status_code == 200
    assert response.json()["audit"]["issue_counts"]["vending_total_mismatch"] == 1
    assert "somma colonne" in response.json()["answer"]
    direct = client.get("/api/local-ai/inventory-audit", headers=headers)
    assert direct.status_code == 200
    assert direct.json()["audit"]["issue_counts"]["vending_total_mismatch"] == 1


def test_model_prepares_reviewable_action_without_writing(monkeypatch):
    database = AsyncMongoMockClient()["ai_action_preview"]
    asyncio.run(database.prodotti.insert_one({
        "codice": "A", "descrizione": "Prodotto A", "giacenza_negozio": 2,
    }))
    client, headers = _client(monkeypatch, database)
    monkeypatch.setenv("GESTIONALE_DESKTOP_STRICT_MODE", "1")
    monkeypatch.setenv("GESTIONALE_DESKTOP_STANDALONE_MODE", "1")
    monkeypatch.setattr(local_ai_router, "_installed_models", lambda: [local_ai_router.DEFAULT_MODEL])

    def fake_ollama(method, path, *, payload, timeout=(3, 90)):
        assert method == "POST" and path == "/api/chat"
        assert "Prodotti" in payload["messages"][0]["content"]
        assert payload["keep_alive"] == "10m"
        return {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {
            "name": "propose_stock_adjustment", "arguments": {
                "codice": "A", "giacenza_negozio": 4,
                "motivazione": "Conteggio fisico del negozio",
            },
        }}]}}

    monkeypatch.setattr(local_ai_router, "_ollama_json", fake_ollama)
    response = client.post("/api/local-ai/ask", headers=headers, json={
        "question": "Proponi di portare la giacenza negozio di A a 4 dopo il conteggio fisico",
        "context": "/prodotti",
    })
    assert response.status_code == 200
    proposal = response.json()["proposal"]
    assert proposal["requires_confirmation"] is True
    assert proposal["changes"][0] == {"label": "Negozio", "before": 2, "after": 4}
    assert asyncio.run(database.prodotti.find_one({"codice": "A"}))["giacenza_negozio"] == 2
    assert client.post(f"/api/local-ai/proposals/{proposal['id']}/confirm", headers=headers, json={"confirm": False}).status_code == 422
    assert asyncio.run(database.prodotti.find_one({"codice": "A"}))["giacenza_negozio"] == 2


def test_local_tool_selection_keeps_simple_questions_fast():
    def names(question):
        return [tool["function"]["name"] for tool in local_ai_router._tools_for_question(question)]

    assert names("Quanti prodotti ci sono?") == ["count_records", "search_records"]
    assert names("Somma le vendite del mese") == ["sum_records", "count_records", "describe_collection"]
    assert "propose_stock_adjustment" in names("Proponi di correggere la giacenza del prodotto A a 4")
    assert "propose_minimum_stock" in names("Imposta la scorta minima del prodotto A a 5")
    assert "propose_order_draft" in names("Prepara l'ordine Auto-Order suggerito")
    assert "propose_stock_adjustment" not in names("Analizza le giacenze")
