"""HTTPS reference upload using XMAX STS and the documented COS signature scheme."""
import hashlib
import hmac
import re
import time
import uuid
from urllib.parse import quote

import httpx
from fastapi import HTTPException


def cos_authorization(secret_id, secret_key, path, headers, now):
    """COS XML HMAC-SHA1; credentials are sent only in request headers."""
    key_time = f"{int(now) - 60};{int(now) + 300}"
    names = sorted(headers)
    canonical = "&".join(f"{name}={quote(headers[name], safe='')}" for name in names)
    http_string = f"put\n{path}\n\n{canonical}\n"
    string_to_sign = f"sha1\n{key_time}\n{hashlib.sha1(http_string.encode()).hexdigest()}\n"
    sign_key = hmac.new(secret_key.encode(), key_time.encode(), hashlib.sha1).hexdigest()
    signature = hmac.new(sign_key.encode(), string_to_sign.encode(), hashlib.sha1).hexdigest()
    return (f"q-sign-algorithm=sha1&q-ak={secret_id}&q-sign-time={key_time}"
            f"&q-key-time={key_time}&q-header-list={';'.join(names)}"
            f"&q-url-param-list=&q-signature={signature}")


async def upload_image(client, payload, image):
    """Restrict destinations to the COS bucket returned by the authenticated STS API."""
    try:
        bucket, region, prefix = payload["bucket"], payload["region"], payload["prefix"]
        credentials = payload["credentials"]
        secret_id, secret_key, token = (credentials[name] for name in
                                       ("accessKeyId", "secretAccessKey", "sessionToken"))
        if not all(isinstance(value, str) and value for value in
                   (bucket, region, prefix, secret_id, secret_key, token)):
            raise ValueError()
        if (not re.fullmatch(r"[a-z0-9-]+-\d+", bucket)
                or not re.fullmatch(r"[a-z0-9-]+", region)
                or prefix.startswith("/") or ".." in prefix.split("/")
                or any(char in prefix for char in "?#\\\r\n")):
            raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, "XMAX 参考图上传凭据无效，未启动新的生成会话") from exc
    host = f"{bucket}.cos.{region}.myqcloud.com"
    object_key = prefix.rstrip("/") + f"/{uuid.uuid4().hex}.jpg"
    path = "/" + quote(object_key, safe="/~")
    headers = {"host": host, "content-type": "image/jpeg", "x-cos-security-token": token}
    headers["authorization"] = cos_authorization(secret_id, secret_key, path, headers, time.time())
    url = "https://" + host + path
    try:
        response = await client.put(url, headers=headers, content=image, timeout=20)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # Do not expose COS response bodies, signature headers, or temporary credentials.
        raise HTTPException(502, "参考图上传到 XMAX 存储失败，未启动新的生成会话；请检查网络后重试") from exc
    return url
