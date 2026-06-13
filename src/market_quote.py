"""从 TqSdk Quote 提取与行情软件一致的现价、日涨跌幅."""

from __future__ import annotations

import math
from typing import Any


def _finite(v: float) -> bool:
    return v == v and math.isfinite(v)


def price_and_change_pct_from_quote(
    quote: Any,
    *,
    basis: str = "pre_settlement",
) -> tuple[float | None, float | None, str]:
    """返回 (最新价, 涨跌幅%, 基准说明).

    basis:
      - pre_settlement: 相对昨结算（国内期货软件最常见）
      - pre_close: 相对昨收盘
    """
    if quote is None:
        return None, None, basis

    last = float(getattr(quote, "last_price", float("nan")))
    if not _finite(last) or last == 0:
        last = float(getattr(quote, "close", float("nan")))
    if not _finite(last) or last == 0:
        return None, None, basis

    if basis == "pre_close":
        ref = float(getattr(quote, "pre_close", float("nan")))
        ref_label = "昨收"
    else:
        ref = float(getattr(quote, "pre_settlement", float("nan")))
        ref_label = "昨结算"
        if not _finite(ref) or ref == 0:
            ref = float(getattr(quote, "pre_close", float("nan")))
            ref_label = "昨收"

    if not _finite(ref) or ref == 0:
        return last, None, ref_label

    pct = (last - ref) / ref * 100.0
    return last, pct, ref_label


def apply_quote_to_signal_dict(d: dict, quote: Any, *, basis: str = "pre_settlement") -> None:
    """用行情快照覆盖信号里的 price / change_pct（看板展示用）."""
    price, pct, ref_label = price_and_change_pct_from_quote(quote, basis=basis)
    if price is not None:
        d["price"] = price
    if pct is not None:
        d["change_pct"] = round(pct, 3)
        d["change_pct_basis"] = ref_label
