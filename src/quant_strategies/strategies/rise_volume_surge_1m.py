"""上涨放量 · 1 分钟 — 新收阳线且量能 > 上一根 3 倍."""

from __future__ import annotations

from ._volume_surge_base import VolumeSurgeBase


class RiseVolumeSurge1mStrategy(VolumeSurgeBase):
    _TF = "1min"
    _SECONDS = 60
    _DIRECTION = "rise"

    @property
    def slug(self) -> str:
        return "rise_volume_surge_1m"

    @property
    def name(self) -> str:
        return "上涨放量·1分钟"

    @property
    def description(self) -> str:
        return "1 分钟 K 线收盘：阳线且成交量 > 上一根 3 倍，做多信号"
