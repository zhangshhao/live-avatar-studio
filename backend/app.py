import asyncio
import hashlib
import hmac
import io
import logging
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import ROOT, Settings, configure_environment
from .engine import LocalEngine, reference_path
from .schemas import LoadRequest, LoginRequest, PresetInput, RenderConfig, StopRequest
from .storage import Storage
from .streaming import MAX_FRAME_BYTES, StudioHub
from .virtual_camera import VirtualCamera
from .xmax import XmaxCredentials, XmaxLeaseManager, XmaxStart

log = logging.getLogger(__name__)
ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


def create_app(settings: Settings | None = None, engine=None) -> FastAPI:
    settings = settings or Settings()
    if settings.host not in ("127.0.0.1", "localhost", "::1") and len(settings.access_token) < 24:
        raise RuntimeError(
            "监听局域网前，请配置至少 24 字符的 STUDIO_ACCESS_TOKEN 和 HTTPS 反向代理"
        )
    configure_environment(settings)
    cookie_secret = secrets.token_bytes(32)
    control_path = settings.data_dir / "control.token"
    if not control_path.exists():
        control_path.write_text(secrets.token_urlsafe(32), encoding="ascii")
    control_token = control_path.read_text(encoding="ascii").strip()
    login_attempts: dict[str, deque] = defaultdict(deque)
    actions: dict[str, deque] = defaultdict(deque)

    def session_cookie() -> str:
        stamp = str(int(time.time()))
        return stamp + "." + hmac.new(cookie_secret, stamp.encode(), hashlib.sha256).hexdigest()

    def authenticated(cookies) -> bool:
        if not settings.access_token:
            return True
        cookie = cookies.get("studio_session", "")
        try:
            stamp, signature = cookie.split(".", 1)
            if not 0 <= time.time() - int(stamp) <= 12 * 3600:
                return False
            return hmac.compare_digest(
                signature, hmac.new(cookie_secret, stamp.encode(), hashlib.sha256).hexdigest()
            )
        except (ValueError, TypeError):
            return False

    def rate_limit(bucket: dict, key: str, limit: int, window: int = 60):
        now = time.monotonic()
        timestamps = bucket[key]
        while timestamps and timestamps[0] < now - window:
            timestamps.popleft()
        if len(timestamps) >= limit:
            raise HTTPException(429, "操作过于频繁，请稍后重试")
        timestamps.append(now)
        # Single-workstation service, but do not allow an unbounded IP/key dictionary.
        if len(bucket) > 2000:
            for old in list(bucket)[:1000]:
                if not bucket[old] or bucket[old][-1] < now - window:
                    del bucket[old]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.storage = Storage(settings.data_dir / "studio.sqlite3")
        app.state.engine = engine or LocalEngine(settings)
        app.state.camera = VirtualCamera()
        app.state.hub = StudioHub(app.state.engine, app.state.storage, settings.session_max_seconds)
        app.state.hub.virtual_camera = app.state.camera
        app.state.hub.task = asyncio.create_task(app.state.hub.run())
        app.state.xmax = XmaxLeaseManager(settings, app.state.hub)
        app.state.xmax.task = asyncio.create_task(app.state.xmax.watch())
        try:
            yield
        finally:
            await app.state.xmax.close()
            app.state.camera.stop()
            await app.state.hub.close()
            app.state.storage.close()

    app = FastAPI(
        title="Live Avatar Studio",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    from urllib.parse import urlparse

    hosts = {"localhost", "127.0.0.1", "[::1]", "testserver"}
    hosts.update(urlparse(origin).hostname for origin in settings.origins)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(hosts))

    @app.middleware("http")
    async def security(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and origin
            and origin.rstrip("/") not in settings.origins
        ):
            return JSONResponse({"detail": "来源不受信任"}, status_code=403)
        protected = request.url.path.startswith(("/api/", "/media/")) and request.url.path not in (
            "/api/health",
            "/api/auth",
            "/api/login",
            "/api/admin/shutdown",
        )
        if protected and not authenticated(request.cookies):
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        if request.method == "POST" and request.url.path != "/api/login":
            try:
                rate_limit(actions, request.client.host if request.client else "local", 120)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        if request.url.path == "/xmax":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
                "media-src 'self' blob:; worker-src 'self' blob:; "
                "connect-src 'self' https://cloud.xmax.22duck.cn https://*.myqcloud.com "
                "https://*.qcloud.com wss://*.qcloud.com https://*.tencent-cloud.com "
                "wss://*.tencent-cloud.com https://*.tencent.com wss://*.tencent.com "
                "https://*.qq.com wss://*.qq.com "
                "https://*.agora.io wss://*.agora.io https://*.agora.cn wss://*.agora.cn "
                "https://*.sd-rtn.com wss://*.sd-rtn.com https://*.agoralab.co wss://*.agoralab.co; "
                "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
            )
        if request.url.path.startswith(("/api/", "/media/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path == "/api/xmax/credentials":
            return JSONResponse({"detail": "API Key 格式或长度无效"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(ValueError)
    async def invalid_value(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/health")
    async def health():
        return {"ok": True, "service": "live-avatar-studio", "version": "0.1.0"}

    @app.get("/api/auth")
    async def auth(request: Request):
        return {
            "authenticated": authenticated(request.cookies),
            "required": bool(settings.access_token),
        }

    @app.post("/api/login")
    async def login(value: LoginRequest, request: Request):
        rate_limit(login_attempts, request.client.host if request.client else "local", 10)
        if settings.access_token and not hmac.compare_digest(value.token, settings.access_token):
            raise HTTPException(401, "访问口令不正确")
        response = JSONResponse({"ok": True})
        response.set_cookie(
            "studio_session",
            session_cookie(),
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            max_age=12 * 3600,
        )
        return response

    @app.post("/api/logout")
    async def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie("studio_session")
        return response

    @app.post("/api/admin/shutdown")
    async def shutdown(request: Request):
        supplied = request.headers.get("x-studio-control", "")
        if (
            not request.client
            or request.client.host not in ("127.0.0.1", "::1", "testclient")
            or not hmac.compare_digest(supplied, control_token)
        ):
            raise HTTPException(403, "仅允许本机管理脚本关闭服务")
        callback = getattr(app.state, "shutdown_callback", None)
        if callback is None:
            raise HTTPException(409, "当前运行方式不支持脚本关闭")
        app.state.hub.stop()

        async def later():
            await asyncio.sleep(0.2)
            callback()

        asyncio.create_task(later())
        return {"ok": True}

    @app.get("/api/status")
    async def status():
        return {**app.state.hub.status(), "virtual_camera": app.state.camera.report()}

    @app.get("/api/metrics", response_class=PlainTextResponse)
    async def metrics():
        state = app.state.hub.status()
        lines = [
            "# TYPE studio_session_active gauge",
            f"studio_session_active {int(state['active'])}",
        ]
        for name in ["frames", "attempted", "rejected", "dropped", "inference_ms", "fps", "queue_ms", "vram_allocated_mb"]:
            lines.extend(
                [f"# TYPE studio_{name} gauge", f"studio_{name} {state['metrics'].get(name, 0)}"]
            )
        return "\n".join(lines) + "\n"

    @app.post("/api/engine/load", status_code=202)
    async def load(value: LoadRequest):
        if value.profile == "turbo" and value.pose_control:
            raise HTTPException(422, "极速模式不支持姿态控制")
        await app.state.hub.load(value.profile, value.pose_control)
        return app.state.engine.report()

    @app.post("/api/engine/unload")
    async def unload():
        hub = app.state.hub
        if hub.session_id or (hub.load_task and not hub.load_task.done()):
            raise HTTPException(409, "请先停止生成并等待模型加载结束")
        if hub.engine.report()["status"] == "unloading":
            raise HTTPException(409, "模型正在卸载，请稍后重试")
        hub.engine.status = "unloading"
        await asyncio.get_running_loop().run_in_executor(hub.executor, hub.engine.unload)
        return {"ok": True}

    @app.post("/api/sessions", status_code=201)
    async def start(config: RenderConfig):
        if config.profile == "xmax":
            raise HTTPException(422, "请使用 XMAX 云会话入口")
        if (
            config.reference_id
            and not reference_path(settings.data_dir, config.reference_id).is_file()
        ):
            raise HTTPException(422, "参考图片不存在")
        return {"id": app.state.hub.start(config)}

    @app.post("/api/sessions/stop")
    async def stop(value: StopRequest | None = None):
        if value is not None and value.session_id != app.state.hub.session_id:
            raise HTTPException(409, "该采集会话已结束，未影响其他会话")
        local_id = app.state.hub.session_id
        app.state.hub.stop()
        if local_id:
            await app.state.xmax.release(local_id)
        return {"ok": True}

    @app.put("/api/session/config")
    async def update(config: RenderConfig):
        if config.profile == "xmax" or app.state.hub.config.profile == "xmax":
            raise HTTPException(422, "请使用 XMAX 会话的角色更新入口")
        if (
            config.reference_id
            and not reference_path(settings.data_dir, config.reference_id).is_file()
        ):
            raise HTTPException(422, "参考图片不存在")
        app.state.hub.update(config)
        return {"ok": True}

    @app.get("/api/sessions")
    async def sessions():
        return app.state.storage.sessions()

    @app.get("/api/presets")
    async def presets():
        return app.state.storage.presets()

    @app.post("/api/presets", status_code=201)
    async def save_preset(value: PresetInput):
        return app.state.storage.save_preset(value)

    @app.put("/api/presets/{preset_id}")
    async def update_preset(preset_id: str, value: PresetInput):
        if not ID_PATTERN.fullmatch(preset_id):
            raise HTTPException(404)
        if not any(p["id"] == preset_id for p in app.state.storage.presets()):
            raise HTTPException(404, "预设不存在")
        return app.state.storage.save_preset(value, preset_id)

    @app.delete("/api/presets/{preset_id}")
    async def delete_preset(preset_id: str):
        if not app.state.storage.delete_preset(preset_id):
            raise HTTPException(404, "预设不存在")
        return {"ok": True}

    @app.post("/api/references", status_code=201)
    async def upload_reference(file: UploadFile):
        raw = bytearray()
        try:
            while chunk := await file.read(64 * 1024):
                raw.extend(chunk)
                if len(raw) > settings.max_upload_bytes:
                    raise HTTPException(413, "图片不能超过 10MB")
            if len(list((settings.data_dir / "references").glob("*.jpg"))) >= 1000:
                raise HTTPException(409, "参考图库已满（1000 张），请清理 data/references")

            def decode_and_store():
                with Image.open(io.BytesIO(raw)) as image:
                    if image.width * image.height > 16_000_000:
                        raise ValueError("图片像素不能超过 1600 万")
                    image.load()
                    normalized = ImageOps.exif_transpose(image).convert("RGB")
                    normalized.thumbnail((1536, 1536))
                    image_id = uuid.uuid4().hex
                    normalized.save(reference_path(settings.data_dir, image_id), "JPEG", quality=95)
                    return {
                        "id": image_id,
                        "url": f"/media/references/{image_id}.jpg",
                        "width": normalized.width,
                        "height": normalized.height,
                    }

            try:
                return await asyncio.to_thread(decode_and_store)
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise HTTPException(422, "无法读取该图片，请上传 JPEG、PNG 或 WebP") from exc
        finally:
            await file.close()

    @app.get("/media/{category}/{filename}")
    async def media(category: str, filename: str):
        if category not in ("references", "snapshots") or not re.fullmatch(
            r"[a-f0-9]{32}\.jpg", filename
        ):
            raise HTTPException(404)
        path = settings.data_dir / category / filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/jpeg")

    @app.post("/api/snapshot", status_code=201)
    async def snapshot():
        output = app.state.hub.last_output
        if output is None:
            raise HTTPException(409, "还没有生成画面")
        image_id = uuid.uuid4().hex
        await asyncio.to_thread(
            (settings.data_dir / "snapshots" / f"{image_id}.jpg").write_bytes, output
        )
        return {"url": f"/media/snapshots/{image_id}.jpg"}

    @app.post("/api/virtual-camera/start")
    async def start_camera():
        if not app.state.hub.session_id:
            raise HTTPException(409, "请先开始生成")
        config = app.state.hub.config
        app.state.camera.start(config.width, config.height)
        return app.state.camera.report()

    @app.post("/api/virtual-camera/stop")
    async def stop_camera():
        await asyncio.to_thread(app.state.camera.stop)
        return app.state.camera.report()

    async def authorize_socket(socket: WebSocket) -> bool:
        origin = socket.headers.get("origin")
        if (origin and origin.rstrip("/") not in settings.origins) or not authenticated(
            socket.cookies
        ):
            await socket.close(code=1008, reason="访问未授权或来源不受信任")
            return False
        return True

    async def send_queue(socket: WebSocket, queue: asyncio.Queue):
        while True:
            item = await queue.get()
            if isinstance(item, bytes):
                await socket.send_bytes(item)
            else:
                await socket.send_json(item)

    @app.websocket("/api/output/socket")
    async def output_socket(socket: WebSocket):
        if not await authorize_socket(socket):
            return
        await socket.accept()
        hub = app.state.hub
        queue = hub.subscribe()

        async def receive():
            while True:
                message = await socket.receive()
                if message["type"] == "websocket.disconnect":
                    return

        sender = asyncio.create_task(send_queue(socket, queue))
        receiver = asyncio.create_task(receive())
        try:
            await asyncio.wait([sender, receiver], return_when=asyncio.FIRST_COMPLETED)
        finally:
            hub.viewers.discard(queue)
            sender.cancel()
            receiver.cancel()
            # A disconnect can cancel this handler while child tasks are still exiting.
            # Shield cleanup so cancelled tasks never outlive the viewer subscription.
            with anyio.CancelScope(shield=True):
                await asyncio.gather(sender, receiver, return_exceptions=True)

    @app.websocket("/api/live/{session_id}")
    async def live_socket(socket: WebSocket, session_id: str):
        if not await authorize_socket(socket):
            return
        hub = app.state.hub
        if hub.config.profile == "xmax" or session_id != hub.session_id or hub.publisher_connected:
            await socket.close(code=1008, reason="会话不存在或已有采集端")
            return
        await socket.accept()
        hub.publisher_connected = True
        try:
            while True:
                packet = await socket.receive_bytes()
                if len(packet) > MAX_FRAME_BYTES:
                    await socket.close(code=1009, reason="帧过大")
                    break
                try:
                    hub.submit(session_id, packet)
                except ValueError:
                    await socket.close(code=1008, reason="输入数据无效或会话已结束")
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            if hub.session_id == session_id:
                hub.stop("采集端已断开")

    @app.get("/api/xmax/status")
    async def xmax_status():
        return app.state.xmax.status()

    @app.get("/api/xmax/references")
    async def xmax_references():
        files = [p for p in (settings.data_dir / "references").glob("*.jpg") if ID_PATTERN.fullmatch(p.stem)]
        files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return [{"id": path.stem, "url": f"/media/references/{path.name}"} for path in files[:100]]

    @app.post("/api/xmax/reference/{reference_id}")
    async def xmax_reference_upload(reference_id: str):
        rate_limit(actions, "xmax-reference-upload", 10)
        cloud = app.state.xmax
        async with cloud.lock:
            return {"url": await cloud.upload_reference(reference_id)}

    @app.post("/api/xmax/credentials")
    async def xmax_credentials(value: XmaxCredentials):
        return await app.state.xmax.configure(value.api_key.strip())

    @app.post("/api/xmax/start", status_code=201)
    async def xmax_start(value: XmaxStart):
        rate_limit(actions, "xmax-keys", 5)
        ref = value.config.reference_id
        if ref and not reference_path(settings.data_dir, ref).is_file():
            raise HTTPException(422, "参考图片不存在")
        return await app.state.xmax.start(value)

    @app.put("/api/xmax/{local_id}/config")
    async def xmax_config(local_id: str, config: RenderConfig):
        app.state.xmax.touch(local_id)
        current = app.state.hub.config
        if config.profile != "xmax" or (config.width, config.height) != (current.width, current.height):
            raise HTTPException(422, "更新角色时不能改变引擎或画幅")
        if config.reference_id and not reference_path(settings.data_dir, config.reference_id).is_file():
            raise HTTPException(422, "参考图片不存在")
        app.state.hub.config = config
        return {"ok": True}

    @app.post("/api/xmax/{local_id}/stop")
    async def xmax_stop(local_id: str):
        released = await app.state.xmax.release(local_id)
        return {"ok": released, "pending_cleanup": not released}

    @app.websocket("/api/xmax/live/{local_id}")
    async def xmax_live(socket: WebSocket, local_id: str):
        if not await authorize_socket(socket):
            return
        hub, cloud = app.state.hub, app.state.xmax
        if local_id != hub.session_id or hub.config.profile != "xmax" or hub.publisher_connected:
            await socket.close(code=1008, reason="云会话不存在或已有采集端")
            return
        await socket.accept()
        hub.publisher_connected = True
        try:
            while True:
                msg = await socket.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                cloud.touch(local_id)
                if msg.get("bytes") is not None:
                    hub.submit_cloud(local_id, msg["bytes"])
                elif msg.get("text"):
                    import json
                    if len(msg["text"]) > 4096:
                        raise ValueError("控制数据过大")
                    data = json.loads(msg["text"])
                    sid = data.get("session_id")
                    if sid is not None:
                        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
                            raise ValueError("云会话标识无效")
                        cloud.touch(local_id, sid)
                    await socket.send_json({"type": "pulse", "deadline": cloud.leases[local_id]["deadline"]})
        except (WebSocketDisconnect, RuntimeError):
            pass
        except (ValueError, KeyError, TypeError):
            await socket.close(code=1008, reason="云会话或画面数据无效")
        finally:
            with anyio.CancelScope(shield=True):
                await cloud.release(local_id)

    dist = ROOT / "frontend" / "dist"

    @app.get("/{path:path}")
    async def frontend(path: str):
        if path.startswith(("api/", "media/")):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if candidate.is_relative_to(dist.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        if path and path not in ("output", "xmax"):
            raise HTTPException(404)
        if not (dist / "index.html").is_file():
            return PlainTextResponse(
                "前端未构建，请先执行 frontend 目录下的 npm run build", status_code=503
            )
        return FileResponse(dist / "index.html")

    return app
