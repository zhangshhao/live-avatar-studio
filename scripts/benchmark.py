"""Run actual GPU inference on a local clip; never substitute synthetic AI output."""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import ROOT, Settings, configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--profile", choices=["turbo", "character"], default="turbo")
    parser.add_argument("--frames", type=int, default=20)
    parser.add_argument("--width", type=int, default=384)
    parser.add_argument("--height", type=int, default=512)
    parser.add_argument("--reference", default=None)
    parser.add_argument(
        "--prompt",
        default="A fully clothed woman with dark hair wearing a modest gray long-sleeved business jacket and trousers, high collar, professional portrait photography, detailed face, soft studio lighting",
    )
    parser.add_argument("--pose", action="store_true")
    parser.add_argument(
        "--crop-reference-clip",
        action="store_true",
        help="Crop the original lower panel from the supplied reference MP4",
    )
    parser.add_argument("--offset", type=float, default=1)
    args = parser.parse_args()
    settings = Settings()
    configure_environment(settings)
    import cv2
    import numpy as np
    import torch
    from PIL import Image

    from backend.engine import FrameRejected, LocalEngine
    from backend.schemas import RenderConfig

    out_dir = ROOT / "work" / f"benchmark-{args.profile}{'-pose' if args.pose else ''}"
    out_dir.mkdir(parents=True, exist_ok=True)
    engine = LocalEngine(settings)
    loaded_at = time.perf_counter()
    engine.load(args.profile, args.pose)
    print(
        json.dumps({"loaded": engine.report(), "load_seconds": time.perf_counter() - loaded_at}),
        flush=True,
    )
    config = RenderConfig(
        profile=args.profile,
        width=args.width,
        height=args.height,
        steps=2 if args.profile == "turbo" else 4,
        strength=0.75,
        prompt=args.prompt,
        reference_id=args.reference,
        pose_control=args.pose,
    )
    capture = cv2.VideoCapture(args.video)
    if not capture.isOpened():
        raise RuntimeError("Cannot open benchmark clip")
    durations = []
    failures = []
    samples = []
    writer = None
    for index in range(args.frames):
        capture.set(cv2.CAP_PROP_POS_MSEC, (args.offset + index * 0.12) * 1000)
        ok, bgr = capture.read()
        if not ok:
            break
        if args.crop_reference_clip:
            # Reference is a phone screen recording: crop lower original person, exclude upper AI.
            bgr = bgr[218:608, 0:288]
        ok, encoded = cv2.imencode(".jpg", bgr)
        start = time.perf_counter()
        try:
            jpeg, original, metrics = engine.render(encoded.tobytes(), config)
        except FrameRejected as exc:
            failures.append(str(exc))
            print(json.dumps({"frame": index, "rejected": str(exc)}), flush=True)
            continue
        dt = time.perf_counter() - start
        durations.append(dt)
        (out_dir / f"frame-{index:03d}.jpg").write_bytes(jpeg)
        if len(samples) < 6:
            import io

            samples.append(
                (Image.open(io.BytesIO(original)).copy(), Image.open(io.BytesIO(jpeg)).copy())
            )
        result = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if writer is None:
            writer = cv2.VideoWriter(
                str(out_dir / "generated.mp4"),
                cv2.VideoWriter_fourcc(*"mp4v"),
                8,
                (config.width, config.height),
            )
        writer.write(result)
        print(json.dumps({"frame": index, "seconds": round(dt, 3), **metrics}), flush=True)
    capture.release()
    if writer:
        writer.release()
    if samples:
        sheet = Image.new("RGB", (config.width * len(samples), config.height * 2))
        for index, (original, result) in enumerate(samples):
            sheet.paste(original, (index * config.width, 0))
            sheet.paste(result, (index * config.width, config.height))
        sheet.save(out_dir / "comparison.jpg")
    steady = durations[2:] or durations
    report = {
        "profile": args.profile,
        "pose_control": args.pose,
        "frame_count": len(durations),
        "rejected_frames": failures,
        "resolution": [config.width, config.height],
        "cold_frame_seconds": durations[0] if durations else None,
        "steady_fps": len(steady) / sum(steady) if steady else 0,
        "p95_seconds": float(np.percentile(steady, 95)) if steady else None,
        "peak_allocated_mb": round(torch.cuda.max_memory_allocated() / 1024**2),
        "engine": engine.report(),
        "source_video": str(Path(args.video)),
        "notes": "Sampled consecutive movement from the original lower panel. Generated clip is encoded at 8 FPS for inspection; this is not a claim about achieved inference FPS.",
    }
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False), flush=True)
    engine.unload()


if __name__ == "__main__":
    main()
