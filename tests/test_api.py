import io
import struct
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from backend.app import create_app
from backend.config import Settings


def jpeg(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "JPEG")
    return buf.getvalue()


class TestEngine:
    """A test-only engine seam. Never selectable through the production API."""

    __test__ = False

    def __init__(self):
        self.status, self.profile, self.pose_control = "ready", "turbo", False
        self.error = None
        self.stage = "test fixture"

    def report(self):
        return {
            "status": self.status,
            "stage": self.stage,
            "profile": self.profile,
            "pose_control": self.pose_control,
            "error": self.error,
        }

    def load(self, profile, pose_control=False):
        self.profile, self.pose_control, self.status = profile, pose_control, "ready"

    def render(self, data, config):
        time.sleep(0.02)
        return jpeg("green"), data, {"inference_ms": 20.0, "width": 64, "height": 64}

    def reset_history(self):
        pass

    def unload(self):
        self.status = "unloaded"


@pytest.fixture
def client(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models")
    with TestClient(create_app(settings, TestEngine())) as value:
        yield value


def test_preset_roundtrip_and_restart_persistence(client):
    original = client.get("/api/presets").json()[0]
    created = client.post(
        "/api/presets",
        json={"name": "自定义角色", "color": "#112233", "config": original["config"]},
    )
    assert created.status_code == 201
    preset_id = created.json()["id"]
    value = {"name": "已修改", "color": "#112233", "config": original["config"]}
    assert client.put(f"/api/presets/{preset_id}", json=value).status_code == 200
    assert any(p["name"] == "已修改" for p in client.get("/api/presets").json())
    assert client.delete(f"/api/presets/{preset_id}").status_code == 200
    assert client.delete(f"/api/presets/{preset_id}").status_code == 404


def test_rejects_cross_origin_and_host_rebinding(client):
    assert (
        client.post(
            "/api/sessions/stop", headers={"Origin": "https://attacker.example"}
        ).status_code
        == 403
    )
    assert client.get("/api/status", headers={"Host": "attacker.example"}).status_code == 400
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/api/output/socket", headers={"Origin": "https://attacker.example"}
        ):
            pass


def test_login_cookie_required_for_sensitive_resources(tmp_path):
    settings = Settings(
        data_dir=tmp_path / "data",
        model_cache=tmp_path / "models",
        access_token="a-private-workstation-access-token",
    )
    with TestClient(create_app(settings, TestEngine())) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/status").status_code == 401
        assert client.post("/api/login", json={"token": "incorrect"}).status_code == 401
        response = client.post("/api/login", json={"token": settings.access_token})
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "SameSite=strict" in response.headers["set-cookie"]
        assert client.get("/api/status").status_code == 200
        client.post("/api/logout")
        assert client.get("/api/status").status_code == 401


def test_lan_deployment_requires_strong_access_token(tmp_path):
    with pytest.raises(RuntimeError, match="24"):
        create_app(Settings(host="0.0.0.0", data_dir=tmp_path, model_cache=tmp_path / "models"))


def test_reference_upload_is_validated_and_normalized(client):
    assert (
        client.post(
            "/api/references", files={"file": ("photo.jpg", b"not an image", "image/jpeg")}
        ).status_code
        == 422
    )
    result = client.post(
        "/api/references", files={"file": ("../../escape.html", jpeg(), "image/jpeg")}
    )
    assert result.status_code == 201
    reference = result.json()
    assert len(reference["id"]) == 32
    response = client.get(reference["url"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get("/media/references/%2e%2e%2f.env").status_code == 404


def test_invalid_generation_settings_fail_before_session_starts(client):
    config = client.get("/api/presets").json()[0]["config"]
    assert (
        client.post("/api/sessions", json={**config, "reference_id": "a" * 32}).status_code == 422
    )
    assert (
        client.post("/api/sessions", json={**config, "width": 768, "height": 768}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/sessions", json={**config, "profile": "character", "reference_id": "a" * 32}
        ).status_code
        == 422
    )
    assert client.get("/api/status").json()["active"] is False


def test_single_publisher_binary_output_and_disconnect_clear(client):
    config = client.get("/api/presets").json()[0]["config"]
    session = client.post("/api/sessions", json=config)
    assert session.status_code == 201
    assert client.post("/api/sessions", json=config).status_code == 409
    with client.websocket_connect("/api/output/socket") as viewer:
        assert viewer.receive_json()["type"] == "status"
        with client.websocket_connect("/api/live/" + session.json()["id"]) as publisher:
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/api/live/" + session.json()["id"]):
                    pass
            packet = struct.pack("<Id", 7, time.time() * 1000) + jpeg("red")
            publisher.send_bytes(packet)
            assert viewer.receive_json()["type"] == "metrics"
            response = viewer.receive_bytes()
            sequence, timestamp, length = struct.unpack_from("<IdI", response)
            assert sequence == 7
            assert timestamp > 0
            with Image.open(io.BytesIO(response[16 : 16 + length])) as generated:
                r, g, b = generated.getpixel((20, 20))
                assert g > r and g > b  # The generated result, not red source passthrough.
            assert client.post("/api/snapshot").status_code == 201
            assert (
                client.put(
                    "/api/session/config", json={**config, "prompt": "new character"}
                ).status_code
                == 200
            )
            assert viewer.receive_json()["type"] == "clear"
        assert viewer.receive_json()["type"] == "clear"
    assert client.get("/api/status").json()["active"] is False
    assert client.post("/api/snapshot").status_code == 409
    history = client.get("/api/sessions").json()[0]
    assert history["ended_at"] is not None
    assert history["frames"] == 1


def test_unloaded_engine_never_falls_back_to_passthrough(client):
    client.post("/api/engine/unload")
    config = client.get("/api/presets").json()[0]["config"]
    assert client.post("/api/sessions", json=config).status_code == 409
    assert client.get("/api/status").json()["active"] is False


def test_shutdown_requires_local_management_token(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models")
    app = create_app(settings, TestEngine())
    called = []
    app.state.shutdown_callback = lambda: called.append(True)
    with TestClient(app) as client:
        assert client.post("/api/admin/shutdown").status_code == 403
        assert (
            client.post(
                "/api/admin/shutdown", headers={"X-Studio-Control": "incorrect"}
            ).status_code
            == 403
        )
        token = (settings.data_dir / "control.token").read_text().strip()
        assert (
            client.post("/api/admin/shutdown", headers={"X-Studio-Control": token}).status_code
            == 200
        )
        time.sleep(0.3)
        assert called == [True]


def test_saved_presets_survive_restart_and_abandoned_session_is_closed(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models")
    with TestClient(create_app(settings, TestEngine())) as client:
        config = client.get("/api/presets").json()[0]["config"]
        saved = client.post("/api/presets", json={"name": "重启后保留", "config": config}).json()
        assert client.post("/api/sessions", json=config).status_code == 201
    with TestClient(create_app(settings, TestEngine())) as restarted:
        assert any(p["id"] == saved["id"] for p in restarted.get("/api/presets").json())
        assert restarted.get("/api/status").json()["active"] is False
        assert restarted.get("/api/sessions").json()[0]["ended_at"] is not None


def test_publisher_stop_lease_cannot_stop_another_session(client):
    config = client.get("/api/presets").json()[0]["config"]
    session_id = client.post("/api/sessions", json=config).json()["id"]
    assert client.post("/api/sessions/stop", json={"session_id": "a" * 32}).status_code == 409
    assert client.get("/api/status").json()["active"] is True
    assert client.post("/api/sessions/stop", json={"session_id": session_id}).status_code == 200
    assert client.get("/api/sessions").json()[0]["error"] is None


def test_repeated_output_disconnect_releases_viewer_subscriptions(client):
    for _ in range(15):
        with client.websocket_connect("/api/output/socket") as viewer:
            assert viewer.receive_json()["type"] == "status"
        assert client.get("/api/status").json()["viewers"] == 0
