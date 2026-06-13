"""Scanner — runs all strategies on all watched contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .base import BaseQuantStrategy, StrategySignal
from .registry import get_enabled_strategies
from ..data_provider import TqDataProvider


def scan_all_signals(
    provider: TqDataProvider,
    watchlist: list[dict],
    config: dict | None = None,
    strategies: list[BaseQuantStrategy] | None = None,
) -> dict[str, list[dict]]:
    """Run all strategies on all contracts.

    Args:
        provider: TqDataProvider instance
        watchlist: [{symbol, name}, ...]
        config: optional config dict
        strategies: if None, auto-discover enabled ones

    Returns:
        {strategy_slug: [signal_dict, ...]}
    """
    if strategies is None:
        strategies = get_enabled_strategies(config)

    # Collect all required timeframes
    timeframes: dict[str, tuple[int, int]] = {}
    for strategy in strategies:
        for label, seconds, bars in strategy.required_timeframes:
            if label not in timeframes:
                timeframes[label] = (seconds, bars)

    # Fetch data per-contract with individual timeouts
    now_str = datetime.now().strftime("%H:%M:%S")
    print(f"  [scanner] 获取 {len(watchlist)} 个品种数据...")
    all_klines = provider.fetch_all(watchlist, timeframes, timeout_per=5.0)
    print(f"  [scanner] {len(all_klines)}/{len(watchlist)} 个品种有数据")

    # Run strategies
    name_map = {item["symbol"]: item.get("name", item["symbol"]) for item in watchlist}
    results: dict[str, list[dict]] = {s.slug: [] for s in strategies}

    for symbol, klines in all_klines.items():
        contract_name = name_map.get(symbol, symbol)

        # Check if all required timeframes are available
        missing = [label for label in timeframes if label not in klines]
        if missing:
            signal = StrategySignal(
                strategy_slug=strategies[0].slug,
                strategy_name=strategies[0].name,
                symbol=symbol,
                contract_name=contract_name,
                triggered=False,
                scan_time=now_str,
                summary=f"缺少数据: {','.join(missing)}",
            )
            for s in strategies:
                results[s.slug].append(signal)
            continue

        for strategy in strategies:
            try:
                signal = strategy.compute(symbol, contract_name, klines)
                signal.scan_time = now_str
                results[strategy.slug].append(signal)
            except Exception as e:
                results[strategy.slug].append(
                    StrategySignal(
                        strategy_slug=strategy.slug,
                        strategy_name=strategy.name,
                        symbol=symbol,
                        contract_name=contract_name,
                        triggered=False,
                        scan_time=now_str,
                        summary=f"计算错误: {e}",
                    )
                )

    # Serialize
    serialized: dict[str, list[dict]] = {}
    for slug, signals in results.items():
        serialized[slug] = [_signal_to_dict(s) for s in signals]
    return serialized


def _signal_to_dict(s: StrategySignal) -> dict:
    import math

    def safe(v):
        if v is None:
            return None
        if isinstance(v, (float, int)):
            if math.isinf(v) or math.isnan(v):
                return None
            return v
        if hasattr(v, "item"):
            v = v.item()
            if math.isinf(v) or math.isnan(v):
                return None
            return v
        return v

    return {
        "strategy_slug": s.strategy_slug,
        "strategy_name": s.strategy_name,
        "symbol": s.symbol,
        "contract_name": s.contract_name,
        "triggered": s.triggered,
        "scan_time": s.scan_time,
        "direction": s.direction,
        "summary": s.summary,
        "confidence": s.confidence,
        "details": {k: safe(v) for k, v in (s.details or {}).items()},
        "price": safe(s.price),
        "change_pct": safe(s.change_pct),
    }
