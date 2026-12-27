"""Offline contracts for hosted mode. No credentials or network required."""
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.api import app
from backend.app import weather

client = TestClient(app)


def test_public_config_keeps_security_code_server_side(monkeypatch):
    monkeypatch.setenv("TRIPILOT_PUBLIC", "1")
    monkeypatch.setenv("AMAP_JS_SECURITY", "do-not-send")
    payload = client.get("/api/config").json()
    assert payload["amap_proxy"] and not payload["amap_js_security"]
    assert "do-not-send" not in str(payload)


def test_public_overrides(monkeypatch):
    monkeypatch.setenv("TRIPILOT_PUBLIC", "1")
    response = client.post("/api/plan",json={"text":"广州一日游","overrides":{"raw":"unused"}})
    assert response.status_code == 400


def test_weather_rejects_invalid_city_without_request():
    with patch.object(weather, "forecast") as call:
        assert client.get("/api/weather", params={"city":"123"}).status_code == 400
        call.assert_not_called()


def test_weather_does_not_forward_provider_errors():
    with patch.object(weather, "forecast", side_effect=ValueError("private details")):
        r = client.get("/api/weather", params={"city":"广州"})
        assert r.status_code == 503
        assert "private details" not in r.text


def test_examples_resolve():
    cases = client.get("/api/examples").json()
    assert len(cases) >= 3
    for record in cases:
        tid = record["trip_id"]
        assert client.get("/api/trips/"+tid).json()["trip_id"] == tid
