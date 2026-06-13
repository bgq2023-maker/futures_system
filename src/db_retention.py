"""snapshots.db 数据保留与清理 — 仅处理触发/快照相关表，不误删其他文件."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# 白名单：只清理这些表；均通过 ts 或关联 trigger_events.ts 判断
_SNAPSHOT_TABLES: tuple[tuple[str, str], ...] = (
    ("market_snapshots", "ts"),
    ("strategy_snapshots", "ts"),
    ("trigger_events", "ts"),
)


@dataclass
class PurgeStats:
    cutoff_ts: str
    retain_calendar_days: int
    deleted: dict[str, int] = field(default_factory=dict)
    vacuum_ok: bool = False
    db_size_before: int | None = None
    db_size_after: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cutoff_ts": self.cutoff_ts,
            "retain_calendar_days": self.retain_calendar_days,
            "deleted": dict(self.deleted),
            "vacuum_ok": self.vacuum_ok,
            "db_size_before": self.db_size_before,
            "db_size_after": self.db_size_after,
        }


def compute_cutoff_ts(
    *,
    retain_calendar_days: int = 2,
    now: datetime | None = None,
) -> str:
    """保留最近 N 个自然日（含今天）。N=2 → 仅保留昨天与今天."""
    if retain_calendar_days < 1:
        raise ValueError("retain_calendar_days 须 >= 1")
    now = now or datetime.now()
    first_keep_day = (now.date() - timedelta(days=retain_calendar_days - 1))
    return f"{first_keep_day.isoformat()} 00:00:00"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    cur = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    )
    return cur.fetchone() is not None


def _count_older(conn: sqlite3.Connection, table: str, ts_col: str, cutoff_ts: str) -> int:
    cur = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE {ts_col} < ?",
        (cutoff_ts,),
    )
    return int(cur.fetchone()[0])


def preview_purge(
    db_path: str | Path,
    *,
    retain_calendar_days: int = 2,
    now: datetime | None = None,
) -> dict[str, Any]:
    """预览将删除的行数（不写入）."""
    cutoff_ts = compute_cutoff_ts(retain_calendar_days=retain_calendar_days, now=now)
    path = Path(db_path)
    if not path.exists():
        return {"cutoff_ts": cutoff_ts, "exists": False, "counts": {}}

    conn = sqlite3.connect(str(path), timeout=30)
    try:
        counts: dict[str, int] = {}
        if _table_exists(conn, "trigger_validations") and _table_exists(conn, "trigger_events"):
            cur = conn.execute(
                """SELECT COUNT(*) FROM trigger_validations
                   WHERE event_id IN (
                       SELECT id FROM trigger_events WHERE ts < ?
                   )""",
                (cutoff_ts,),
            )
            counts["trigger_validations"] = int(cur.fetchone()[0])
        for table, ts_col in _SNAPSHOT_TABLES:
            if _table_exists(conn, table):
                counts[table] = _count_older(conn, table, ts_col, cutoff_ts)
        return {
            "cutoff_ts": cutoff_ts,
            "retain_calendar_days": retain_calendar_days,
            "exists": True,
            "counts": counts,
            "db_size": path.stat().st_size,
        }
    finally:
        conn.close()


def purge_snapshots_db(
    db_path: str | Path,
    *,
    retain_calendar_days: int = 2,
    vacuum: bool = True,
    now: datetime | None = None,
) -> PurgeStats:
    """删除截止日之前的快照/触发数据，可选 VACUUM 回收空间."""
    cutoff_ts = compute_cutoff_ts(retain_calendar_days=retain_calendar_days, now=now)
    path = Path(db_path)
    stats = PurgeStats(cutoff_ts=cutoff_ts, retain_calendar_days=retain_calendar_days)
    if not path.exists():
        return stats

    stats.db_size_before = path.stat().st_size
    conn = sqlite3.connect(str(path), timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _table_exists(conn, "trigger_validations") and _table_exists(conn, "trigger_events"):
            cur = conn.execute(
                """DELETE FROM trigger_validations
                   WHERE event_id IN (
                       SELECT id FROM trigger_events WHERE ts < ?
                   )""",
                (cutoff_ts,),
            )
            stats.deleted["trigger_validations"] = cur.rowcount

        for table, ts_col in _SNAPSHOT_TABLES:
            if not _table_exists(conn, table):
                continue
            cur = conn.execute(
                f"DELETE FROM {table} WHERE {ts_col} < ?",
                (cutoff_ts,),
            )
            stats.deleted[table] = cur.rowcount

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    if vacuum:
        try:
            conn = sqlite3.connect(str(path), timeout=120)
            conn.execute("VACUUM")
            conn.close()
            stats.vacuum_ok = True
        except sqlite3.OperationalError:
            stats.vacuum_ok = False

    stats.db_size_after = path.stat().st_size
    return stats


def retention_marker_path(root: Path) -> Path:
    return root / "data" / ".db_retention_last_run"


def read_last_retention_date(root: Path) -> str | None:
    path = retention_marker_path(root)
    if not path.exists():
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def write_last_retention_date(root: Path, date_str: str) -> None:
    path = retention_marker_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(date_str, encoding="utf-8")


def should_run_scheduled_retention(
    cfg: dict | None,
    *,
    root: Path,
    now: datetime | None = None,
) -> bool:
    rcfg = (cfg or {}).get("db_retention") or {}
    if not rcfg.get("enabled", True):
        return False
    if not rcfg.get("auto_cleanup", True):
        return False

    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    if read_last_retention_date(root) == today:
        return False

    cleanup_hour = int(rcfg.get("cleanup_hour", 3))
    return now.hour >= cleanup_hour
