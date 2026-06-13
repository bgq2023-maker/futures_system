"""上涨/下跌放量策略基类 — K 线收盘对齐扫描."""

from __future__ import annotations

from typing import Any, Literal

from ..base import BaseQuantStrategy, StrategySignal
from ..bar_schedule import default_history_bars
from ._volume_surge_core import DirectionMode, compute_volume_surge_signal


class VolumeSurgeBase(BaseQuantStrategy):
    """按 K 线周期在固定收盘时间点扫描（对齐各交易时段开盘）。"""

    _TF: str
    _SECONDS: int
    _DIRECTION: DirectionMode

    @property
    def bar_aligned_scan(self) -> bool:
        return True

    @property
    def bar_period_seconds(self) -> int:
        return self._SECONDS

    @property
    def scan_at_session_open(self) -> bool:
        # 5m/30m 仅在 K 线收盘时刻扫描，不在时段开盘时提前预警
        return False

    @property
    def required_timeframes(self) -> list[tuple[str, int, int]]:
        cfg_bars = self.params.get("bars")
        bars = default_history_bars(
            self._SECONDS,
            int(cfg_bars) if cfg_bars is not None else None,
        )
        return [(self._TF, self._SECONDS, bars)]

    def compute(
        self,
        symbol: str,
        contract_name: str,
        kline_data: dict[str, Any],
    ) -> StrategySignal:
        return compute_volume_surge_signal(
            slug=self.slug,
            name=self.name,
            symbol=symbol,
            contract_name=contract_name,
            kline_data=kline_data,
            params=self.params,
            default_timeframe=self._TF,
            default_timeframe_seconds=self._SECONDS,
            direction_mode=self._DIRECTION,
        )
