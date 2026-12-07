from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from canalwatch.api import create_app


def test_dashboard_and_local_assets_served_without_read_token(tmp_path, monkeypatch):
    monkeypatch.setenv("READ_TOKEN", "test-secret")
    with TestClient(create_app(tmp_path, background=False)) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Burlington bridge outlook" in page.text
        assert page.headers["cache-control"] == "no-cache"
        soup = BeautifulSoup(page.text, "html.parser")
        for node in soup.select("script[src],link[href]"):
            path = node.get("src") or node.get("href")
            if path.startswith("/static/"):
                asset = client.get(path)
                assert asset.status_code == 200, path
        assert client.get("/v1/map").status_code == 401
        assert (
            client.get("/static/model.mjs")
            .headers["content-type"]
            .startswith(("text/javascript", "application/javascript"))
        )
        assert client.get("/static/../config.py").status_code == 404


def test_dashboard_references_existing_unique_ids():
    root = Path(__file__).parents[1] / "canalwatch" / "static"
    soup = BeautifulSoup((root / "index.html").read_text(), "html.parser")
    import re

    nodes = soup.select("[id]")
    ids = [node["id"] for node in nodes]
    assert len(ids) == len(set(ids))
    for name in re.findall(r"\$\('([^']+)'\)", (root / "app.js").read_text()):
        assert name in ids, name
    for label in soup.select("label[for]"):
        assert label["for"] in ids


def test_icon_svg_size_does_not_shrink_leaflet_overlay():
    # A global 20px svg rule once squeezed every route, channel and track line into a dot.
    css = (Path(__file__).parents[1] / "canalwatch" / "static" / "style.css").read_text()
    assert "svg{width:20px;height:20px" in css
    assert ".leaflet-container .leaflet-pane>svg{width:auto;height:auto}" in css
