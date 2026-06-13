"""急跌放量策略公共逻辑 — 连续阴线 + 量能放大 + MA30 实体击穿."""

from __future__ import annotations

from typing import Any

import pandas as pd

from ..base import StrategySignal


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def body_crosses_ma30_down(open_: float, close: float, ma30: float) -> bool:
    """阴线实体向下击穿 MA30：开盘在 MA30 之上，收盘在 MA30 之下。"""
    if open_ <= close:
        return False
    return open_ >= ma30 and close <= ma30


def compute_sharp_drop_signal(
    *,
    slug: str,
    name: str,
    symbol: str,
    contract_name: str,
    kline_data: dict[str, Any],
    params: dict[str, Any],
    default_timeframe: str,
    default_timeframe_seconds: int,
    default_scan_interval: int,
) -> StrategySignal:
    timeframe = str(params.get("timeframe", default_timeframe))
    timeframe_seconds = int(params.get("timeframe_seconds", default_timeframe_seconds))
    ma_period = int(params.get("ma_period", 30))
    volume_mult = float(params.get("volume_mult", 3.0))
    use_closed_bar = bool(params.get("use_closed_bar", True))
    _ = timeframe_seconds  # 保留供 config 与 data_worker 订阅使用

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
    min_bars = ma_period + 3
    if k is None:
        signal.summary = f"缺少{timeframe} K线"
        return signal
    if len(k) < min_bars:
        signal.summary = f"数据不足(需>={min_bars}根, 当前{len(k)})"
        return signal

    open_ = k["open"].astype(float)
    close = k["close"].astype(float)
    vol = k["volume"].astype(float)
    ma30_s = sma(close, ma_period)

    idx = -2 if use_closed_bar else -1
    prev = idx - 1

    o2, c2, v2 = float(open_.iloc[idx]), float(close.iloc[idx]), float(vol.iloc[idx])
    o1, c1, v1 = float(open_.iloc[prev]), float(close.iloc[prev]), float(vol.iloc[prev])
    ma2 = float(ma30_s.iloc[idx])
    ma1 = float(ma30_s.iloc[prev])

    signal.price = c2
    if float(close.iloc[prev - 1]) != 0:
        signal.change_pct = (c2 / float(close.iloc[prev - 1]) - 1) * 100

    if any(v != v for v in (ma1, ma2)):
        signal.summary = "MA30 计算中(NaN)"
        return signal

    con1 = c1 < o1 and c2 < o2
    vol_ratio = v2 / v1 if v1 > 0 else 0.0
    con2 = v2 > v1 * volume_mult
    cross1 = body_crosses_ma30_down(o1, c1, ma1)
    cross2 = body_crosses_ma30_down(o2, c2, ma2)
    con3 = cross1 or cross2
    triggered = con1 and con2 and con3

    drop1_pct = (o1 - c1) / o1 * 100 if o1 > 0 else 0.0
    drop2_pct = (o2 - c2) / o2 * 100 if o2 > 0 else 0.0

    signal.details = {
        "timeframe": timeframe,
        "bar_mode": "closed" if use_closed_bar else "realtime",
        "ma_period": ma_period,
        "scan_mode": "bar_close",
        "bar_period_seconds": int(params.get("timeframe_seconds", default_timeframe_seconds)),
        "cond_con1_two_bears": con1,
        "cond_con2_volume_surge": con2,
        "cond_con3_ma30_cross": con3,
        "vol_ratio": round(vol_ratio, 2),
        "volume_mult": volume_mult,
        "bar1_drop_pct": round(drop1_pct, 3),
        "bar2_drop_pct": round(drop2_pct, 3),
        "bar1_cross_ma30": cross1,
        "bar2_cross_ma30": cross2,
        "ma30_bar1": round(ma1, 4),
        "ma30_bar2": round(ma2, 4),
    }

    if triggered:
        signal.triggered = True
        signal.direction = "做空"
        signal.confidence = 4 if vol_ratio >= volume_mult * 1.5 else 3
        cross_tag = "两根均击穿" if cross1 and cross2 else (
            "第1根击穿" if cross1 else "第2根击穿"
        )
        signal.summary = (
            f"[{timeframe}] 急跌放量: 连续2阴, 量比{vol_ratio:.1f}x, "
            f"跌{drop1_pct:.2f}%→{drop2_pct:.2f}%, MA30{cross_tag}"
        )
    else:
        reasons: list[str] = []
        if not con1:
            reasons.append("非连续2根阴线")
        if not con2:
            reasons.append(f"量比不足({vol_ratio:.1f}x<{volume_mult}x)")
        if not con3:
            reasons.append("未实体击穿MA30")
        if con1 and con2 and not con3:
            signal.confidence = 2
        elif con1 or con2:
            signal.confidence = 1
        signal.summary = f"[{timeframe}] 未触发" + (
            f"({'; '.join(reasons)})" if reasons else ""
        )

    return signal
