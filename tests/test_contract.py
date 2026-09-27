import importlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("JIBIT_DB", str(tmp_path / "jibit.sqlite3"))
    module = importlib.import_module("app.main")
    return TestClient(module.app)

def test_health_and_ready(client):
    assert client.get("/api/jibit/v1/health").json() == {"status": "up", "provider": "jibit"}
    assert client.get("/api/jibit/v1/ready").status_code == 503

def test_docs_and_openapi_use_provider_route(client):
    assert client.get("/api/jibit/v1/docs").status_code == 200
    spec = client.get("/api/jibit/v1/openapi.json")
    assert spec.status_code == 200
    paths = spec.json()["paths"]
    assert paths
    assert all("/api/jibit-ipg/" not in path for path in paths)
    assert all(path.startswith("/api/jibit/v1/") for path in paths)

def test_missing_payment_is_not_found(client):
    response = client.get("/api/jibit/v1/payments/not-created")
    assert response.status_code == 404
    assert response.json()["detail"] == "payment not found"


def test_payment_creation_and_callback_verify_with_provider(client, monkeypatch):
    import app.main as module

    requests: list[httpx.Request] = []

    def provider_response(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/tokens"):
            return httpx.Response(200, json={"accessToken": "access-token"})
        if request.url.path.endswith("/purchases"):
            return httpx.Response(200, json={"purchaseId": "purchase-1", "pspSwitchingUrl": "https://bank.example/pay/1"})
        return httpx.Response(200, json={"status": "SUCCESSFUL", "amount": 12500})

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(module, "API_KEY", "api-key")
    monkeypatch.setattr(module, "SECRET_KEY", "secret-key")
    monkeypatch.setattr(module, "PUBLIC_BASE_URL", "https://getmirza.ir")
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=httpx.MockTransport(provider_response), **kwargs),
    )
    created = client.post(
        "/api/jibit/v1/payments",
        json={"amount": 12500, "callback_url": "https://merchant.example/paid"},
    )
    uid = created.json()["uid"]
    callback = client.get(
        f"/api/jibit/v1/payments/{uid}/callback?purchaseId=purchase-1&status=SUCCESSFUL",
        follow_redirects=False,
    )

    assert created.status_code == 200
    assert callback.status_code == 303
    assert client.get(f"/api/jibit/v1/payments/{uid}").json()["status"] == "SUCCESS"
    assert requests[-1].url.path.endswith("/purchases/purchase-1/verify")
    assert json.loads(requests[1].content)["callbackUrl"].startswith(
        "https://getmirza.ir/api/jibit/v1/payments/"
    )
