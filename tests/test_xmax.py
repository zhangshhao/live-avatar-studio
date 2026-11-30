import asyncio
import io
import json
import struct
import time

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from backend.app import create_app
from backend.config import Settings
from backend.schemas import RenderConfig
from backend.storage import Storage
from backend.streaming import OUTPUT_HEADER, StudioHub
from backend.xmax import XmaxLeaseManager, XmaxStart
from tests.test_api import TestEngine


def cloud_config(**kwargs):
    return RenderConfig(profile="xmax", width=512, height=768, **kwargs)


def frame(color):
    buf = io.BytesIO()
    Image.new("RGB", (512, 768), color).save(buf, "JPEG")
    return buf.getvalue()


def packet():
    output, original = frame("green"), frame("red")
    return OUTPUT_HEADER.pack(1, time.time() * 1000, len(output)) + output + original


@pytest.fixture
async def service(tmp_path):
    settings = Settings(data_dir=tmp_path, model_cache=tmp_path / "models",
                        xmax_api_key="uk-test-permanent-secret", xmax_max_seconds=120)
    hub = StudioHub(TestEngine(), Storage(tmp_path / "test.sqlite3"), 28800)
    calls = []

    async def respond(request):
        calls.append(request)
        data = {"temporaryApiKey": "tk-test-ephemeral", "expireTimestamp": "test"}
        return httpx.Response(200, json={"success": True, "code": 200, "data": data})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    service = XmaxLeaseManager(settings, hub, client)
    yield service, calls
    await service.close()
    await hub.close()
    hub.storage.close()


async def test_temporary_key_limits_and_no_permanent_key_in_response(service):
    cloud, calls = service
    result = await cloud.start(XmaxStart(config=cloud_config(), max_seconds=600, points_limit=60))
    request = calls[0]
    assert str(request.url).endswith("/temporary-api-key")
    assert request.headers["X-Api-Key"] == "uk-test-permanent-secret"
    assert json.loads(request.content) == {"expireSeconds": 180, "pointsLimit": 60,
                                         "temporaryApiKeySessionLimit": 1}
    assert result["model"] == "x2.1-flash"
    assert "uk-test" not in json.dumps(result)
    assert "tk-test" not in json.dumps(cloud.status())
    assert 118 <= result["deadline"] - time.time() <= 120
    with pytest.raises(HTTPException):
        await cloud.start(XmaxStart(config=cloud_config()))
    assert len(calls) == 1


async def test_release_closes_session_and_revokes_key(service):
    cloud, calls = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    cloud.touch(result["id"], "ums-test-session")
    assert await cloud.release(result["id"])
    assert [(r.method, r.url.path) for r in calls[1:]] == [
        ("DELETE", "/open/api/v1/session/ums-test-session"),
        ("PUT", "/open/api/v1/temporary-api-key/tk-test-ephemeral/inactive")]
    assert not cloud.hub.session_id and not cloud.leases
    assert await cloud.release(result["id"])
    assert len(calls) == 3


async def test_cleanup_failure_retains_journal_and_blocks_new_key(service):
    cloud, _ = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    original = cloud.request

    async def offline(*args, **kwargs):
        raise HTTPException(502, "offline")

    cloud.request = offline
    assert not await cloud.release(result["id"])
    assert cloud.status()["cleanup_error"]
    assert json.loads(cloud.journal_path.read_text())[result["id"]]["closing"]
    with pytest.raises(HTTPException):
        await cloud.start(XmaxStart(config=cloud_config()))
    cloud.request = original
    assert await cloud.release(result["id"])
    assert json.loads(cloud.journal_path.read_text()) == {}


async def test_already_expired_credentials_can_be_confirmed_and_cleaned(service):
    cloud, _ = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    original = cloud.request

    async def expired(method, path, **kwargs):
        if method == "PUT":
            raise HTTPException(502, "already expired")
        if path.endswith("/status"):
            return {"status": "timeout"}
        return {}

    cloud.request = expired
    assert await cloud.release(result["id"])
    cloud.request = original


@pytest.mark.parametrize("reason", ["deadline", "publisher", "hub"])
async def test_watchdog_releases_abandoned_and_timed_out_sessions(service, reason):
    cloud, _ = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    lease = cloud.leases[result["id"]]
    if reason == "deadline":
        lease["deadline"] = time.time() - 1
    elif reason == "publisher":
        lease["seen"] = time.time() - 21
    else:
        cloud.hub.stop()
    task = asyncio.create_task(cloud.watch())
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not cloud.leases and not cloud.hub.session_id


async def test_restart_recovers_cloud_cleanup_journal(service):
    cloud, _ = service
    await cloud.start(XmaxStart(config=cloud_config()))
    recovered = XmaxLeaseManager(cloud.settings, cloud.hub,
                                httpx.AsyncClient(transport=httpx.MockTransport(
                                    lambda req: httpx.Response(200, json={"success": True, "data": {}}))))
    assert all(lease["closing"] for lease in recovered.leases.values())
    await recovered.close()
    cloud.leases.clear()
    assert json.loads(cloud.journal_path.read_text()) == {}


def test_cloud_resolution_does_not_weaken_local_validation():
    RenderConfig(profile="xmax", width=720, height=1280)
    with pytest.raises(ValidationError):
        RenderConfig(profile="turbo", width=720, height=1280)
    with pytest.raises(ValidationError):
        cloud_config(prompt="x" * 1025)
    with pytest.raises(ValidationError):
        XmaxStart(config=cloud_config(), model="unknown")


def test_api_missing_key_and_credential_security(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models", xmax_api_key="")
    with TestClient(create_app(settings, TestEngine())) as client:
        assert not client.get("/api/xmax/status").json()["configured"]
        response = client.post("/api/xmax/start", json={"config": cloud_config().model_dump()})
        assert response.status_code == 409
        assert not client.get("/api/status").json()["active"]
        assert client.post("/api/xmax/credentials", json={"api_key": "uk-local-test-key"},
                           headers={"Origin": "https://attacker.example"}).status_code == 403
        response = client.post("/api/xmax/credentials", json={"api_key": "uk-local-test-key"})
        assert response.status_code == 200 and response.json()["configured"]
        assert "uk-local-test-key" not in response.text
        invalid = client.post("/api/xmax/credentials", json={"api_key": "uk-short"})
        assert invalid.status_code == 422 and "uk-short" not in invalid.text
        assert client.post("/api/sessions", json=cloud_config().model_dump()).status_code == 422
        assert client.get("/xmax").status_code == 200


def test_cloud_socket_output_snapshot_and_disconnect_cleanup(tmp_path, monkeypatch):
    calls = []

    async def request(self, method, path, **kwargs):
        calls.append((method, path))
        return {"temporaryApiKey": "tk-socket-test"} if method == "POST" else {}

    monkeypatch.setattr(XmaxLeaseManager, "request", request)
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models",
                        xmax_api_key="uk-test-server-key")
    with TestClient(create_app(settings, TestEngine())) as client:
        result = client.post("/api/xmax/start", json={"config": cloud_config().model_dump()})
        assert result.status_code == 201
        local_id = result.json()["id"]
        with client.websocket_connect("/api/xmax/live/" + local_id) as live:
            live.send_json({"session_id": "ums-browser-test"})
            assert live.receive_json()["type"] == "pulse"
            with client.websocket_connect("/api/output/socket") as output:
                assert output.receive_json()["type"] == "status"
                value = packet()
                live.send_bytes(value)
                assert output.receive_bytes() == value
                snap = client.post("/api/snapshot")
                assert snap.status_code == 201
                assert client.get(snap.json()["url"]).content == frame("green")
            assert client.put("/api/xmax/" + local_id + "/config", json=cloud_config(prompt="new character").model_dump()).status_code == 200
        # Disconnect is shielded and cleanup may finish immediately after the socket exits.
        for _ in range(100):
            if not client.get("/api/status").json()["active"]:
                break
            time.sleep(0.01)
        assert not client.get("/api/status").json()["active"]
        assert ("DELETE", "/session/ums-browser-test") in calls
        assert ("PUT", "/temporary-api-key/tk-socket-test/inactive") in calls
        second = client.post("/api/xmax/start", json={"config": cloud_config().model_dump()}).json()
        client.post("/api/xmax/" + local_id + "/stop")
        assert client.get("/api/status").json()["session_id"] == second["id"]


async def test_cloud_bridge_rejects_invalid_payload_and_local_inference(service):
    cloud, _ = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    hub = cloud.hub
    with pytest.raises(ValueError):
        hub.submit(result["id"], struct.pack("<Id", 1, time.time() * 1000) + frame("red"))
    for invalid in (b"junk", OUTPUT_HEADER.pack(1, float("nan"), 1) + b"xx",
                    OUTPUT_HEADER.pack(1, 1234, 100) + b"xx"):
        with pytest.raises(ValueError):
            hub.submit_cloud(result["id"], invalid)
    hub.submit_cloud(result["id"], packet())
    assert hub.metrics["frames"] == 1
    assert hub.metrics["metric_source"] == "cloud_output_bridge"
    assert hub.pending is None


async def test_httpx_logs_redact_temporary_credentials(service, caplog):
    cloud, _ = service
    caplog.set_level("INFO", logger="httpx")
    result = await cloud.start(XmaxStart(config=cloud_config()))
    await cloud.release(result["id"])
    assert "tk-test-ephemeral" not in caplog.text
    assert "[REDACTED]" in caplog.text


async def test_unconfirmed_cloud_close_remains_pending_after_key_revocation(service):
    cloud, _ = service
    result = await cloud.start(XmaxStart(config=cloud_config()))
    cloud.touch(result["id"], "ums-not-yet-closed")
    original = cloud.request

    async def active(method, path, **kwargs):
        if method == "DELETE":
            raise HTTPException(502, "unavailable")
        return {"status": "ACTIVE"} if path.endswith("/status") else {}

    cloud.request = active
    assert not await cloud.release(result["id"])
    assert cloud.status()["pending_cleanup"] == 1
    cloud.request = original
    assert await cloud.release(result["id"])
