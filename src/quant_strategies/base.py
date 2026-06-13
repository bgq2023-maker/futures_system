"""Quantitative strategy base class for futures system.

Subclasses implement compute() which takes K-line data and returns signals.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class StrategySignal:
    """A single signal from a strategy."""
    strategy_slug: str          # e.g. "guillotine_beheading"
    strategy_name: str          # e.g. "断头铡刀"
    symbol: str                 # e.g. "SHFE.rb2509"
    contract_name: str          # e.g. "螺纹钢2509"
    triggered: bool             # True if signal fires
    scan_time: str              # signal generated at

    # Direction
    direction: str = ""         # "做多" / "做空" / "观望"

    # Summary
    summary: str = ""           # one-line human readable
    confidence: int = 0         # 1-5

    # Detail values for dashboard rendering
    details: dict[str, Any] = field(default_factory=dict)

    # Current market context
    price: float | None = None
    change_pct: float | None = None


class BaseQuantStrategy(ABC):
    """Base class for all quant strategies."""

    def __init__(self) -> None:
        self._params: dict[str, Any] = {}

    def apply_config(self, config: dict | None) -> None:
        """Load per-strategy params from config.yaml → strategies.<slug>."""
        self._params = {}
        if not config:
            return
        block = config.get("strategies", {}).get(self.slug, {}) or {}
        self._params = {
            k: v for k, v in block.items() if k != "enabled"
        }

    @property
    def params(self) -> dict[str, Any]:
        """Strategy parameters from config.yaml (read-only view)."""
        return dict(self._params)

    @property
    @abstractmethod
    def slug(self) -> str:
        """Unique identifier, e.g. 'guillotine_beheading'."""
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Display name, e.g. '断头铡刀'."""
        ...

    @property
    @abstractmethod
    def description(self) -> str:
        """Short explanation for dashboard."""
        ...

    @property
    def required_timeframes(self) -> list[tuple[str, int, int]]:
        """List of (label, seconds, bars) tuples.

        Example: [("30min", 1800, 30), ("15min", 900, 20)]
        Each entry gets fetched and passed to compute().
        """
        return []

    @property
    def scan_interval(self) -> int:
        """扫描间隔（秒）。默认30秒，重写此属性可设置更长间隔。

        例如：15分钟扫描一次的策略返回 900。
        不影响数据泵取（持续接收实时数据），只影响策略计算频率。

        若 bar_aligned_scan 为 True，则按 K 线收盘时间点触发，忽略本间隔。
        """
        return 30

    @property
    def bar_aligned_scan(self) -> bool:
        """True 时仅在 K 线收盘时刻（对齐交易时段开盘）触发策略计算。"""
        return False

    @property
    def bar_period_seconds(self) -> int | None:
        """bar_aligned_scan 为 True 时必填：K 线周期（秒），如 60/300/1800。"""
        return None

    @property
    def scan_at_session_open(self) -> bool:
        """5m/30m 策略可在各交易时段开盘分钟额外触发一次（使用跨时段历史 K 线）。"""
        return False

    @abstractmethod
    def compute(
        self,
        symbol: str,
        contract_name: str,
        kline_data: dict[str, Any],
    ) -> StrategySignal:
        """Compute signal for one futures contract.

        Args:
            symbol: e.g. "SHFE.rb2509"
            contract_name: e.g. "螺纹钢2509"
            kline_data: dict {label: pandas DataFrame with K-line columns}
                        Each DataFrame has columns: open, close, high, low, volume, open_oi

        Returns:
            StrategySignal with triggered=True/False
        """
        ...
