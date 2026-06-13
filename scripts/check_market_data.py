#!/usr/bin/env python3
"""诊断天勤行情：对比 config 合约 vs 主力合约，检查涨跌幅口径."""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml
from tqsdk import TqApi, TqAuth

from src.market_quote import price_and_change_pct_from_quote

# 抽样对比：配置里的具体月份 vs 天勤主力连续
SAMPLES = [
    ("SHFE.rb2510", "KQ.m@SHFE.rb", "螺纹钢"),
    ("SHFE.cu2509", "KQ.m@SHFE.cu", "沪铜"),
    ("DCE.i2509", "KQ.m@DCE.i", "铁矿石"),
    ("CZCE.MA509", "KQ.m@CZCE.MA", "甲醇"),
    ("CFFEX.IF2606", "KQ.m@CFFEX.IF", "沪深300"),
]


def _fmt(v: float) -> str:
    if v != v or not math.isfinite(v):
        return "nan"
    return f"{v:.4g}"


def main() -> None:
    cfg_path = ROOT / "config.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    tq = cfg.get("tqsdk", {})
    api = TqApi(auth=TqAuth(tq["username"], tq["password"]))

    print("=" * 72)
    print("天勤行情诊断（config 合约 vs 主力连续）")
    print("=" * 72)

    try:
        deadline = api.wait_update(deadline=15)
    except Exception:
        pass

    for cfg_sym, main_sym, name in SAMPLES:
        print(f"\n--- {name} ---")
        for label, sym in [("配置合约", cfg_sym), ("主力连续", main_sym)]:
            try:
                q = api.get_quote(sym)
                for _ in range(3):
                    api.wait_update(deadline=3)
                last, pct_settle, _ = price_and_change_pct_from_quote(q, basis="pre_settlement")
                _, pct_close, _ = price_and_change_pct_from_quote(q, basis="pre_close")
                print(f"  [{label}] {sym}")
                print(f"    名称: {getattr(q, 'instrument_name', '')}  下市: {getattr(q, 'expired', '?')}")
                print(f"    最新: {_fmt(q.last_price)}  昨结算: {_fmt(q.pre_settlement)}  昨收: {_fmt(q.pre_close)}")
                print(f"    日涨跌(昨结算): {_fmt(pct_settle)}%  日涨跌(昨收): {_fmt(pct_close)}%")
                print(f"    行情时间: {getattr(q, 'datetime', '')}")
            except Exception as e:
                print(f"  [{label}] {sym} 错误: {e}")

    # 统计 watchlist 中下市/无成交合约数量
    watchlist = cfg.get("watchlist", [])
    expired_n = 0
    zero_pre = 0
    no_last = 0
    print("\n" + "=" * 72)
    print(f"扫描 watchlist 共 {len(watchlist)} 个合约...")
    quotes = {}
    for item in watchlist:
        sym = item["symbol"]
        try:
            quotes[sym] = api.get_quote(sym)
        except Exception:
            pass
    for _ in range(5):
        api.wait_update(deadline=5)

    rows = []
    for item in watchlist:
        sym = item["symbol"]
        q = quotes.get(sym)
        if q is None:
            continue
        expired = bool(getattr(q, "expired", False))
        pre = float(getattr(q, "pre_settlement", float("nan")))
        last = float(getattr(q, "last_price", float("nan")))
        _, pct, _ = price_and_change_pct_from_quote(q)
        if expired:
            expired_n += 1
        if pre != pre or pre == 0:
            zero_pre += 1
        if last != last or last == 0:
            no_last += 1
        rows.append((sym, item.get("name", ""), last, pct, expired, pre))

    print(f"  已下市(expired=True): {expired_n}")
    print(f"  昨结算无效: {zero_pre}")
    print(f"  无最新价: {no_last}")
    print("\n  涨跌幅绝对值>8% 的异常样本（多为非主力/已到期）:")
    for sym, name, last, pct, expired, pre in sorted(rows, key=lambda r: abs(r[3] or 0), reverse=True)[:8]:
        flag = "下市" if expired else "交易"
        print(f"    {sym:18} {name:12} 最新={_fmt(last)} 日涨跌={_fmt(pct)}% [{flag}]")

    api.close()
    print("\n诊断结束。")


if __name__ == "__main__":
    main()
