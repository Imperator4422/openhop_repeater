import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from wsgiref.simple_server import WSGIRequestHandler, make_server

import cherrypy
import pytest
import yaml

from repeater.web.api_endpoints import APIEndpoints
from repeater.web.auth.cherrypy_tool import register_require_auth_tool


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture
def map_config_http(monkeypatch):
    monkeypatch.setattr(cherrypy, "request", cherrypy._ThreadLocalProxy("request"))
    monkeypatch.setattr(cherrypy, "response", cherrypy._ThreadLocalProxy("response"))
    register_require_auth_tool()
    monkeypatch.setitem(cherrypy.config, "jwt_handler", SimpleNamespace(verify_jwt=lambda _: None))
    monkeypatch.setitem(
        cherrypy.config,
        "token_manager",
        SimpleNamespace(
            verify_token=lambda token: (
                {"id": "test", "name": "test"} if token == "test-key" else None
            )
        ),
    )
    api = APIEndpoints.__new__(APIEndpoints)
    api.config = {}
    app = cherrypy.Application(
        SimpleNamespace(api=api), config={"/api": {"tools.require_auth.on": True}}
    )
    with make_server("127.0.0.1", 0, app, handler_class=QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method="GET", authenticated=True):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request(
                    method,
                    "/api/map_config",
                    headers={"X-API-Key": "test-key"} if authenticated else {},
                )
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        try:
            yield api, request
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.mark.parametrize(
    "config,expected",
    [
        ({}, {"map_style_dark_url": "", "map_style_light_url": ""}),
        ({"web": {}}, {"map_style_dark_url": "", "map_style_light_url": ""}),
        (
            {
                "web": {
                    "map_style_dark_url": "https://maps.example.org/night/style.json",
                    "map_style_light_url": "https://maps.example.org/day/style.json",
                    "carto_api_key": "secret",
                }
            },
            {
                "map_style_dark_url": "https://maps.example.org/night/style.json",
                "map_style_light_url": "https://maps.example.org/day/style.json",
            },
        ),
        (
            {"web": {"map_style_dark_url": "https://maps.example.org/night/style.json"}},
            {
                "map_style_dark_url": "https://maps.example.org/night/style.json",
                "map_style_light_url": "",
            },
        ),
    ],
)
def test_map_config_authenticated_response(map_config_http, config, expected):
    api, request = map_config_http
    api.config = config
    status, body = request()
    assert status == 200
    assert json.loads(body) == {"success": True, "data": expected}


@pytest.mark.parametrize("key", ["map_style_dark_url", "map_style_light_url"])
@pytest.mark.parametrize("value", [None, 123])
def test_map_config_rejects_invalid_values(map_config_http, key, value):
    api, request = map_config_http
    api.config = {"web": {key: value}}
    status, body = request()
    assert status == 500
    assert json.loads(body) == {"success": False, "error": f"web.{key} must be a string"}


def test_map_config_requires_auth_and_rejects_writes(map_config_http):
    api, request = map_config_http
    api.config = {"web": {"map_style_dark_url": "https://maps.example.org/night/style.json"}}
    assert request(authenticated=False)[0] == 401
    assert request(method="POST")[0] == 405
    assert api.config["web"]["map_style_dark_url"] == "https://maps.example.org/night/style.json"


def test_map_config_openapi_contract():
    spec = yaml.safe_load((Path(__file__).parents[1] / "repeater/web/openapi.yaml").read_text())
    route = spec["paths"]["/map_config"]
    assert set(route) == {"get"}
    assert {"BearerAuth": []} in route["get"]["security"]
    assert {"ApiKeyAuth": []} in route["get"]["security"]
    schema = route["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert set(schema["required"]) == {"success", "data"}
    data = schema["properties"]["data"]
    assert set(data["required"]) == {"map_style_dark_url", "map_style_light_url"}
    for key in data["required"]:
        assert data["properties"][key]["type"] == "string"
