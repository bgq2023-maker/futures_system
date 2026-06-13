"""持仓止损监控 — 5m 均线分级预警（用户在「全部合约」右键加入）.

做多持仓（5m 收盘价）：
  1. 跌破 MA20 → 一级预警
  2. 跌破 MA30 → 二级预警
  3. 跌破 MA60 → 三级红色触发

做空持仓：涨破 MA20 / MA30 / MA60，逻辑相反。
取当前满足的最高级别（跌破越深 / 涨破越高，级别越高）。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from src.position_store import load_positions

from ..bar_schedule import default_history_bars
from ..base import BaseQuantStrategy, StrategySignal


def _sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def _ma_alert_level(
    price: float,
    ma20: float,
    ma30: float,
    ma60: float,
    *,
    direction: str,
) -> int:
    """返回 0=安全, 1/2/3=预警级别（取最严重一档）。"""
    if direction == "long":
        if price < ma60:
            return 3
        if price < ma30:
            return 2
        if price < ma20:
            return 1
        return 0

    if price > ma60:
        return 3
    if price > ma30:
        return 2
    if price > ma20:
        return 1
    return 0


_LEVEL_SUMMARY_LONG = {
    0: "持仓安全：5m收盘在MA20上方",
    1: "一级预警：5m收盘跌破MA20",
    2: "二级预警：5m收盘跌破MA30",
    3: "三级止损：5m收盘跌破MA60",
}
_LEVEL_SUMMARY_SHORT = {
    0: "持仓安全：5m收盘在MA20下方",
    1: "一级预警：5m收盘涨破MA20",
    2: "二级预警：5m收盘涨破MA30",
    3: "三级止损：5m收盘涨破MA60",
}
_LEVEL_CONFIDENCE = {0: 1, 1: 2, 2: 3, 3: 5}


class PositionStopLossStrategy(BaseQuantStrategy):
    """5m MA20/30/60 分级止损监控."""

    @property
    def slug(self) -> str:
        return "position_stop_loss"

    @property
    def name(self) -> str:
        return "止损监控"

    @property
    def description(self) -> str:
        return (
            "全部合约右键加入仓位；5m收盘做多跌破MA20/30/60（做空涨破）逐级预警，"
            "破MA60为红色触发；启动拉取历史K线（5m×100）"
        )

    @property
    def bar_aligned_scan(self) -> bool:
        return True

    @property
    def bar_period_seconds(self) -> int:
        return 300

    @property
    def scan_at_session_open(self) -> bool:
        return True

    @property
    def required_timeframes(self) -> list[tuple[str, int, int]]:
        cfg_bars = self.params.get("bars")
        bars = default_history_bars(300, int(cfg_bars) if cfg_bars is not None else 100)
        return [("5min", 300, bars)]

    def get_monitor_positions(self) -> list[dict[str, Any]]:
        return load_positions()

    def compute(
        self,
        symbol: str,
        contract_name: str,
        kline_data: dict[str, Any],
    ) -> StrategySignal:
        p = self.params
        ma_fast = int(p.get("ma_fast", 20))
        ma_mid = int(p.get("ma_mid", 30))
        ma_slow = int(p.get("ma_slow", 60))

        signal = StrategySignal(
            strategy_slug=self.slug,
            strategy_name=self.name,
            symbol=symbol,
            contract_name=contract_name,
            triggered=False,
            scan_time="",
            direction="观望",
            summary="未监控",
            confidence=0,
            details={},
        )

        pos = getattr(self, "_active_position", None)
        if not pos or pos.get("symbol") != symbol:
            return signal

        k5 = kline_data.get("5min")
        min_bars = ma_slow + 2
        if k5 is None or len(k5) < min_bars:
            signal.summary = f"数据不足(5m={0 if k5 is None else len(k5)},需>={min_bars})"
            return signal

        close5 = k5["close"].astype(float)
        price = float(close5.iloc[-1])
        signal.price = price
        if len(close5) >= 2 and float(close5.iloc[-2]) != 0:
            signal.change_pct = (price / float(close5.iloc[-2]) - 1) * 100

        ma20_s = _sma(close5, ma_fast)
        ma30_s = _sma(close5, ma_mid)
        ma60_s = _sma(close5, ma_slow)
        ma20 = float(ma20_s.iloc[-1])
        ma30 = float(ma30_s.iloc[-1])
        ma60 = float(ma60_s.iloc[-1])

        if any(v != v for v in (ma20, ma30, ma60)):
            signal.summary = "均线计算中(NaN)"
            return signal

        direction = pos.get("direction", "long")
        entry = float(pos.get("entry_price", price))
        pos_id = pos.get("id", "")

        level = _ma_alert_level(
            price, ma20, ma30, ma60, direction=direction
        )
        summaries = _LEVEL_SUMMARY_LONG if direction == "long" else _LEVEL_SUMMARY_SHORT
        dir_label = "做多" if direction == "long" else "做空"

        if direction == "long":
            pnl_pct = ((price - entry) / entry * 100) if entry else 0
        else:
            pnl_pct = ((entry - price) / entry * 100) if entry else 0

        signal.direction = dir_label
        signal.confidence = _LEVEL_CONFIDENCE[level]
        signal.triggered = level >= 3
        signal.summary = f"{summaries[level]}，浮盈{pnl_pct:+.2f}%"
        signal.details = {
            "position_id": pos_id,
            "entry_price": round(entry, 4),
            "ma20_5m": round(ma20, 4),
            "ma30_5m": round(ma30, 4),
            "ma60_5m": round(ma60, 4),
            "alert_level": level,
            "alert_label": ["安全", "一级", "二级", "三级"][level],
            "pnl_pct": round(pnl_pct, 2),
            "direction_raw": direction,
        }
        return signal
