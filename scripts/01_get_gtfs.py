"""01 Download the pinned GB rail GTFS release and unpack it.

Source: github.com/planarnetwork/gb-transit, built by dtd2mysql from the RDG
timetable feed (RJTTC*.ZIP). Skips files that are already present.
"""

import json
import sys
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402

BASE = f"https://github.com/{cfg.GTFS_REPO}/releases/download/{cfg.GTFS_TAG}"
ASSETS = [cfg.GTFS_ASSET, "feed-meta.json"]


def main() -> None:
    raw_dir = cfg.RAW / f"gb-transit-{cfg.GTFS_TAG}"
    raw_dir.mkdir(parents=True, exist_ok=True)
    for name in ASSETS:
        dest = raw_dir / name
        if dest.exists():
            print(f"have      {dest.relative_to(cfg.ROOT)}")
            continue
        print(f"download  {name}")
        urllib.request.urlretrieve(f"{BASE}/{name}", dest)

    gtfs_dir = cfg.INTERIM / "gtfs" / cfg.GTFS_TAG
    if not (gtfs_dir / "stop_times.txt").exists():
        gtfs_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(raw_dir / cfg.GTFS_ASSET) as zf:
            # Only extract plain GTFS table names into the target folder.
            for member in zf.namelist():
                if "/" in member or "\\" in member or not member.endswith(".txt"):
                    raise ValueError(f"unexpected zip member: {member!r}")
            zf.extractall(gtfs_dir)
    print(f"gtfs      {gtfs_dir.relative_to(cfg.ROOT)}")

    meta = json.loads((raw_dir / "feed-meta.json").read_text(encoding="utf-8"))
    feed_info = (gtfs_dir / "feed_info.txt").read_text(encoding="utf-8").strip()
    print(f"source    {meta['feed_version']}  built {meta['built']}")
    print(f"validity  {meta['feed_start_date']} .. {meta['feed_end_date']}")
    print(f"feed_info {feed_info.splitlines()[-1]}")


if __name__ == "__main__":
    main()
