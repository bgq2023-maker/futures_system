"""板块集体放量异动 — 滚动窗口内同板块多数品种同向 1m 触发."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

# 品种代码 → 板块（watchlist 未写 sector 时的兜底）
DEFAULT_PRODUCT_SECTOR: dict[str, str] = {
    "rb": "黑色钢铁",
    "hc": "黑色钢铁",
    "i": "黑色钢铁",
    "j": "黑色钢铁",
    "jm": "黑色钢铁",
    "ss": "黑色钢铁",
    "FG": "建材",
    "SA": "建材",
    "cu": "有色金属",
    "al": "有色金属",
    "zn": "有色金属",
    "pb": "有色金属",
    "ni": "有色金属",
    "sn": "有色金属",
    "ao": "有色金属",
    "bc": "有色金属",
    "au": "贵金属",
    "ag": "贵金属",
    "sc": "能源",
    "fu": "能源",
    "lu": "能源",
    "bu": "能源",
    "pg": "能源",
    "ZC": "能源",
    "zc": "能源",
    "MA": "化工化纤",
    "TA": "化工化纤",
    "EG": "化工化纤",
    "eg": "化工化纤",
    "eb": "化工化纤",
    "l": "化工化纤",
    "v": "化工化纤",
    "pp": "化工化纤",
    "SH": "化工化纤",
    "PX": "化工化纤",
    "PF": "化工化纤",
    "PR": "化工化纤",
    "sp": "化工化纤",
    "ru": "化工化纤",
    "br": "化工化纤",
    "nr": "化工化纤",
    "a": "油脂油料",
    "b": "油脂油料",
    "m": "油脂油料",
    "y": "油脂油料",
    "p": "油脂油料",
    "OI": "油脂油料",
    "RM": "油脂油料",
    "c": "谷物",
    "cs": "谷物",
    "rr": "谷物",
    "CF": "软商品",
    "CY": "软商品",
    "SR": "软商品",
}

RISE_SLUG = "rise_volume_surge_1m"
FALL_SLUG = "fall_volume_surge_1m"
TRADING_DAY_RETAIN_END = (23, 0, 59)


def product_code(symbol: str) -> str:
    if "@" in symbol:
        return symbol.rsplit(".", 1)[-1]
    if "." in symbol:
        return symbol.split(".")[-1]
    return symbol


def resolve_sector_map(watchlist: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in watchlist:
        sym = item.get("symbol")
        if not sym:
            continue
        sector = (item.get("sector") or "").strip()
        if not sector:
            sector = DEFAULT_PRODUCT_SECTOR.get(product_code(sym), "其他")
        out[sym] = sector
    return out


def sector_totals(sector_map: dict[str, str]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for sector in sector_map.values():
        totals[sector] = totals.get(sector, 0) + 1
    return totals


def required_trigger_count(
    total: int,
    *,
    min_ratio: float,
    min_count: int,
    small_sector_require_all: bool,
) -> int:
    if total <= 0:
        return 999
    if small_sector_require_all and total <= 3:
        return total
    need = max(min_count, math.ceil(total * min_ratio))
    return min(total, need)


def _parse_ts(ts_str: str) -> float | None:
    if not ts_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(ts_str.strip(), fmt).timestamp()
        except ValueError:
            continue
    return None


def _format_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def trading_day_retain_end_ts(ts: float) -> float:
    """与看板 5m/30m 一致：触发当日保留至 23:00:59."""
    dt = datetime.fromtimestamp(ts)
    end = dt.replace(
        hour=TRADING_DAY_RETAIN_END[0],
        minute=TRADING_DAY_RETAIN_END[1],
        second=TRADING_DAY_RETAIN_END[2],
        microsecond=999000,
    )
    return end.timestamp()


def trim_recent_alerts(recent: list[dict]) -> list[dict]:
    """丢弃已过当日 23:00 保留截止的板块异动."""
    now = datetime.now().timestamp()
    kept = []
    for item in recent:
        ts = _parse_ts(str(item.get("scan_time") or item.get("bar_time") or ""))
        if ts is None:
            continue
        if now <= trading_day_retain_end_ts(ts):
            kept.append(item)
    return kept[-500:]


def trim_trigger_buffer(buffer: list[dict], *, window_seconds: int) -> list[dict]:
    """丢弃超出检测窗口的旧 1m 触发记录."""
    if not buffer:
        return buffer
    now = datetime.now().timestamp()
    keep_from = now - window_seconds - 120
    return [e for e in buffer if float(e.get("trigger_ts") or 0) >= keep_from][-2000:]


def ingest_triggers_from_signals(
    signals: dict[str, list[dict]],
    watchlist: list[dict],
    buffer: list[dict],
    *,
    scan_time: str,
) -> list[dict]:
    """从本轮 1m 扫描结果写入触发缓冲（同品种同方向同 bar 去重）."""
    sector_map = resolve_sector_map(watchlist)
    seen_keys: set[str] = {
        f"{e.get('symbol')}|{e.get('direction')}|{e.get('bar_time')}"
        for e in buffer
    }
    now_ts = _parse_ts(scan_time) or datetime.now().timestamp()

    for direction, slug in (("rise", RISE_SLUG), ("fall", FALL_SLUG)):
        for s in signals.get(slug) or []:
            if not s.get("triggered"):
                continue
            sym = s.get("symbol")
            if not sym:
                continue
            sector = sector_map.get(sym)
            if not sector:
                continue
            bar_time = str((s.get("details") or {}).get("curr_bar_time") or "")
            trigger_ts = _parse_ts(bar_time) or now_ts
            dedup_key = f"{sym}|{direction}|{bar_time}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            buffer.append(
                {
                    "symbol": sym,
                    "contract_name": s.get("contract_name"),
                    "sector": sector,
                    "direction": direction,
                    "bar_time": bar_time,
                    "trigger_ts": trigger_ts,
                    "vol_ratio": (s.get("details") or {}).get("vol_ratio"),
                    "summary": s.get("summary"),
                }
            )
    return buffer


def _best_per_symbol(rows: list[dict]) -> list[dict]:
    """窗口内同品种只计一次，保留量比最高的一条."""
    best: dict[str, dict] = {}
    for row in rows:
        sym = row.get("symbol")
        if not sym:
            continue
        try:
            vr = float(row.get("vol_ratio") or 0)
        except (TypeError, ValueError):
            vr = 0.0
        prev = best.get(sym)
        if prev is None:
            best[sym] = row
            continue
        try:
            prev_vr = float(prev.get("vol_ratio") or 0)
        except (TypeError, ValueError):
            prev_vr = 0.0
        if vr > prev_vr:
            best[sym] = row
    return list(best.values())


def _avg_vol_ratio(rows: list[dict]) -> float:
    vals = []
    for s in rows:
        try:
            v = float(s.get("vol_ratio") or 0)
            if v > 0:
                vals.append(v)
        except (TypeError, ValueError):
            pass
    return round(sum(vals) / len(vals), 2) if vals else 0.0


def should_run_sector_pulse(
    now_ts: float,
    last_check_ts: float,
    *,
    check_interval_seconds: int,
) -> bool:
    if last_check_ts <= 0:
        return True
    return now_ts - last_check_ts >= check_interval_seconds


def compute_sector_pulse(
    trigger_buffer: list[dict],
    watchlist: list[dict],
    cfg: dict | None,
    *,
    scan_time: str,
    cooldown_state: dict[str, float],
    fired_keys: set[str],
    recent_alerts: list[dict],
) -> tuple[list[dict], list[dict], dict[str, float], set[str]]:
    """返回 (本轮新异动, 当日保留列表, 更新冷却, 更新已报键)."""
    pulse_cfg = (cfg or {}).get("sector_pulse") or {}
    if not pulse_cfg.get("enabled", False):
        return [], trim_recent_alerts(list(recent_alerts)), cooldown_state, fired_keys

    window_minutes = int(pulse_cfg.get("window_minutes", 10))
    window_seconds = window_minutes * 60
    min_ratio = float(pulse_cfg.get("min_ratio", 0.4))
    min_count = int(pulse_cfg.get("min_count", 3))
    small_all = bool(pulse_cfg.get("small_sector_require_all", True))
    cooldown_sec = int(pulse_cfg.get("cooldown_seconds", window_seconds))

    sector_map = resolve_sector_map(watchlist)
    totals = sector_totals(sector_map)
    now_ts = _parse_ts(scan_time) or datetime.now().timestamp()
    window_start_ts = now_ts - window_seconds
    window_end_ts = now_ts
    window_start = _format_ts(window_start_ts)
    window_end = _format_ts(window_end_ts)

    in_window = [
        e
        for e in trigger_buffer
        if window_start_ts <= float(e.get("trigger_ts") or 0) <= window_end_ts
    ]

    new_alerts: list[dict] = []

    for direction, label in (
        ("rise", "集体上涨放量"),
        ("fall", "集体下跌放量"),
    ):
        dir_rows = [e for e in in_window if e.get("direction") == direction]
        grouped: dict[str, list[dict]] = {}
        for row in dir_rows:
            sector = row.get("sector")
            if not sector:
                continue
            grouped.setdefault(sector, []).append(row)

        for sector, rows in grouped.items():
            unique_rows = _best_per_symbol(rows)
            total = totals.get(sector, 0)
            need = required_trigger_count(
                total,
                min_ratio=min_ratio,
                min_count=min_count,
                small_sector_require_all=small_all,
            )
            if len(unique_rows) < need:
                continue

            alert_id = f"{window_start}|{window_end}|{sector}|{direction}"
            if alert_id in fired_keys:
                continue

            cool_key = f"{sector}|{direction}"
            last_fire = cooldown_state.get(cool_key, 0.0)
            if now_ts - last_fire < cooldown_sec:
                continue

            ratio = round(len(unique_rows) / total, 3) if total else 0.0
            contracts = [
                {
                    "symbol": s.get("symbol"),
                    "contract_name": s.get("contract_name"),
                    "vol_ratio": s.get("vol_ratio"),
                    "bar_time": s.get("bar_time"),
                    "summary": s.get("summary"),
                }
                for s in sorted(
                    unique_rows,
                    key=lambda x: float(x.get("vol_ratio") or 0),
                    reverse=True,
                )
            ]
            alert = {
                "id": alert_id,
                "sector": sector,
                "direction": direction,
                "direction_label": "做多" if direction == "rise" else "做空",
                "label": label,
                "window_minutes": window_minutes,
                "window_start": window_start,
                "window_end": window_end,
                "bar_time": window_end,
                "scan_time": scan_time,
                "triggered_count": len(unique_rows),
                "total_count": total,
                "ratio": ratio,
                "required_count": need,
                "avg_vol_ratio": _avg_vol_ratio(unique_rows),
                "contracts": contracts,
            }
            new_alerts.append(alert)
            fired_keys.add(alert_id)
            cooldown_state[cool_key] = now_ts

    merged = trim_recent_alerts(list(recent_alerts) + new_alerts)
    return new_alerts, merged, cooldown_state, fired_keys
