"""jibit-ipg: gateway ingress echoes the trace ID and rejects forged values."""

import importlib
import re

import pytest

from fastapi.testclient import TestClient


UUID7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
INBOUND = "0192f3a4-5b6c-7d8e-9f01-23456789eeee"
HEALTH = "/api/jibit/v1/health"


@pytest.fixture()
def app(tmp_path, monkeypatch):
    # app.main reads JIBIT_DB at import time; set it before the first import.
    monkeypatch.setenv("JIBIT_DB", str(tmp_path / "jibit.sqlite3"))
    return importlib.import_module("app.main").app


def test_health_mints_echoes_and_replaces(app) -> None:
    client = TestClient(app)
    assert UUID7.match(client.get(HEALTH).headers["X-Trace-ID"])
    assert client.get(HEALTH, headers={"X-Trace-ID": INBOUND}).headers["X-Trace-ID"] == INBOUND
    assert UUID7.match(client.get(HEALTH, headers={"X-Trace-ID": "x\r\ny"}).headers["X-Trace-ID"])
