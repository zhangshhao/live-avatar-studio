"""Install the author's TED motion checkpoint with SHA256 verification."""

import argparse
import hashlib
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import Settings  # noqa: E402

EXPECTED = "b067b374bf9bd11dcc1a00261c323264ccefaded449690aa4c3f6f16ac0ea0ed"
MIRROR = "https://hf-mirror.com/MCMLXXXVII/thinplatesv1/resolve/315fbe58ee8d91c0727046079662a84a00ce8c6d/orig/ted.pth.tar"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", default=None)
    parser.add_argument(
        "--mirror",
        action="store_true",
        help="Use a mirror of the same author checkpoint, verified against the author hash",
    )
    args = parser.parse_args()
    path = Settings().model_cache / "motion" / "ted.pth.tar"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == EXPECTED:
                print("Motion model verified and ready.")
                return
    with httpx.Client(
        proxy=args.proxy, follow_redirects=True, timeout=httpx.Timeout(120, connect=20)
    ) as client:
        if args.mirror:
            url = MIRROR
        else:
            response = client.get(
                "https://cloud-api.yandex.net/v1/disk/public/resources/download",
                params={
                    "public_key": "https://disk.yandex.com/d/bWopgbGj1ZUV1w",
                    "path": "/ted.pth.tar",
                },
            )
            response.raise_for_status()
            url = response.json()["href"]
        partial = path.with_suffix(".partial")
        digest = hashlib.sha256()
        total = 0
        with client.stream("GET", url) as response, partial.open("wb") as target:
            response.raise_for_status()
            for chunk in response.iter_bytes(1024 * 1024):
                target.write(chunk)
                digest.update(chunk)
                total += len(chunk)
                print(f"\rDownloaded {total // 1024**2} MiB", end="", flush=True)
        if digest.hexdigest() != EXPECTED:
            raise RuntimeError("Motion model hash mismatch; incomplete file was not installed.")
        partial.replace(path)
        print("\nMotion model verified and ready.")


if __name__ == "__main__":
    main()
