"""Verify cached inference matches the original model forward on real GPU tensors."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from backend.config import Settings, configure_environment

    settings = Settings()
    configure_environment(settings)
    import torch
    from PIL import Image

    from backend.engine import LocalEngine
    from backend.schemas import RenderConfig

    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True)
    args = parser.parse_args()
    engine = LocalEngine(settings)
    engine.load("motion", False)
    model = engine.pipe
    rows = []
    try:
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            for size in (256, 384):
                model.inference_size = size
                config = RenderConfig(
                    profile="motion",
                    reference_id=args.reference,
                    width=size,
                    height=384 if size == 256 else 512,
                )
                model.prepare_reference(config)
                for dx in (0, 9):
                    source_image = Image.open(
                        settings.data_dir / "references" / f"{args.reference}.jpg"
                    ).convert("RGB")
                    driving = model.tensor(source_image)
                    driving = torch.roll(driving, shifts=dx, dims=3)
                    keypoints = model.kp(driving)
                    motion = model.dense(
                        source_image=model.source,
                        kp_driving=keypoints,
                        kp_source=model.keypoints,
                        bg_param=None,
                        dropout_flag=False,
                    )
                    cached = model.synthesize(motion)
                    original = model.net(model.source, motion)["prediction"]
                    torch.testing.assert_close(cached, original, atol=1e-3, rtol=1e-3)
                    rows.append(
                        {
                            "size": size,
                            "driver_shift": dx,
                            "maximum_absolute_error": float((cached - original).abs().max()),
                            "mean_absolute_error": float((cached - original).abs().mean()),
                        }
                    )
        report = {
            "test": "cached-inference-vs-upstream-forward",
            "passed": True,
            "precision": "CUDA FP16 autocast, normalization FP32",
            "cases": rows,
        }
        (ROOT / "work/motion-parity-report.json").write_text(
            json.dumps(report, indent=2), encoding="utf8"
        )
        print(json.dumps(report), flush=True)
    finally:
        engine.unload()


if __name__ == "__main__":
    main()
