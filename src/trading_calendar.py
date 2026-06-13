"""交易日历 — 周末、法定节假日、交易时段综合判断."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from src.trigger_store import session_for_time

CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "trading_calendar.json"

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


@dataclass
class MarketStatus:
    trading_day: bool
    in_session: bool
    market_active: bool
    reason: str
    session_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trading_day": self.trading_day,
            "in_session": self.in_session,
            "market_active": self.market_active,
            "market_status": self.reason,
            "session_id": self.session_id,
        }


class TradingCalendar:
    """优先使用天勤交易日历缓存，辅以 config 手动节假日/调休日。"""

    def __init__(
        self,
        *,
        holidays: list[str] | None = None,
        makeup_days: list[str] | None = None,
    ):
        self._holidays: set[str] = set(holidays or [])
        self._makeup_days: set[str] = set(makeup_days or [])
        self._tq_days: dict[str, bool] = {}
        self._cache_updated: str | None = None

    @classmethod
    def from_config(cls, cfg: dict | None) -> TradingCalendar:
        cal_cfg = (cfg or {}).get("trading_calendar") or {}
        inst = cls(
            holidays=cal_cfg.get("holidays") or [],
            makeup_days=cal_cfg.get("makeup_days") or [],
        )
        inst.load_cache()
        return inst

    def load_cache(self, path: Path | None = None) -> None:
        path = path or CACHE_PATH
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._cache_updated = raw.get("updated")
            days = raw.get("days") or {}
            self._tq_days = {str(k): bool(v) for k, v in days.items()}
        except Exception:
            self._tq_days = {}

    def save_cache(self, path: Path | None = None) -> None:
        path = path or CACHE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "updated": self._cache_updated or date.today().isoformat(),
                    "days": self._tq_days,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def refresh_from_tqsdk(self, api: Any, *, past_days: int = 7, future_days: int = 90) -> int:
        """从天勤拉取交易日历并写入本地缓存。返回更新天数。"""
        today = date.today()
        start = today - timedelta(days=past_days)
        end = today + timedelta(days=future_days)
        try:
            df = api.get_trading_calendar(start_dt=start, end_dt=end)
        except Exception as e:
            print(f"[calendar] 天勤交易日历拉取失败: {e}")
            return 0

        count = 0
        for _, row in df.iterrows():
            d = row["date"]
            if hasattr(d, "date"):
                d = d.date()
            elif isinstance(d, str):
                d = date.fromisoformat(d[:10])
            key = d.isoformat()
            self._tq_days[key] = bool(row["trading"])
            count += 1
        self._cache_updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.save_cache()
        print(f"[calendar] 已更新交易日历 {count} 天（{start} ~ {end}）")
        return count

    def _date_key(self, dt: datetime | date) -> str:
        if isinstance(dt, datetime):
            return dt.date().isoformat()
        return dt.isoformat()

    def is_trading_day(self, dt: datetime | date | None = None) -> bool:
        dt = dt or datetime.now()
        key = self._date_key(dt)

        if key in self._makeup_days:
            return True
        if key in self._holidays:
            return False
        if key in self._tq_days:
            return self._tq_days[key]

        d = dt.date() if isinstance(dt, datetime) else dt
        return d.weekday() < 5

    def evaluate(
        self,
        dt: datetime | None = None,
        sessions: list[dict] | None = None,
    ) -> MarketStatus:
        dt = dt or datetime.now()
        sessions = sessions or []

        if not self.is_trading_day(dt):
            d = dt.date()
            if d.weekday() >= 5:
                reason = f"周末休市（{_WEEKDAY_CN[d.weekday()]}）"
            elif self._date_key(dt) in self._holidays:
                reason = "法定节假日休市"
            else:
                reason = "休市日（非法定交易日）"
            return MarketStatus(
                trading_day=False,
                in_session=False,
                market_active=False,
                reason=reason,
            )

        sess_id = session_for_time(dt, sessions) if sessions else None
        if not sess_id:
            return MarketStatus(
                trading_day=True,
                in_session=False,
                market_active=False,
                reason="非交易时段",
            )

        return MarketStatus(
            trading_day=True,
            in_session=True,
            market_active=True,
            reason="交易中",
            session_id=sess_id,
        )


def evaluate_market(
    cfg: dict | None,
    dt: datetime | None = None,
    *,
    calendar: TradingCalendar | None = None,
) -> MarketStatus:
    cal = calendar or TradingCalendar.from_config(cfg)
    sessions = ((cfg or {}).get("trigger_tracking") or {}).get("sessions") or []
    return cal.evaluate(dt, sessions)
