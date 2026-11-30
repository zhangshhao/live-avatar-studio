"""Native camera/video publisher for unattended local sessions without browser throttling."""

import argparse
import asyncio
import json
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main():
    import cv2
    import httpx
    import websockets
    from websockets.exceptions import ConnectionClosed

    from backend.config import Settings
    from backend.schemas import RenderConfig

    parser = argparse.ArgumentParser()
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--camera", type=int, default=None)
    sources.add_argument("--video", type=Path)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--crop-reference", action="store_true")
    parser.add_argument("--offset", type=float, default=0)
    parser.add_argument("--preset")
    parser.add_argument("--list-presets", action="store_true")
    parser.add_argument("--seconds", type=int, default=0, help="0 means run until EOF or Ctrl+C")
    args = parser.parse_args()
    settings = Settings()
    base = f"http://127.0.0.1:{settings.port}"
    async with httpx.AsyncClient(base_url=base, timeout=15) as client:
        if settings.access_token:
            response = await client.post("/api/login", json={"token": settings.access_token})
            response.raise_for_status()
        presets = (await client.get("/api/presets")).json()
        if args.list_presets:
            print(
                json.dumps(
                    [
                        {"id": p["id"], "name": p["name"], "profile": p["config"]["profile"]}
                        for p in presets
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        config = RenderConfig(width=256, height=384, input_fps=20)
        if args.preset:
            chosen = next((p for p in presets if p["id"] == args.preset), None)
            if chosen is None:
                raise ValueError("Preset not found; use --list-presets to list IDs")
            config = RenderConfig.model_validate(chosen["config"])
        state = (await client.get("/api/status")).json()
        if state["active"]:
            raise RuntimeError(
                "A publisher is already active. Stop it before starting native capture."
            )
        response = await client.post(
            "/api/engine/load",
            json={"profile": config.profile, "pose_control": config.pose_control},
        )
        response.raise_for_status()
        for _ in range(600):
            state = (await client.get("/api/status")).json()
            if state["engine"]["status"] == "ready":
                break
            if state["engine"]["status"] == "error":
                raise RuntimeError(state["engine"]["error"])
            print(state["engine"]["stage"], flush=True)
            await asyncio.sleep(2)
        else:
            raise TimeoutError("Model loading timed out")
        capture = (
            cv2.VideoCapture(str(args.video))
            if args.video
            else cv2.VideoCapture(args.camera or 0, cv2.CAP_DSHOW)
        )
        if not capture.isOpened():
            raise RuntimeError(
                "Cannot open video source. Close other camera apps or verify the video path."
            )
        if args.video and args.offset:
            capture.set(cv2.CAP_PROP_POS_MSEC, args.offset * 1000)
        if not args.video:
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        response = await client.post("/api/sessions", json=config.model_dump())
        response.raise_for_status()
        session = response.json()["id"]
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in client.cookies.items())}
        print(
            f"Native publisher started: {session}. Open {base} to monitor. Ctrl+C stops capture.",
            flush=True,
        )
        started = time.monotonic()
        last_status = 0
        sequence = 0
        try:
            async with websockets.connect(
                base.replace("http", "ws", 1) + "/api/live/" + session, additional_headers=headers
            ) as socket:
                while not args.seconds or time.monotonic() - started < args.seconds:
                    tick = time.monotonic()
                    if tick - last_status > 1:
                        state = (await client.get("/api/status")).json()
                        if state["session_id"] != session:
                            break
                        config = RenderConfig.model_validate(state["config"])
                        last_status = tick
                    ok, image = await asyncio.to_thread(capture.read)
                    if not ok:
                        if args.video and args.loop:
                            capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                            continue
                        break
                    if args.video and args.crop_reference:
                        h, w = image.shape[:2]
                        image = image[round(h * 218 / 640) : round(h * 608 / 640), :w]
                    h, w = image.shape[:2]
                    ratio = max(config.width / w, config.height / h)
                    resized = cv2.resize(image, (round(w * ratio), round(h * ratio)))
                    y = max(0, (resized.shape[0] - config.height) // 2)
                    x = max(0, (resized.shape[1] - config.width) // 2)
                    cropped = resized[y : y + config.height, x : x + config.width]
                    ok, jpeg = cv2.imencode(".jpg", cropped, [cv2.IMWRITE_JPEG_QUALITY, 86])
                    if ok:
                        await socket.send(
                            struct.pack("<Id", sequence, time.time() * 1000) + jpeg.tobytes()
                        )
                        sequence += 1
                    await asyncio.sleep(max(0, 1 / config.input_fps - (time.monotonic() - tick)))
                # Finish before closing the publishing socket so normal EOF is not
                # reported as an unexpected disconnect. Lease guards prevent stopping
                # another session if the operator already switched publishers.
                await client.post("/api/sessions/stop", json={"session_id": session})
        except ConnectionClosed:
            # Operator stop/engine error invalidates this lease and closes the socket.
            # Do not present an intentional stop as an unhandled client exception.
            state = (await client.get("/api/status")).json()
            if state["session_id"] == session:
                raise
        finally:
            capture.release()
            try:
                state = (await client.get("/api/status")).json()
                if state["session_id"] == session:
                    await client.post("/api/sessions/stop", json={"session_id": session})
            except httpx.HTTPError:
                pass
            print(f"Native publisher stopped. Sent {sequence} frames.", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Capture stopped by operator.")
