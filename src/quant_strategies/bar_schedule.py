"""K 线收盘对齐的扫描调度 — 按交易时段开盘时间为锚点对齐."""

from __future__ import annotations

from datetime import datetime
from typing import Any

DEFAULT_TRADING_SESSIONS = [
    {"id": "morning1", "label": "上午一", "start": "09:00", "end": "10:15"},
    {"id": "morning2", "label": "上午二", "start": "10:30", "end": "11:30"},
    {"id": "afternoon", "label": "下午", "start": "13:30", "end": "15:00"},
    {"id": "night", "label": "夜盘", "start": "21:00", "end": "23:00"},
]


def resolve_trading_sessions(cfg: dict | None) -> list[dict]:
    """从 config 读取交易时段；未配置时使用默认国内期货时段。"""
    if cfg:
        raw = ((cfg.get("trigger_tracking") or {}).get("sessions") or [])
        if raw:
            return raw
    return list(DEFAULT_TRADING_SESSIONS)


def _hm_to_minutes(hm: str) -> int:
    parts = str(hm or "0:0").strip().split(":")
    h = int(parts[0]) if parts else 0
    m = int(parts[1]) if len(parts) > 1 else 0
    return h * 60 + m


def _in_session(now_min: int, start_min: int, end_min: int) -> bool:
    if start_min <= end_min:
        return start_min <= now_min <= end_min
    return now_min >= start_min or now_min <= end_min


def _elapsed_in_session(now_min: int, start_min: int, end_min: int) -> int | None:
    """自该时段开盘起经过的分钟数；不在时段内返回 None。"""
    if not _in_session(now_min, start_min, end_min):
        return None
    if start_min <= end_min:
        if now_min < start_min:
            return None
        return now_min - start_min
    # 跨午夜夜盘
    if now_min >= start_min:
        return now_min - start_min
    return (24 * 60 - start_min) + now_min


def _completed_bar_minutes(elapsed: int, bar_min: int) -> int | None:
    """当前时段内最近一根已收盘 K 线对应的 elapsed 分钟数（锚点=时段开盘）。"""
    if elapsed <= 0 or bar_min <= 0:
        return None
    if elapsed % bar_min == 0:
        return elapsed
    return elapsed - (elapsed % bar_min)


def latest_bar_close_key(
    dt: datetime,
    bar_seconds: int,
    sessions: list[dict],
) -> str | None:
    """返回当前时段内最近一根已收盘 K 线的唯一键（无 90 秒窗口限制）。

    若该键尚未扫描，pending_bar_scan_key 会持续返回它，避免 Worker 错过短窗口。
    """
    if bar_seconds <= 0 or not sessions:
        return None
    bar_min = bar_seconds // 60
    if bar_min <= 0 or bar_seconds % 60 != 0:
        return None

    now_min = dt.hour * 60 + dt.minute
    date_str = dt.strftime("%Y-%m-%d")

    for sess in sessions:
        start_min = _hm_to_minutes(sess.get("start", "09:00"))
        end_min = _hm_to_minutes(sess.get("end", "15:00"))
        elapsed = _elapsed_in_session(now_min, start_min, end_min)
        if elapsed is None or elapsed <= 0:
            continue
        completed = _completed_bar_minutes(elapsed, bar_min)
        if completed is None or completed <= 0:
            continue
        sess_id = sess.get("id") or sess.get("start", "session")
        bar_n = completed // bar_min
        return f"{date_str}:{sess_id}:{bar_seconds}s:bar{bar_n}"

    return None


def bar_cycle_token(
    dt: datetime,
    bar_seconds: int,
    sessions: list[dict],
) -> str | None:
    """与看板 app.js computeBarCycleToken 一致的周期 token（sess:周期:barN）。"""
    key = latest_bar_close_key(dt, bar_seconds, sessions)
    if not key:
        return None
    parts = key.split(":")
    if len(parts) < 4:
        return None
    sess_id = parts[1]
    bar_part = parts[3]
    bar_n = bar_part[3:] if bar_part.startswith("bar") else bar_part
    return f"{sess_id}:{parts[2]}:{bar_n}"


def bar_close_key(
    dt: datetime,
    bar_seconds: int,
    sessions: list[dict],
    *,
    grace_sec: int = 90,
) -> str | None:
    """若当前处于某根 K 线收盘后的触发窗口，返回唯一键；否则 None。

    锚点：各交易时段的 start 时间（如 09:00 / 10:30 / 13:30 / 21:00）。
    例：5 分钟周期 → 09:05、09:10…10:15；10:35、10:40…；30 分钟 → 09:30、10:00；10:30 后 11:00、11:30
    """
    if bar_seconds <= 0 or not sessions:
        return None
    bar_min = bar_seconds // 60
    if bar_min <= 0 or bar_seconds % 60 != 0:
        return None

    now_min = dt.hour * 60 + dt.minute
    if dt.second >= grace_sec:
        return None

    date_str = dt.strftime("%Y-%m-%d")

    for sess in sessions:
        start_min = _hm_to_minutes(sess.get("start", "09:00"))
        end_min = _hm_to_minutes(sess.get("end", "15:00"))
        elapsed = _elapsed_in_session(now_min, start_min, end_min)
        if elapsed is None or elapsed <= 0:
            continue
        if elapsed % bar_min != 0:
            continue
        sess_id = sess.get("id") or sess.get("start", "session")
        bar_n = elapsed // bar_min
        return f"{date_str}:{sess_id}:{bar_seconds}s:bar{bar_n}"

    return None


def session_open_key(
    dt: datetime,
    sessions: list[dict],
    *,
    grace_sec: int = 90,
) -> str | None:
    """交易时段开盘分钟触发（09:00 / 10:30 / 13:30 / 21:00）。

    仅用于需开盘即时刷新的策略（如持仓止损占位）；放量类 5m/30m 策略应关闭 scan_at_session_open。
    """
    if not sessions:
        return None
    now_min = dt.hour * 60 + dt.minute
    if dt.second >= grace_sec:
        return None
    date_str = dt.strftime("%Y-%m-%d")
    for sess in sessions:
        start_min = _hm_to_minutes(sess.get("start", "09:00"))
        if now_min != start_min:
            continue
        sess_id = sess.get("id") or sess.get("start", "session")
        return f"{date_str}:{sess_id}:session_open"
    return None


def default_history_bars(bar_seconds: int, configured: int | None = None) -> int:
    """按周期返回默认历史 K 线根数，确保跨时段仍能取到前一根同周期 K 线。"""
    if configured is not None and configured > 0:
        floor = 5 if bar_seconds < 300 else (40 if bar_seconds < 1800 else 48)
        return max(configured, floor)
    if bar_seconds >= 1800:
        return 96   # 30m × 96 ≈ 48 小时，覆盖夜盘→日盘间隔
    if bar_seconds >= 300:
        return 120  # 5m × 120 = 10 小时，覆盖休市间隔
    return 20


def bar_close_label(bar_seconds: int) -> str:
    if bar_seconds % 3600 == 0:
        return f"{bar_seconds // 3600}小时"
    if bar_seconds % 60 == 0:
        return f"{bar_seconds // 60}分钟"
    return f"{bar_seconds}秒"


def pending_bar_scan_key(
    bar_seconds: int,
    now_dt: datetime,
    sessions: list[dict],
    *,
    scan_at_session_open: bool = False,
    last_key: str | None = None,
) -> str | None:
    """若存在尚未扫描的已收盘 K 线，返回其唯一键。"""
    close_key = latest_bar_close_key(now_dt, bar_seconds, sessions)
    if not close_key and scan_at_session_open:
        close_key = session_open_key(now_dt, sessions)
    if not close_key or close_key == last_key:
        return None
    return close_key


def pending_bar_scan_for_strategy(
    strategy: Any,
    now_dt: datetime,
    sessions: list[dict],
    last_keys: dict[str, str],
) -> str | None:
    """策略若启用 bar 对齐，返回本次应触发的扫描键，否则 None。"""
    if not getattr(strategy, "bar_aligned_scan", False):
        return None
    bar_sec = getattr(strategy, "bar_period_seconds", None)
    if not bar_sec:
        return None
    return pending_bar_scan_key(
        int(bar_sec),
        now_dt,
        sessions,
        scan_at_session_open=bool(getattr(strategy, "scan_at_session_open", False)),
        last_key=last_keys.get(strategy.slug),
    )
