import hashlib
import hmac
import io
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from backend.app import create_app
from backend.config import Settings
from backend.xmax import XmaxStart
from backend.xmax_upload import upload_image
from tests.test_api import TestEngine
from tests.test_xmax import cloud_config, service  # noqa: F401


def storage_payload():
    return {"bucket": "reference-123", "region": "ap-nanjing", "prefix": "open/user/",
            "credentials": {"accessKeyId": "test-id", "secretAccessKey": "secret",
                            "sessionToken": "session-token"}}


async def test_https_upload_signature_and_destination():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        url = await upload_image(client, storage_payload(), b"jpeg-image")
    request = requests[0]
    assert url.startswith("https://reference-123.cos.ap-nanjing.myqcloud.com/open/user/")
    assert request.content == b"jpeg-image"
    values = parse_qs(request.headers["authorization"])
    assert values["q-ak"] == ["test-id"]
    key_time = values["q-key-time"][0]
    canonical = ("content-type=image%2Fjpeg&host=reference-123.cos.ap-nanjing.myqcloud.com"
                 "&x-cos-security-token=session-token")
    plain = f"put\n{request.url.path}\n\n{canonical}\n"
    digest = hashlib.sha1(plain.encode()).hexdigest()
    key = hmac.new(b"secret", key_time.encode(), hashlib.sha1).hexdigest()
    expected = hmac.new(key.encode(), f"sha1\n{key_time}\n{digest}\n".encode(), hashlib.sha1).hexdigest()
    assert values["q-signature"] == [expected]
    assert "secret" not in url and "session-token" not in url


@pytest.mark.parametrize("change", [{"bucket": "127.0.0.1:1"}, {"prefix": "../escape/"},
                                    {"region": "ap-nanjing.evil.test"}, {"credentials": {}}])
async def test_invalid_storage_target_never_sends_request(change):
    def forbidden(request):
        pytest.fail("invalid storage target reached the network")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(HTTPException) as exc:
            await upload_image(client, {**storage_payload(), **change}, b"image")
    assert exc.value.status_code == 502


async def test_upload_failure_hides_credentials():
    def failed(request):
        return httpx.Response(403, text="secret session-token upstream detail")

    async with httpx.AsyncClient(transport=httpx.MockTransport(failed)) as client:
        with pytest.raises(HTTPException) as exc:
            await upload_image(client, storage_payload(), b"image")
    assert "secret" not in exc.value.detail
    assert "session-token" not in exc.value.detail


async def test_reference_failure_never_creates_generation_key_or_local_session(service):  # noqa: F811
    cloud, calls = service
    reference_id = "a" * 32
    directory = cloud.settings.data_dir / "references"
    directory.mkdir(exist_ok=True)
    (directory / (reference_id + ".jpg")).write_bytes(b"image")
    with pytest.raises(HTTPException):
        await cloud.start(XmaxStart(config=cloud_config(reference_id=reference_id)))
    assert [(r.method, r.url.path) for r in calls] == [("GET", "/open/api/v1/cos/sts")]
    assert not cloud.leases and not cloud.hub.session_id


async def test_reference_upload_finishes_before_generation_key(service, monkeypatch):  # noqa: F811
    cloud, _ = service
    order = []
    original = cloud.request

    async def uploaded(reference_id):
        order.append("uploaded")
        return "https://reference-123.cos.ap-nanjing.myqcloud.com/image.jpg"

    async def request(method, path, **kwargs):
        assert order == ["uploaded"]
        return await original(method, path, **kwargs)

    monkeypatch.setattr(cloud, "upload_reference", uploaded)
    monkeypatch.setattr(cloud, "request", request)
    result = await cloud.start(XmaxStart(config=cloud_config(reference_id="a" * 32)))
    assert result["referencePath"].startswith("https://")
    monkeypatch.setattr(cloud, "request", original)


def test_reference_endpoint_uploads_existing_image_and_rejects_unknown(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", model_cache=tmp_path / "models",
                        xmax_api_key="uk-test-upload-key")
    with TestClient(create_app(settings, TestEngine())) as client:
        image = io.BytesIO()
        Image.new("RGB", (64, 64), "green").save(image, "JPEG")
        reference_id = client.post("/api/references", files={"file": ("image.jpg", image.getvalue(), "image/jpeg")}).json()["id"]
        cloud = client.app.state.xmax
        original_client = cloud.client

        async def request(method, path, **kwargs):
            assert method == "GET" and path == "/cos/sts"
            return storage_payload()

        monkeypatch.setattr(cloud, "request", request)
        cloud.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        response = client.post("/api/xmax/reference/" + reference_id)
        assert response.status_code == 200 and response.json()["url"].startswith("https://")
        assert client.post("/api/xmax/reference/" + "b" * 32).status_code == 422
        assert client.post("/api/xmax/reference/invalid").status_code == 422
        assert not cloud.leases and not cloud.hub.session_id
        client.portal.call(cloud.client.aclose)
        cloud.client = original_client
