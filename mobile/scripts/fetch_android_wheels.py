"""Fetch the Android cp313 pydantic-core wheels needed by Chaquopy.

PyPI has no Android wheel for pydantic-core. This script downloads the two
prebuilt wheels (arm64-v8a and x86_64) from the community release:
https://github.com/Kohaku-Lab/android-dep-collection/releases

They are cached in mobile/wheels/ (gitignored); run this once before the first
Gradle build.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path


REPO = "Kohaku-Lab/android-dep-collection"
PREFIX = "pydantic_core-2.41.1-cp313-cp313-android_24_"
DEST = Path(__file__).resolve().parent.parent / "wheels"


def main() -> int:
    DEST.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases?per_page=30",
        headers={"User-Agent": "private-island-mobile-build"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        releases = json.load(response)
    wanted: dict[str, str] = {}
    for release in releases:
        for asset in release.get("assets", []):
            name = asset.get("name", "")
            if name.startswith(PREFIX) and name.endswith(".whl"):
                wanted.setdefault(name, asset["browser_download_url"])
    if len(wanted) < 2:
        print("Could not find the expected Android wheels in the release list.", file=sys.stderr)
        return 1
    for name, url in sorted(wanted.items()):
        target = DEST / name
        if target.exists() and target.stat().st_size > 1_000_000:
            print("already present:", target)
            continue
        print("downloading:", url)
        with urllib.request.urlopen(url, timeout=120) as response:
            target.write_bytes(response.read())
        print("saved:", target, target.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
