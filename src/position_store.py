"""用户手动加入的持仓止损清单（与策略扫描分离存储）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
POSITIONS_PATH = ROOT / "data" / "position_stops.json"


def _default_doc() -> dict[str, Any]:
    return {"positions": []}


def load_positions() -> list[dict[str, Any]]:
    if not POSITIONS_PATH.exists():
        return []
    try:
        with open(POSITIONS_PATH, encoding="utf-8") as f:
            data = json.load(f) or {}
        positions = data.get("positions", [])
        return positions if isinstance(positions, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def save_positions(positions: list[dict[str, Any]]) -> None:
    POSITIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(POSITIONS_PATH, "w", encoding="utf-8") as f:
        json.dump({"positions": positions}, f, ensure_ascii=False, indent=2)


def find_position(symbol: str, direction: str | None = None) -> dict[str, Any] | None:
    direction = (direction or "").strip().lower()
    for p in load_positions():
        if p.get("symbol") != symbol:
            continue
        if direction and p.get("direction") != direction:
            continue
        return p
    return None


def add_position(
    *,
    symbol: str,
    contract_name: str,
    direction: str,
    entry_price: float,
    atr_mult: float = 1.5,
    stop_price: float | None = None,
) -> dict[str, Any]:
    direction = direction.strip().lower()
    if direction not in ("long", "short"):
        raise ValueError("direction 须为 long 或 short")

    positions = load_positions()
    positions = [
        p for p in positions
        if not (p.get("symbol") == symbol and p.get("direction") == direction)
    ]

    pos = {
        "id": uuid.uuid4().hex[:12],
        "symbol": symbol,
        "contract_name": contract_name,
        "direction": direction,
        "entry_price": round(float(entry_price), 4),
        "atr_mult": round(float(atr_mult), 4),
        "stop_price": round(float(stop_price), 4) if stop_price is not None else None,
        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    positions.append(pos)
    save_positions(positions)
    return pos


def remove_position(position_id: str) -> bool:
    position_id = (position_id or "").strip()
    if not position_id:
        return False
    positions = load_positions()
    new_list = [p for p in positions if p.get("id") != position_id]
    if len(new_list) == len(positions):
        return False
    save_positions(new_list)
    return True


def remove_position_by_symbol(
    symbol: str,
    direction: str | None = None,
) -> bool:
    """按合约代码（及可选方向）移除；用于 id 与缓存不一致时的兜底。"""
    symbol = (symbol or "").strip()
    if not symbol:
        return False
    direction = (direction or "").strip().lower() or None
    positions = load_positions()
    new_list = [
        p for p in positions
        if not (
            p.get("symbol") == symbol
            and (direction is None or p.get("direction") == direction)
        )
    ]
    if len(new_list) == len(positions):
        return False
    save_positions(new_list)
    return True


def update_stop_price(position_id: str, stop_price: float) -> bool:
    positions = load_positions()
    updated = False
    for p in positions:
        if p.get("id") == position_id:
            p["stop_price"] = round(float(stop_price), 4)
            updated = True
            break
    if updated:
        save_positions(positions)
    return updated


def monitor_symbols() -> set[str]:
    return {p["symbol"] for p in load_positions() if p.get("symbol")}
