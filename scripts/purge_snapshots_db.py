#!/usr/bin/env python3
"""清理 snapshots.db：仅保留最近 N 个自然日（默认昨天+今天）."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml

from src.db_retention import preview_purge, purge_snapshots_db


def _fmt_size(n: int | None) -> str:
    if n is None:
        return "—"
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _resolve_db_path(cfg: dict, override: str | None) -> Path:
    if override:
        return Path(override)
    tcfg = cfg.get("trigger_tracking", {}) or {}
    scfg = cfg.get("snapshots", {}) or {}
    rel = tcfg.get("db_path") or scfg.get("db_path") or "data/snapshots.db"
    return ROOT / rel


def main() -> None:
    parser = argparse.ArgumentParser(description="清理 snapshots.db 历史数据")
    parser.add_argument("--db", help="数据库路径（默认读 config.yaml）")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="保留自然日数（默认读 config db_retention.retain_calendar_days，通常为 2）",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不删除")
    parser.add_argument("--no-vacuum", action="store_true", help="删除后不执行 VACUUM")
    args = parser.parse_args()

    cfg_path = ROOT / "config.yaml"
    cfg = {}
    if cfg_path.exists():
        with open(cfg_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

    rcfg = cfg.get("db_retention") or {}
    retain_days = args.days if args.days is not None else int(rcfg.get("retain_calendar_days", 2))
    db_path = _resolve_db_path(cfg, args.db)

    if not db_path.exists():
        print(f"数据库不存在: {db_path}")
        sys.exit(1)

    print(f"数据库: {db_path}")
    print(f"保留: 最近 {retain_days} 个自然日（含今天）")

    if args.dry_run:
        preview = preview_purge(db_path, retain_calendar_days=retain_days)
        print(f"截止删除: ts < {preview['cutoff_ts']}")
        print(f"当前大小: {_fmt_size(preview.get('db_size'))}")
        print("将删除行数:")
        for table, count in sorted((preview.get("counts") or {}).items()):
            print(f"  {table}: {count:,}")
        return

    preview = preview_purge(db_path, retain_calendar_days=retain_days)
    print(f"截止删除: ts < {preview['cutoff_ts']}")
    for table, count in sorted((preview.get("counts") or {}).items()):
        if count:
            print(f"  待删 {table}: {count:,}")

    stats = purge_snapshots_db(
        db_path,
        retain_calendar_days=retain_days,
        vacuum=not args.no_vacuum,
    )
    print("已删除:")
    for table, count in sorted(stats.deleted.items()):
        print(f"  {table}: {count:,}")
    print(f"VACUUM: {'成功' if stats.vacuum_ok else '跳过/失败（库可能被 Worker 占用，可稍后重试）'}")
    print(f"体积: {_fmt_size(stats.db_size_before)} → {_fmt_size(stats.db_size_after)}")


if __name__ == "__main__":
    main()
