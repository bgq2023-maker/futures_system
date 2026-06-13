"""Strategy registry — discovers strategies and provides query interface."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any

from .base import BaseQuantStrategy


_REGISTRY: dict[str, type[BaseQuantStrategy]] = {}


def discover_strategies() -> None:
    """Scan strategies package and register all subclasses."""
    from . import strategies as pkg

    for _, module_name, _ in pkgutil.iter_modules(pkg.__path__):
        full_name = f"{pkg.__name__}.{module_name}"
        module = importlib.import_module(full_name)
        for attr_name in dir(module):
            obj = getattr(module, attr_name)
            if (
                isinstance(obj, type)
                and issubclass(obj, BaseQuantStrategy)
                and obj is not BaseQuantStrategy
            ):
                try:
                    inst = obj()
                    _REGISTRY[inst.slug] = obj
                except Exception:
                    pass


def get_strategy(slug: str) -> type[BaseQuantStrategy]:
    if slug not in _REGISTRY:
        raise KeyError(f"Strategy '{slug}' not found. Available: {list(_REGISTRY)}")
    return _REGISTRY[slug]


def list_strategies() -> dict[str, dict[str, Any]]:
    """Return metadata for all registered strategies."""
    result = {}
    for slug, cls in _REGISTRY.items():
        try:
            inst = cls()
            result[slug] = {
                "name": inst.name,
                "description": inst.description,
                "required_timeframes": [
                    {"label": label, "seconds": secs, "bars": bars}
                    for label, secs, bars in inst.required_timeframes
                ],
            }
        except Exception as e:
            result[slug] = {"name": slug, "description": f"Error: {e}"}
    return result


def get_enabled_strategies(config: dict | None = None) -> list[BaseQuantStrategy]:
    """Return instantiated strategies that are enabled in config."""
    strategies = []
    for slug, cls in _REGISTRY.items():
        if config:
            enabled = config.get("strategies", {}).get(slug, {}).get("enabled", True)
        else:
            enabled = True
        if enabled:
            inst = cls()
            inst.apply_config(config)
            strategies.append(inst)
    return strategies


def compute_all_signals(
    provider: Any,
    watchlist: list[dict],
    config: dict | None = None,
    strategies: list[BaseQuantStrategy] | None = None,
) -> dict[str, list[dict]]:
    """Run all enabled strategies on all contracts using batch data fetch.

    Args:
        provider: TqDataProvider instance
        watchlist: list of {symbol, name}
        config: config dict (for strategy params)
        strategies: if provided, use these

    Returns:
        {strategy_slug: [signal_dict, ...]}
    """
    from .scanner import scan_all_signals
    return scan_all_signals(provider, watchlist, config, strategies)


# Auto-discover on import
discover_strategies()
