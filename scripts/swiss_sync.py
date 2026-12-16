"""Send the whole Argus library to Swiss knife once.

    python scripts/swiss_sync.py            # send every item, attached repo and bookmark
    python scripts/swiss_sync.py --dry-run  # count and show the first few, send nothing

Reads SWISS_KNIFE_URL and SWISS_KNIFE_TOKEN from .env (see src/argus/swiss_sync.py).
Safe to run again: each save has a stable source_ref, so the engine only adds tags.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from argus import swiss_sync                    # noqa: E402
from argus.config import get_settings           # noqa: E402
from argus.library import Library               # noqa: E402


async def main(dry_run: bool) -> int:
    lib = Library(get_settings().library_db)
    await lib.open()
    try:
        saves = await swiss_sync.all_saves(lib)
        print(f"{len(saves)} save(s) to send")
        if dry_run:
            for s in saves[:5]:
                print(json.dumps(s, ensure_ascii=False))
            return 0
        try:
            out = await swiss_sync.sync_all(lib)
        except swiss_sync.SyncError as e:
            print(f"failed: {e}", file=sys.stderr)
            return 1
        print(json.dumps(out))
        return 2 if out["errors"] else 0          # some saves were refused by the engine
    finally:
        await lib.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    sys.exit(asyncio.run(main(ap.parse_args().dry_run)))
