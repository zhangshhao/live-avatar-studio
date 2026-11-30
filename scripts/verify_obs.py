"""Record this project's isolated portable OBS profile and verify the real source.

Requires tools/obs running with profile + scene collection LiveAvatar and its
local authenticated WebSocket configuration. Does not install system drivers.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main():
    import cv2
    import httpx
    import websockets

    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=15)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 300:
        raise ValueError("Duration must be 5–300 seconds")
    config_path = ROOT / "tools/obs/config/obs-studio/plugin_config/obs-websocket/config.json"
    cfg = json.loads(config_path.read_text(encoding="utf8"))
    report = {
        "test": "actual-isolated-obs-browser-source-recording",
        "seconds": args.seconds,
        "audio": "disabled in isolated profile",
        "not_tested": ["live platform push", "physical virtual camera driver"],
    }
    async with websockets.connect(f"ws://127.0.0.1:{cfg['server_port']}") as ws:
        hello = json.loads(await ws.recv())["d"]
        identify = {"rpcVersion": 1}
        auth = hello["authentication"]
        secret = base64.b64encode(
            hashlib.sha256((cfg["server_password"] + auth["salt"]).encode()).digest()
        ).decode()
        identify["authentication"] = base64.b64encode(
            hashlib.sha256((secret + auth["challenge"]).encode()).digest()
        ).decode()
        await ws.send(json.dumps({"op": 1, "d": identify}))
        assert json.loads(await ws.recv())["op"] == 2

        async def call(kind, data=None):
            ident = uuid.uuid4().hex
            await ws.send(
                json.dumps(
                    {
                        "op": 6,
                        "d": {"requestType": kind, "requestId": ident, "requestData": data or {}},
                    }
                )
            )
            while True:
                response = json.loads(await asyncio.wait_for(ws.recv(), 10))
                if response["op"] == 7 and response["d"]["requestId"] == ident:
                    if not response["d"]["requestStatus"]["result"]:
                        raise RuntimeError(str(response["d"]["requestStatus"]))
                    return response["d"].get("responseData", {})

        assert (await call("GetProfileList"))["currentProfileName"] == "LiveAvatar", (
            "Refusing to change another OBS profile"
        )
        assert (await call("GetSceneCollectionList"))[
            "currentSceneCollectionName"
        ] == "LiveAvatar", "Refusing to change another scene collection"
        if (await call("GetRecordStatus"))["outputActive"]:
            raise RuntimeError("OBS is already recording; leave the existing recording intact")
        report["obs_version"] = (await call("GetVersion"))["obsVersion"]
        await call(
            "SetInputSettings",
            {
                "inputName": "Live Avatar Output",
                "inputSettings": {
                    "url": "http://127.0.0.1:8765/output?layout=split",
                    "width": 256,
                    "height": 768,
                    "fps": 30,
                },
                "overlay": True,
            },
        )
        await call("SetCurrentProgramScene", {"sceneName": "Avatar"})
        report["before"] = await call("GetStats")
        recording_started = False
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                await call("StartRecord")
                await asyncio.sleep(1)
                recording_started = (await call("GetRecordStatus"))["outputActive"]
                if not recording_started:
                    raise RuntimeError(
                        "OBS did not start recording; close its configuration wizard"
                    )
                print("OBS is recording actual generated browser source.", flush=True)
                report["studio_samples"] = []
                start = time.monotonic()
                while time.monotonic() - start < args.seconds:
                    await asyncio.sleep(min(5, max(0.1, args.seconds - (time.monotonic() - start))))
                    state = (await client.get("http://127.0.0.1:8765/api/status")).json()
                    if not state["active"]:
                        raise RuntimeError("Generation stopped during OBS test")
                    report["studio_samples"].append(state["metrics"])
            finally:
                if recording_started:
                    report["recording"] = await call("StopRecord")
        report["after"] = await call("GetStats")
        screenshot = await call(
            "GetSourceScreenshot",
            {"sourceName": "Avatar", "imageFormat": "png", "imageWidth": 256, "imageHeight": 768},
        )
        (ROOT / "work/obs-source.png").write_bytes(
            base64.b64decode(screenshot["imageData"].split(",", 1)[1])
        )
    path = Path(report["recording"]["outputPath"])
    video = cv2.VideoCapture(str(path))
    fps = video.get(cv2.CAP_PROP_FPS)
    frames = 0
    changed = 0
    previous = None
    while True:
        ok, image = video.read()
        if not ok:
            break
        if previous is not None and float(cv2.absdiff(previous, image).mean()) > 0.25:
            changed += 1
        previous = image
        frames += 1
    video.release()
    assert frames >= args.seconds * 25, f"Incomplete recording: {frames} frames"
    assert changed >= frames * 0.5, f"Output appears frozen: {changed}/{frames} changed"
    report["decoded_recording"] = {
        "frames": frames,
        "fps": fps,
        "seconds": frames / fps,
        "changed_frames": changed,
        "width": int(previous.shape[1]),
        "height": int(previous.shape[0]),
    }
    report["render_skipped_delta"] = (
        report["after"]["renderSkippedFrames"] - report["before"]["renderSkippedFrames"]
    )
    report["passed"] = True
    (ROOT / "work/obs-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "studio_samples"},
            ensure_ascii=False,
        ),
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
