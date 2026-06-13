"""下跌放量 · 5 分钟 — 新收阴线且量能 > 上一根 3 倍."""

from __future__ import annotations

from ._volume_surge_base import VolumeSurgeBase


class FallVolumeSurge5mStrategy(VolumeSurgeBase):
    _TF = "5min"
    _SECONDS = 300
    _DIRECTION = "fall"

    @property
    def slug(self) -> str:
        return "fall_volume_surge_5m"

    @property
    def name(self) -> str:
        return "下跌放量·5分钟"

    @property
    def description(self) -> str:
        return "5 分钟 K 线收盘：阴线且成交量 > 上一根 3 倍，做空信号"
