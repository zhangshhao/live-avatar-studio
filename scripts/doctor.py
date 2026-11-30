import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import ROOT, Settings, configure_environment


def main():
    settings = Settings()
    configure_environment(settings)
    import torch

    result = {
        "python": sys.version,
        "project": str(ROOT),
        "cuda_available": torch.cuda.is_available(),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "disk_free_gb": round(shutil.disk_usage(ROOT).free / 1024**3, 1),
        "models": {},
        "packages": {},
    }
    if shutil.which("nvidia-smi"):
        probe = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        result["gpu"] = probe.stdout.strip()
    for name in ["diffusers", "transformers", "fastapi", "mediapipe", "pyvirtualcam"]:
        result["packages"][name] = importlib.metadata.version(name)
    lock = json.loads((ROOT / "models.lock.json").read_text())
    for repo, entry in lock.items():
        path = settings.model_cache / "pinned" / repo.replace("/", "--")
        stamp = path / ".studio-revision"
        result["models"][repo] = {
            "downloaded": stamp.exists() and stamp.read_text().strip() == entry["revision"],
            "revision": entry["revision"],
        }
    checkpoint = settings.model_cache / "motion" / "ted.pth.tar"
    expected = "b067b374bf9bd11dcc1a00261c323264ccefaded449690aa4c3f6f16ac0ea0ed"
    digest = None
    if checkpoint.is_file():
        with checkpoint.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    result["models"]["motion/ted"] = {
        "downloaded": digest == expected,
        "sha256": digest,
        "expected_sha256": expected,
    }
    result["obs_portable_available"] = (ROOT / "tools/obs/bin/64bit/obs64.exe").is_file()
    result["obs_virtual_camera_driver_tested"] = False
    result["obs_installed"] = Path(
        os.environ.get("ProgramFiles", "C:/Program Files"), "obs-studio/bin/64bit/obs64.exe"
    ).exists()
    result["frontend_built"] = (ROOT / "frontend/dist/index.html").is_file()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["cuda_available"] and result["frontend_built"] and digest == expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
