"""XMAX temporary credentials, bounded leases and retryable cloud cleanup."""
import asyncio
import json
import logging
import re
import time
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .schemas import RenderConfig
from .xmax_upload import upload_image

log = logging.getLogger(__name__)
API = "https://cloud.xmax.22duck.cn/open/api/v1"


class CredentialLogFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        record.msg = re.sub(r"(temporary-api-key/)[^/\s?]+", r"\1[REDACTED]", message)
        record.args = ()
        return True


# httpx INFO logging includes the URL, which contains a temporary key on revoke/status.
logging.getLogger("httpx").addFilter(CredentialLogFilter())


class XmaxStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: RenderConfig
    model: str = Field(default="x2.1-flash", pattern=r"^x2\.1(-flash)?$")
    max_seconds: int = Field(default=120, ge=30, le=28800)
    points_limit: int = Field(default=60, ge=1, le=30000)


class XmaxCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str = Field(min_length=10, max_length=512, repr=False)


class XmaxLeaseManager:
    def __init__(self, settings, hub, client=None):
        self.settings, self.hub = settings, hub
        self.secret_path = settings.data_dir / "xmax-secret.json"
        self.journal_path = settings.data_dir / "xmax-leases.json"
        self.key = settings.xmax_api_key.strip()
        if not self.key and self.secret_path.exists():
            self.key = json.loads(self.secret_path.read_text("utf-8"))["api_key"]
        self.leases = {}
        if self.journal_path.exists():
            self.leases = json.loads(self.journal_path.read_text("utf-8"))
            for lease in self.leases.values():
                lease["closing"] = True
        self.client = client or httpx.AsyncClient(timeout=12, follow_redirects=False)
        self.lock = asyncio.Lock()
        self.task = None
        self.last_cleanup_error = False

    def save(self):
        path = self.journal_path.with_suffix(".tmp")
        path.write_text(json.dumps(self.leases), encoding="utf-8")
        path.replace(self.journal_path)

    def status(self):
        active = self.leases.get(self.hub.session_id)
        return {"configured": bool(self.key), "environment": "china",
                "model": "x2.1-flash", "max_seconds": self.settings.xmax_max_seconds,
                "lease_id": self.hub.session_id if active else None,
                "deadline": active["deadline"] if active else None,
                "pending_cleanup": sum(bool(v.get("closing")) for v in self.leases.values()),
                "cleanup_error": self.last_cleanup_error}

    async def configure(self, key):
        async with self.lock:
            if self.leases:
                raise HTTPException(409, "请先停止云会话并等待回收完成，再更换密钥")
            if not key.startswith("uk-") or any(c.isspace() for c in key):
                raise HTTPException(422, "请输入 XMAX 永久 API Key（uk- 开头）")
            if self.settings.xmax_api_key:
                raise HTTPException(409, "当前密钥来自环境配置，请修改 .env 后重启")
            target = self.secret_path.with_suffix(".tmp")
            target.write_text(json.dumps({"api_key": key}), encoding="utf-8")
            target.replace(self.secret_path)
            self.key = key
            return self.status()

    async def request(self, method, path, *, key=None, body=None):
        try:
            response = await self.client.request(
                method, API + path, headers={"X-Api-Key": key or self.key}, json=body)
            response.raise_for_status()
            value = response.json()
            if value.get("success") is not True:
                # Never reflect upstream messages or URLs containing credentials.
                code = value.get("code")
                hints = {46018: "临时密钥已到期", 46019: "积分额度已用完",
                         46032: "云端并发会话数已达上限"}
                raise HTTPException(502, hints.get(code, f"XMAX 拒绝请求（代码 {code}）"))
            return value.get("data") or {}
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, "XMAX 网络或认证请求失败，请检查密钥、余额及网络") from exc

    async def upload_reference(self, reference_id):
        if not self.key:
            raise HTTPException(409, "尚未配置 XMAX API Key")
        if not re.fullmatch(r"[a-f0-9]{32}", reference_id):
            raise HTTPException(422, "参考图片 ID 无效")
        path = self.settings.data_dir / "references" / (reference_id + ".jpg")
        if not path.is_file():
            raise HTTPException(422, "参考图片不存在")
        if path.stat().st_size > self.settings.max_upload_bytes:
            raise HTTPException(413, "参考图片过大")
        image = await asyncio.to_thread(path.read_bytes)
        payload = await self.request("GET", "/cos/sts")
        return await upload_image(self.client, payload, image)

    async def start(self, value):
        async with self.lock:
            if not self.key:
                raise HTTPException(409, "尚未配置 XMAX API Key，请先在云端页面保存密钥")
            if self.leases:
                raise HTTPException(409, "已有云会话或待回收凭据，请稍后重试")
            if value.config.profile != "xmax":
                raise HTTPException(422, "云会话必须使用 xmax 配置")
            # Upload must succeed before a temporary generation key or local session exists.
            reference_url = (await self.upload_reference(value.config.reference_id)
                             if value.config.reference_id else None)
            duration = min(value.max_seconds, self.settings.xmax_max_seconds)
            local_id = self.hub.start(value.config)
            try:
                data = await self.request("POST", "/temporary-api-key", body={
                    "expireSeconds": duration + 60, "pointsLimit": value.points_limit,
                    "temporaryApiKeySessionLimit": 1})
                token = data.get("temporaryApiKey", "")
                if not isinstance(token, str) or not token.startswith("tk-"):
                    raise HTTPException(502, "XMAX 返回了无效临时凭据")
                self.leases[local_id] = {"key": token, "deadline": time.time() + duration,
                    "seen": time.time(), "session": None, "closing": False,
                    "model": value.model, "expires": time.time() + duration + 60}
                self.save()
                return {"id": local_id, "temporaryApiKey": token,
                        "expireTimestamp": data.get("expireTimestamp"),
                        "deadline": self.leases[local_id]["deadline"],
                        "model": value.model, "environment": "china",
                        "points_limit": value.points_limit, "referencePath": reference_url}
            except BaseException:
                if self.hub.session_id == local_id:
                    self.hub.stop("XMAX 连接准备失败")
                # Any returned credential was persisted before returning to the browser.
                if local_id in self.leases:
                    self.leases[local_id]["closing"] = True
                    self.save()
                raise

    def touch(self, local_id, session=None):
        lease = self.leases.get(local_id)
        if not lease or lease["closing"] or self.hub.session_id != local_id:
            raise ValueError("云会话已结束")
        if time.time() >= lease["deadline"]:
            raise ValueError("云会话已达到运行时限")
        lease["seen"] = time.time()
        if session and lease["session"] != session:
            if lease["session"]:
                raise ValueError("同一凭据不能更换云会话")
            lease["session"] = session
            self.save()

    async def release(self, local_id):
        async with self.lock:
            lease = self.leases.get(local_id)
            if not lease:
                return True
            lease["closing"] = True
            self.save()
            if self.hub.session_id == local_id:
                self.hub.stop()
            # Revoke even if the browser crashed before reporting its session ID.
            ok = True
            if lease["session"]:
                path = "/session/" + quote(lease["session"], safe="")
                try:
                    await self.request("DELETE", path)
                except HTTPException:
                    try:
                        state = await self.request("GET", path + "/status")
                        if state.get("status") not in ("CLOSED", "INACTIVE", "EXPIRED", "TERMINATED"):
                            ok = False
                    except HTTPException:
                        ok = False
            try:
                await self.request("PUT", "/temporary-api-key/" + quote(lease["key"], safe="") + "/inactive")
            except HTTPException:
                try:
                    state = await self.request("GET", "/temporary-api-key/" + quote(lease["key"], safe="") + "/status")
                    if state.get("status") not in ("inactive", "timeout"):
                        ok = False
                except HTTPException:
                    ok = False
            self.last_cleanup_error = not ok
            if ok:
                del self.leases[local_id]
                self.last_cleanup_error = False
                self.save()
            return ok

    async def watch(self):
        retry_at = {}
        while True:
            for local_id, lease in list(self.leases.items()):
                now = time.time()
                due = (lease["closing"] or now >= lease["deadline"] or
                       now - lease["seen"] > 20 or self.hub.session_id != local_id)
                if due and now >= retry_at.get(local_id, 0):
                    try:
                        await self.release(local_id)
                    except Exception:
                        log.error("XMAX cleanup needs retry; credential journal retained")
                    retry_at[local_id] = now + 10
            await asyncio.sleep(1)

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        for local_id in list(self.leases):
            await self.release(local_id)
        await self.client.aclose()
