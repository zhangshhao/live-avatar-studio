"""Exercise the real server/GPU over HTTP + WebSocket for a bounded duration."""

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
    import numpy as np
    import websockets

    from backend.config import ROOT
    from backend.schemas import RenderConfig

    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    frames = []
    capture = cv2.VideoCapture(args.video)
    for index in range(120):
        capture.set(cv2.CAP_PROP_POS_MSEC, (1 + index / 12) * 1000)
        ok, image = capture.read()
        if not ok:
            break
        image = image[245:610, 8:282]
        ok, jpeg = cv2.imencode(".jpg", image)
        if ok:
            frames.append(jpeg.tobytes())
    capture.release()
    if not frames:
        raise RuntimeError("No source frames decoded")
    config = RenderConfig(width=256, height=384, input_fps=20)
    base = args.base.rstrip("/")
    async with httpx.AsyncClient(base_url=base, timeout=20) as client:
        response = await client.post(
            "/api/engine/load", json={"profile": "turbo", "pose_control": False}
        )
        response.raise_for_status()
        for _ in range(240):
            status = (await client.get("/api/status")).json()
            if status["engine"]["status"] == "ready":
                break
            if status["engine"]["status"] == "error":
                raise RuntimeError(status["engine"]["error"])
            await asyncio.sleep(1)
        else:
            raise TimeoutError("Engine loading timed out")
        response = await client.post("/api/sessions", json=config.model_dump())
        response.raise_for_status()
        session_id = response.json()["id"]
        url = base.replace("http", "ws", 1)
        results = {
            "test": "actual-local-gpu-streaming",
            "seconds_requested": args.seconds,
            "frames_sent": 0,
            "frames_received": 0,
            "errors": [],
            "samples": [],
        }
        started = time.monotonic()
        health_latencies = []
        end_to_end = []
        try:
            async with (
                websockets.connect(url + "/api/output/socket", max_size=4 * 1024**2) as viewer,
                websockets.connect(url + "/api/live/" + session_id) as publisher,
            ):

                async def produce():
                    sequence = 0
                    while time.monotonic() - started < args.seconds:
                        await publisher.send(
                            struct.pack("<Id", sequence, time.time() * 1000)
                            + frames[sequence % len(frames)]
                        )
                        sequence += 1
                        results["frames_sent"] = sequence
                        await asyncio.sleep(0.05)

                async def consume():
                    while time.monotonic() - started < args.seconds:
                        try:
                            message = await asyncio.wait_for(viewer.recv(), 20)
                        except TimeoutError:
                            results["errors"].append("No generated output for 20 seconds")
                            continue
                        if isinstance(message, bytes):
                            _, captured, _ = struct.unpack_from("<IdI", message)
                            results["frames_received"] += 1
                            if time.monotonic() - started > 20:
                                end_to_end.append(time.time() * 1000 - captured)
                        else:
                            item = json.loads(message)
                            if item.get("type") == "status" and item["data"].get("error"):
                                results["errors"].append(item["data"]["error"])

                async def monitor():
                    while time.monotonic() - started < args.seconds:
                        before = time.monotonic()
                        health = await client.get("/api/health")
                        health.raise_for_status()
                        health_latencies.append((time.monotonic() - before) * 1000)
                        state = (await client.get("/api/status")).json()
                        results["samples"].append(
                            {"elapsed": round(time.monotonic() - started), **state["metrics"]}
                        )
                        if not state["active"]:
                            raise RuntimeError("Generation session stopped unexpectedly")
                        print(
                            json.dumps(
                                {
                                    "elapsed": round(time.monotonic() - started),
                                    "frames_received": results["frames_received"],
                                    "fps": state["metrics"]["fps"],
                                    "vram_mb": state["metrics"].get("vram_allocated_mb"),
                                    "health_ms": round(health_latencies[-1], 1),
                                }
                            ),
                            flush=True,
                        )
                        await asyncio.sleep(15)

                tasks = [
                    asyncio.create_task(produce()),
                    asyncio.create_task(consume()),
                    asyncio.create_task(monitor()),
                ]
                try:
                    await asyncio.wait_for(asyncio.gather(*tasks), timeout=args.seconds + 25)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                state = (await client.get("/api/status")).json()
                results["final_metrics"] = state["metrics"]
                await client.post("/api/sessions/stop", json={"session_id": session_id})
        finally:
            await client.post("/api/sessions/stop")
        results["elapsed_seconds"] = round(time.monotonic() - started, 1)
        results["health_p95_ms"] = (
            round(float(np.percentile(health_latencies, 95)), 1) if health_latencies else None
        )
        results["end_to_end_p50_ms"] = (
            round(float(np.percentile(end_to_end, 50)), 1) if end_to_end else None
        )
        results["end_to_end_p95_ms"] = (
            round(float(np.percentile(end_to_end, 95)), 1) if end_to_end else None
        )
        results["passed"] = not results["errors"] and results["frames_received"] > args.seconds * 5
        output = ROOT / "work" / "soak-report.json"
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            json.dumps({k: v for k, v in results.items() if k != "samples"}, ensure_ascii=False),
            flush=True,
        )
        if not results["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
