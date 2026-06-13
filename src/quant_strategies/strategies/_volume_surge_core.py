"""上涨/下跌放量策略公共逻辑 — 新收 K 线相对上一根放量."""

from __future__ import annotations

from typing import Any, Literal

import pandas as pd
from zoneinfo import ZoneInfo

from ..base import StrategySignal

_CN_TZ = ZoneInfo("Asia/Shanghai")

DirectionMode = Literal["rise", "fall"]


def compute_volume_surge_signal(
    *,
    slug: str,
    name: str,
    symbol: str,
    contract_name: str,
    kline_data: dict[str, Any],
    params: dict[str, Any],
    default_timeframe: str,
    default_timeframe_seconds: int,
    direction_mode: DirectionMode,
) -> StrategySignal:
    timeframe = str(params.get("timeframe", default_timeframe))
    timeframe_seconds = int(params.get("timeframe_seconds", default_timeframe_seconds))
    volume_mult = float(params.get("volume_mult", 3.0))
    use_closed_bar = bool(params.get("use_closed_bar", True))
    # 计算仅需最近 2 根已收盘 K 线；bars 仅用于 Worker 订阅历史长度
    min_bars = 3
    _ = timeframe_seconds

    is_rise = direction_mode == "rise"
    mode_label = "上涨放量" if is_rise else "下跌放量"
    signal_dir = "做多" if is_rise else "做空"

    signal = StrategySignal(
        strategy_slug=slug,
        strategy_name=name,
        symbol=symbol,
        contract_name=contract_name,
        triggered=False,
        scan_time="",
        direction="观望",
        summary="未触发",
        confidence=0,
        details={},
    )

    k = kline_data.get(timeframe)
    if k is None:
        signal.summary = f"缺少{timeframe} K线"
        return signal
    if len(k) < min_bars:
        signal.summary = f"数据不足(需>={min_bars}根, 当前{len(k)})"
        return signal

    open_ = k["open"].astype(float)
    close = k["close"].astype(float)
    vol = k["volume"].astype(float)

    idx = -2 if use_closed_bar else -1
    prev = idx - 1

    o = float(open_.iloc[idx])
    c = float(close.iloc[idx])
    v = float(vol.iloc[idx])
    v_prev = float(vol.iloc[prev])

    def _bar_time(i: int) -> str | None:
        if "datetime" not in k.columns or len(k) < abs(i):
            return None
        try:
            ts = pd.to_datetime(k["datetime"].iloc[i], unit="ns", utc=True)
            ts = ts.tz_convert(_CN_TZ)
            return ts.strftime("%Y-%m-%d %H:%M")
        except Exception:
            return None

    signal.price = c
    if float(close.iloc[prev - 1]) != 0:
        signal.change_pct = (c / float(close.iloc[prev - 1]) - 1) * 100

    vol_ratio = v / v_prev if v_prev > 0 else 0.0
    move_pct = (c - o) / o * 100 if o > 0 else 0.0

    direction_ok = (c > o) if is_rise else (c < o)
    volume_ok = v > v_prev * volume_mult
    triggered = direction_ok and volume_ok

    signal.details = {
        "timeframe": timeframe,
        "bar_mode": "closed" if use_closed_bar else "realtime",
        "scan_mode": "bar_close",
        "bar_period_seconds": timeframe_seconds,
        "direction_mode": direction_mode,
        "cond_direction_ok": direction_ok,
        "cond_volume_surge": volume_ok,
        "vol_ratio": round(vol_ratio, 2),
        "volume_mult": volume_mult,
        "bar_move_pct": round(move_pct, 3),
        "prev_volume": round(v_prev, 0),
        "curr_volume": round(v, 0),
        "curr_bar_time": _bar_time(idx),
        "prev_bar_time": _bar_time(prev),
    }

    bar_tag = "阳线" if c > o else ("阴线" if c < o else "十字")

    if triggered:
        signal.triggered = True
        signal.direction = signal_dir
        signal.confidence = 4 if vol_ratio >= volume_mult * 1.5 else 3
        signal.summary = (
            f"[{timeframe}] {mode_label}: {bar_tag} "
            f"量比{vol_ratio:.1f}x, 涨跌{move_pct:+.2f}%"
        )
    else:
        reasons: list[str] = []
        if not direction_ok:
            reasons.append("非阳线" if is_rise else "非阴线")
        if not volume_ok:
            reasons.append(f"量比不足({vol_ratio:.1f}x<{volume_mult}x)")
        if direction_ok and not volume_ok:
            signal.confidence = 2
        elif volume_ok and not direction_ok:
            signal.confidence = 1
        signal.summary = f"[{timeframe}] {mode_label}未触发" + (
            f"({'; '.join(reasons)})" if reasons else ""
        )

    return signal
