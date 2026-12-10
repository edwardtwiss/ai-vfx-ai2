"""One-shot online backup of AI2 local state to the NAS (excludes local VAPID private key)."""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "ai2.sqlite3"
NAS_BACKUP_DIR = Path(r"\\192.168.0.106\Claude\Homelab\AI-Orchestrator\ai2-backups")


def backup_sqlite(src_db: Path, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "ai2-current.sqlite3"
    pending = target_dir / "ai2-current.sqlite3.pending"
    local_tmp = src_db.parent / f"ai2-backup-{uuid.uuid4().hex}.sqlite3"
    try:
        src = sqlite3.connect(src_db, timeout=10)
        dst = sqlite3.connect(local_tmp, timeout=10)
        try:
            src.backup(dst, pages=128, sleep=0.1)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise sqlite3.DatabaseError(f"integrity check failed: {ok}")
            dst.commit()
        finally:
            dst.close()
            src.close()
        digest = hashlib.sha256(local_tmp.read_bytes()).digest()
        shutil.copyfile(local_tmp, pending)
        if hashlib.sha256(pending.read_bytes()).digest() != digest:
            raise OSError("NAS backup hash mismatch")
        os.replace(pending, target)

        week = datetime.now(timezone.utc).strftime("%G-W%V")
        ckpt_dir = target_dir / "checkpoints"
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        ckpt = ckpt_dir / f"ai2-{week}.sqlite3"
        if not ckpt.exists():
            ckpt_pending = ckpt.with_suffix(".sqlite3.pending")
            shutil.copyfile(local_tmp, ckpt_pending)
            if hashlib.sha256(ckpt_pending.read_bytes()).digest() != digest:
                raise OSError("NAS checkpoint hash mismatch")
            os.replace(ckpt_pending, ckpt)
    finally:
        local_tmp.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
    return target


def sync_files(target_dir: Path) -> list[str]:
    copied: list[str] = []
    for name in ("claude_runs.jsonl", "delegations.jsonl"):
        src = DATA_DIR / name
        if src.is_file():
            shutil.copy2(src, target_dir / name)
            copied.append(name)
    for name in ("config.json", "routing.json"):
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, target_dir / name)
            copied.append(name)
    att_src = DATA_DIR / "attachments"
    if att_src.is_dir():
        att_dst = target_dir / "attachments"
        att_dst.mkdir(parents=True, exist_ok=True)
        for item in att_src.iterdir():
            if item.is_file() and not (att_dst / item.name).exists():
                shutil.copy2(item, att_dst / item.name)
                copied.append(f"attachments/{item.name}")
    return copied


def main() -> int:
    if not DB_PATH.is_file():
        print(f"DB not found: {DB_PATH}", file=sys.stderr)
        return 1
    target = backup_sqlite(DB_PATH, NAS_BACKUP_DIR)
    copied = sync_files(NAS_BACKUP_DIR)
    print(f"Backed up AI2 to {target} (extra files: {len(copied)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
