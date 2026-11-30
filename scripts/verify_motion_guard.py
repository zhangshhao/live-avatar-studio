"""Exercise real GPU sessions: blank/UI rejection, clear-on-stop, human recovery."""

import argparse
import asyncio
import json
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main():
    import cv2
    import httpx
    import numpy as np
    import websockets

    from backend.config import Settings

    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, required=True)
    args = parser.parse_args()
    settings = Settings()
    base = f"http://127.0.0.1:{settings.port}"
    cap = cv2.VideoCapture(str(args.video))
    frames = {}
    for label, offset in [("human", 90), ("wechat", 180)]:
        cap.set(cv2.CAP_PROP_POS_MSEC, offset * 1000)
        ok, bgr = cap.read()
        if not ok:
            raise RuntimeError(f"Cannot decode {offset}s")
        frames[label] = cv2.imencode(".jpg", bgr[218:608, :288])[1].tobytes()
    cap.release()
    frames["blank"] = cv2.imencode(".jpg", np.zeros((384, 256, 3), np.uint8))[1].tobytes()
    report = {"test": "actual-motion-invalid-source-and-recovery", "cases": []}
    async with httpx.AsyncClient(base_url=base, timeout=20) as client:
        if settings.access_token:
            (
                await client.post("/api/login", json={"token": settings.access_token})
            ).raise_for_status()
        state = (await client.get("/api/status")).json()
        if state["active"]:
            raise RuntimeError("An active publisher exists; stop the test source first")
        presets = (await client.get("/api/presets")).json()
        config = next(p["config"] for p in presets if p["config"]["profile"] == "motion")
        config.update(width=256, height=384)
        (await client.post("/api/engine/load", json={"profile": "motion"})).raise_for_status()
        for _ in range(120):
            state = (await client.get("/api/status")).json()
            if state["engine"]["status"] == "ready":
                break
            if state["engine"]["status"] == "error":
                raise RuntimeError(str(state["engine"]))
            await asyncio.sleep(1)
        cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        for label in ("blank", "wechat", "human", "human_then_wechat"):
            response = await client.post("/api/sessions", json=config)
            response.raise_for_status()
            session = response.json()["id"]
            started = time.monotonic()
            frames_before_switch = None
            try:
                async with websockets.connect(
                    base.replace("http", "ws") + "/api/live/" + session,
                    additional_headers={"Cookie": cookie},
                ) as socket:
                    for seq in range(140):
                        if label == "human_then_wechat":
                            source_label = "human" if frames_before_switch is None else "wechat"
                        else:
                            source_label = label
                        await socket.send(
                            struct.pack("<Id", seq, time.time() * 1000) + frames[source_label]
                        )
                        await asyncio.sleep(0.05)
                        state = (await client.get("/api/status")).json()
                        if (
                            label == "human_then_wechat"
                            and frames_before_switch is None
                            and state["metrics"]["frames"] >= 12
                        ):
                            frames_before_switch = state["metrics"]["frames"]
                        if label == "human" and state["metrics"]["frames"] >= 12:
                            break
                        if not state["active"]:
                            break
                    if label == "human":
                        await client.post("/api/sessions/stop", json={"session_id": session})
                if label != "human":
                    assert not state["active"], state
                    if frames_before_switch is None:
                        assert state["metrics"]["frames"] == 0, state
                    else:
                        assert state["metrics"]["frames"] >= frames_before_switch, state
                    assert state["metrics"]["rejected"] == 30, state
                    assert (await client.post("/api/snapshot")).status_code == 409
                else:
                    assert state["metrics"]["frames"] >= 12 and state["metrics"]["rejected"] == 0, (
                        state
                    )
                report["cases"].append(
                    {
                        "input": label,
                        "frames_before_source_switch": frames_before_switch,
                        "seconds": round(time.monotonic() - started, 3),
                        "metrics": state["metrics"],
                        "last_error": state["error"],
                        "active": state["active"],
                    }
                )
                print(label, "PASS", flush=True)
            finally:
                await client.post("/api/sessions/stop", json={"session_id": session})
    (ROOT / "work/motion-guard-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    asyncio.run(main())
