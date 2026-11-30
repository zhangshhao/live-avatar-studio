"""Isolated, offline browser-test server. Never used by production startup."""
import json

import httpx
import uvicorn

from backend.app import create_app
from backend.config import ROOT, Settings
from backend.xmax import XmaxLeaseManager
from tests.test_api import TestEngine

DATA = ROOT / "work" / "xmax-browser-fixture"
DATA.mkdir(parents=True, exist_ok=True)
CALLS = []


async def request(self, method, path, **kwargs):
    CALLS.append({"method": method, "path": path, "body": kwargs.get("body")})
    (DATA / "calls.json").write_text(json.dumps(CALLS), encoding="utf-8")
    if path == "/cos/sts":
        return {"bucket": "offline-123", "region": "ap-nanjing", "prefix": "offline/",
                "credentials": {"accessKeyId": "test-id", "secretAccessKey": "test-secret",
                                "sessionToken": "test-token"}}
    if method == "POST":
        return {"temporaryApiKey": "tk-browser-fixture-only", "expireTimestamp": "fixture"}
    return {}


def storage_response(request):
    if request.method != "PUT" or request.url.scheme != "https":
        raise AssertionError("Unexpected offline storage request")
    CALLS.append({"method": request.method, "path": request.url.path, "storage": True})
    (DATA / "calls.json").write_text(json.dumps(CALLS), encoding="utf-8")
    return httpx.Response(200)


original_init = XmaxLeaseManager.__init__


def offline_init(self, *args, **kwargs):
    kwargs["client"] = httpx.AsyncClient(transport=httpx.MockTransport(storage_response))
    original_init(self, *args, **kwargs)


if __name__ == "__main__":
    (DATA / "calls.json").write_text("[]", encoding="utf-8")
    XmaxLeaseManager.__init__ = offline_init
    XmaxLeaseManager.request = request
    settings = Settings(data_dir=DATA, model_cache=DATA / "models", port=8877,
                        allowed_origins="http://127.0.0.1:8877",
                        xmax_api_key="uk-offline-test-fixture-only", access_token="")
    app = create_app(settings, TestEngine())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8877,
                                         access_log=False, ws_max_size=2 * 1024 * 1024))
    app.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
    server.run()
