import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import ROOT, Settings, configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["turbo", "character", "all"], default="all")
    parser.add_argument("--pose", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    configure_environment(settings)
    from huggingface_hub import snapshot_download

    lock = json.loads((ROOT / "models.lock.json").read_text(encoding="utf-8"))
    repositories = []
    base = ["*.json", "*.txt", "*merges*", "*vocab*", "*.fp16.safetensors", "README.md", "LICENSE*"]
    if args.profile in ("all", "turbo"):
        repositories.append(("stabilityai/sd-turbo", base))
    if args.profile in ("all", "turbo", "character"):
        repositories.append(
            (
                "madebyollin/taesd",
                ["config.json", "diffusion_pytorch_model.safetensors", "README.md", "LICENSE*"],
            )
        )
    if args.profile in ("all", "character"):
        repositories.extend(
            [
                ("Lykon/dreamshaper-8", base),
                (
                    "latent-consistency/lcm-lora-sdv1-5",
                    ["pytorch_lora_weights.safetensors", "README.md", "LICENSE*"],
                ),
                (
                    "h94/IP-Adapter",
                    [
                        "models/image_encoder/config.json",
                        "models/image_encoder/model.safetensors",
                        "models/ip-adapter_sd15.bin",
                        "README.md",
                        "LICENSE*",
                    ],
                ),
            ]
        )
    if args.pose:
        repositories.append(
            (
                "lllyasviel/control_v11p_sd15_openpose",
                ["config.json", "diffusion_pytorch_model.safetensors", "README.md", "LICENSE*"],
            )
        )
    for repo, patterns in repositories:
        print(f"Downloading pinned model {repo} @ {lock[repo]['revision']}", flush=True)
        # local_dir is the documented symlink-free path on Windows. Seed completed
        # cache files to avoid redownloading GBs when migrating from the HF cache.
        destination = settings.model_cache / "pinned" / repo.replace("/", "--")
        cached = (
            settings.model_cache
            / "huggingface"
            / "hub"
            / ("models--" + repo.replace("/", "--"))
            / "snapshots"
            / lock[repo]["revision"]
        )
        if cached.is_dir():
            for source in cached.rglob("*"):
                if source.is_file():
                    target = destination / source.relative_to(cached)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copy2(source, target)
        snapshot_download(
            repo,
            revision=lock[repo]["revision"],
            local_dir=destination,
            allow_patterns=patterns,
            max_workers=3,
        )
        (destination / ".studio-revision").write_text(lock[repo]["revision"], encoding="ascii")
    print("Model downloads completed. Models remain in the project directory.", flush=True)


if __name__ == "__main__":
    main()
