"""The built dashboard is served by the API itself, from the same origin.

A phone cannot hold the Vite dev server's connection load (66 unbundled module
requests plus a proxied WebSocket upgrade against iOS Safari's six-per-host
limit), so the dashboard has to come from uvicorn alongside /api and /ws. These
tests pin the two ways that could go wrong: the SPA catch-all swallowing API
paths, and a missing build taking the server down instead of just the UI.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main

INDEX = "<!doctype html><div id=\"root\"></div>"


@pytest.fixture()
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text(INDEX, encoding="utf-8")
    (built / "assets" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
    (built / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("do not serve me", encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIST", built)
    return built


def _client() -> TestClient:
    # No context manager: the lifespan would start the scheduler and the broker.
    return TestClient(main.create_app())


def test_root_serves_the_built_index(dist: Path) -> None:
    response = _client().get("/")
    assert response.status_code == 200
    assert "<div id=\"root\">" in response.text


def test_assets_are_served_from_the_bundle(dist: Path) -> None:
    response = _client().get("/assets/index-abc.js")
    assert response.status_code == 200
    assert response.text == "console.log(1)"


def test_a_bare_file_beats_the_spa_fallback(dist: Path) -> None:
    response = _client().get("/favicon.svg")
    assert response.status_code == 200
    assert response.text == "<svg/>"


def test_a_client_side_route_falls_back_to_the_index(dist: Path) -> None:
    response = _client().get("/portfolio/AAPL")
    assert response.status_code == 200
    assert "<div id=\"root\">" in response.text


def test_the_catch_all_does_not_swallow_the_api(dist: Path) -> None:
    client = _client()
    assert client.get("/api/system/meta").json()["app_name"] == "Neza"
    # An unknown API path is a 404, not an HTML page a fetch would try to parse.
    assert client.get("/api/nope").status_code == 404


def test_a_path_outside_the_build_is_not_served(dist: Path) -> None:
    response = _client().get("/..%2Fsecret.txt")
    assert "do not serve me" not in response.text


def test_without_a_build_the_api_still_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path / "not-built")
    client = _client()
    assert client.get("/api/system/meta").status_code == 200
    assert client.get("/").status_code == 404
