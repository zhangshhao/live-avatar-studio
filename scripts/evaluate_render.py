"""Reproducible local render evaluation, including rejected frames and source timing."""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config import Settings, configure_environment  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--profile", default="turbo", choices=["turbo", "character", "motion"])
    ap.add_argument("--reference")
    ap.add_argument("--offset", type=float, default=90)
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--width", type=int, default=256)
    ap.add_argument("--height", type=int, default=384)
    ap.add_argument("--steps", type=int, default=2)
    ap.add_argument("--pose", action="store_true")
    ap.add_argument("--temporal", action="store_true")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--motion-mode", choices=["avd", "relative"], default="avd")
    ap.add_argument("--motion-size", type=int, choices=[256, 384], default=384)
    ap.add_argument(
        "--prompt",
        default="A fully clothed person wearing a blue tailored business suit and white shirt, standing, natural proportions, realistic photograph, curtains in the background",
    )
    args = ap.parse_args()
    settings = Settings()
    configure_environment(settings)
    import cv2
    import numpy as np
    import torch
    from PIL import Image

    if args.baseline:
        import backend.engine as module

        saved = ROOT / "work" / "baseline-v1" / "backend__engine.py"
        exec(compile(saved.read_text(encoding="utf8"), str(saved), "exec"), module.__dict__)
    from backend.engine import FrameRejected, LocalEngine
    from backend.schemas import RenderConfig

    out = ROOT / "work" / "evaluations" / args.name
    out.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(args.video)
    source_fps = cap.get(cv2.CAP_PROP_FPS)
    cap.set(cv2.CAP_PROP_POS_MSEC, args.offset * 1000)
    inputs = []
    source_index = 0
    while len(inputs) < args.frames:
        ok, bgr = cap.read()
        if not ok:
            break
        if source_index + 0.01 >= len(inputs) * source_fps / args.fps:
            crop = bgr[218:608, 0:288]
            ok, jpeg = cv2.imencode(".jpg", crop)
            if ok:
                inputs.append(jpeg.tobytes())
        source_index += 1
    cap.release()
    config_data = dict(
        profile=args.profile,
        width=args.width,
        height=args.height,
        steps=args.steps,
        strength=0.75,
        reference_id=args.reference,
        pose_control=args.pose,
        prompt=args.prompt,
        input_fps=30,
        motion_mode=args.motion_mode,
    )
    if "temporal_attention" in RenderConfig.model_fields:
        config_data["temporal_attention"] = args.temporal
    config = RenderConfig(**config_data)
    if args.profile == "motion":
        from backend.motion import BodyMotionEngine

        BodyMotionEngine.inference_size = args.motion_size
    engine = LocalEngine(settings)
    t = time.perf_counter()
    engine.load(args.profile, args.pose)
    load_seconds = time.perf_counter() - t
    rows = []
    results = []
    writer = cv2.VideoWriter(
        str(out / "comparison.mp4"),
        cv2.VideoWriter_fourcc(*"mp4v"),
        args.fps,
        (args.width * 2, args.height),
    )
    last = np.zeros((args.height, args.width, 3), np.uint8)
    start = time.perf_counter()
    try:
        for i, jpeg in enumerate(inputs):
            st = time.perf_counter()
            rejected = None
            original = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            original = cv2.resize(original, (args.width, args.height))
            try:
                output, orig, metrics = engine.render(jpeg, config)
                last = cv2.imdecode(np.frombuffer(output, np.uint8), cv2.IMREAD_COLOR)
            except FrameRejected as e:
                rejected = str(e)
                metrics = {}
            duration = time.perf_counter() - st
            rows.append(dict(index=i, seconds=duration, rejected=rejected, **metrics))
            pair = np.concatenate([original, last], axis=1)
            if rejected:
                cv2.putText(
                    pair,
                    "REJECTED / HOLD",
                    (args.width + 8, 25),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45,
                    (0, 0, 255),
                    1,
                )
            writer.write(pair)
            if i in [0, 1, 2, 5, 10, 20, 30, 45, 59]:
                cv2.imwrite(str(out / f"frame-{i:03d}.jpg"), pair)
                results.append(Image.fromarray(cv2.cvtColor(pair, cv2.COLOR_BGR2RGB)))
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
        elapsed = time.perf_counter() - start
        steady = rows[2:]
        accepted = sum(not r["rejected"] for r in steady)
        total = sum(r["seconds"] for r in steady)
        report = dict(
            name=args.name,
            config=config.model_dump(),
            input_frames=len(inputs),
            accepted=sum(not r["rejected"] for r in rows),
            rejected=sum(bool(r["rejected"]) for r in rows),
            load_seconds=load_seconds,
            elapsed_seconds=elapsed,
            steady_attempt_fps=len(steady) / total if total else 0,
            steady_generated_fps=accepted / total if total else 0,
            p95_ms=float(np.percentile([r["seconds"] * 1000 for r in steady], 95))
            if steady
            else None,
            peak_allocated_mb=round(torch.cuda.max_memory_allocated() / 1024**2),
            rows=rows,
            source=dict(
                path=args.video, offset=args.offset, crop=[0, 218, 288, 608], sample_fps=args.fps
            ),
            note="Comparison video encoded at source sample FPS for motion inspection. Playback FPS is not inference throughput. Rejected frames hold the last output and are counted.",
        )
        (out / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
        )
        if results:
            sheet = Image.new(
                "RGB",
                (args.width * 2 * min(3, len(results)), args.height * ((len(results) + 2) // 3)),
            )
            for i, im in enumerate(results):
                sheet.paste(im, ((i % 3) * args.width * 2, (i // 3) * args.height))
            sheet.save(out / "contact.jpg")
        print(
            json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False),
            flush=True,
        )
    finally:
        writer.release()
        engine.unload()


if __name__ == "__main__":
    main()
