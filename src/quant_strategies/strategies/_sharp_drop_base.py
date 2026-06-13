"""急跌放量策略基类 — K 线收盘对齐扫描."""

from __future__ import annotations

from typing import Any

from ..base import BaseQuantStrategy, StrategySignal
from ..bar_schedule import default_history_bars
from ._sharp_drop_core import compute_sharp_drop_signal


class SharpDropVolumeBase(BaseQuantStrategy):
    """按 K 线周期在固定收盘时间点扫描（对齐各交易时段开盘）。"""

    _TF: str
    _SECONDS: int

    @property
    def bar_aligned_scan(self) -> bool:
        return True

    @property
    def bar_period_seconds(self) -> int:
        return self._SECONDS

    @property
    def scan_at_session_open(self) -> bool:
        return False

    @property
    def required_timeframes(self) -> list[tuple[str, int, int]]:
        ma_period = int(self.params.get("ma_period", 30))
        cfg_bars = self.params.get("bars")
        bars = default_history_bars(
            self._SECONDS,
            int(cfg_bars) if cfg_bars is not None else None,
        )
        bars = max(bars, ma_period + 5)
        return [(self._TF, self._SECONDS, bars)]

    def compute(
        self,
        symbol: str,
        contract_name: str,
        kline_data: dict[str, Any],
    ) -> StrategySignal:
        return compute_sharp_drop_signal(
            slug=self.slug,
            name=self.name,
            symbol=symbol,
            contract_name=contract_name,
            kline_data=kline_data,
            params=self.params,
            default_timeframe=self._TF,
            default_timeframe_seconds=self._SECONDS,
            default_scan_interval=self._SECONDS,
        )
