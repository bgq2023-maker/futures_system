#!/usr/bin/env python3
"""Refresh config.yaml watchlist to night-session main futures contracts.

Default behavior writes TqSdk main-continuous symbols, for example
KQ.m@SHFE.rb. These symbols always follow the current main contract.

Use --resolve to ask TqSdk for the current underlying contract month and write
the concrete symbol, for example SHFE.rb2610.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml

from src.sector_pulse import DEFAULT_PRODUCT_SECTOR, product_code


NIGHT_MAIN_PRODUCTS: list[dict[str, str]] = [
    # SHFE: continuous trading products
    {"symbol": "KQ.m@SHFE.ru", "name": "橡胶主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.rb", "name": "螺纹钢主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.hc", "name": "热轧卷板主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.bu", "name": "沥青主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.fu", "name": "燃料油主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.sp", "name": "纸浆主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.br", "name": "丁二烯橡胶主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.cu", "name": "沪铜主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.al", "name": "沪铝主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.zn", "name": "沪锌主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.pb", "name": "沪铅主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.ni", "name": "沪镍主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.sn", "name": "沪锡主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.ao", "name": "氧化铝主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.ss", "name": "不锈钢主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.au", "name": "沪金主力", "exchange": "SHFE"},
    {"symbol": "KQ.m@SHFE.ag", "name": "沪银主力", "exchange": "SHFE"},

    # INE
    {"symbol": "KQ.m@INE.nr", "name": "20号胶主力", "exchange": "INE"},
    {"symbol": "KQ.m@INE.lu", "name": "低硫燃料油主力", "exchange": "INE"},
    {"symbol": "KQ.m@INE.bc", "name": "国际铜主力", "exchange": "INE"},
    {"symbol": "KQ.m@INE.sc", "name": "原油主力", "exchange": "INE"},

    # DCE night-session products
    {"symbol": "KQ.m@DCE.a", "name": "豆一主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.b", "name": "豆二主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.m", "name": "豆粕主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.y", "name": "豆油主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.p", "name": "棕榈油主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.c", "name": "玉米主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.cs", "name": "玉米淀粉主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.rr", "name": "粳米主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.l", "name": "聚乙烯主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.v", "name": "PVC主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.pp", "name": "聚丙烯主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.i", "name": "铁矿石主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.j", "name": "焦炭主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.jm", "name": "焦煤主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.eg", "name": "乙二醇主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.eb", "name": "苯乙烯主力", "exchange": "DCE"},
    {"symbol": "KQ.m@DCE.pg", "name": "液化石油气主力", "exchange": "DCE"},

    # CZCE night-session products
    {"symbol": "KQ.m@CZCE.CF", "name": "棉花主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.CY", "name": "棉纱主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.SR", "name": "白糖主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.OI", "name": "菜油主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.RM", "name": "菜粕主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.ZC", "name": "动力煤主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.FG", "name": "玻璃主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.SA", "name": "纯碱主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.MA", "name": "甲醇主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.TA", "name": "PTA主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.PF", "name": "短纤主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.SH", "name": "烧碱主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.PX", "name": "对二甲苯主力", "exchange": "CZCE"},
    {"symbol": "KQ.m@CZCE.PR", "name": "瓶片主力", "exchange": "CZCE"},
]


def resolve_with_tqsdk(cfg: dict, watchlist: list[dict[str, str]]) -> list[dict[str, str]]:
    from tqsdk import TqApi, TqAuth

    tq = cfg.get("tqsdk", {})
    username = (tq.get("username") or "").strip()
    password = (tq.get("password") or "").strip()
    api = TqApi(auth=TqAuth(username, password)) if username and password else TqApi()
    try:
        quotes = {item["symbol"]: api.get_quote(item["symbol"]) for item in watchlist}
        for _ in range(10):
            api.wait_update(deadline=5)

        resolved = []
        for item in watchlist:
            q = quotes[item["symbol"]]
            symbol = getattr(q, "underlying_symbol", "") or item["symbol"]
            name = getattr(q, "instrument_name", "") or item["name"]
            resolved.append({
                "symbol": symbol,
                "name": name,
                "exchange": item["exchange"],
            })
            print(f"  {item['symbol']:18} -> {symbol:18} {name}")
        return resolved
    finally:
        api.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="刷新夜盘主力合约清单")
    parser.add_argument(
        "--resolve",
        action="store_true",
        help="连接天勤并写入当前具体主力月份；默认写入 KQ.m@ 主力连续代码",
    )
    args = parser.parse_args()

    cfg_path = ROOT / "config.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    watchlist = [dict(item) for item in NIGHT_MAIN_PRODUCTS]
    if args.resolve:
        watchlist = resolve_with_tqsdk(cfg, watchlist)

    for item in watchlist:
        sym = item.get("symbol", "")
        item["sector"] = DEFAULT_PRODUCT_SECTOR.get(product_code(sym), "其他")

    cfg["watchlist"] = watchlist
    if "sector_pulse" not in cfg:
        cfg["sector_pulse"] = {
            "enabled": True,
            "timeframe": "1min",
            "window_minutes": 10,
            "check_interval_seconds": 600,
            "min_ratio": 0.4,
            "min_count": 3,
            "small_sector_require_all": True,
            "cooldown_seconds": 600,
        }
    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False, sort_keys=False)

    mode = "具体月份主力合约" if args.resolve else "KQ.m@主力连续代码"
    print(f"已写入 {cfg_path}，共 {len(watchlist)} 个夜盘主力品种，模式：{mode}。")


if __name__ == "__main__":
    main()
