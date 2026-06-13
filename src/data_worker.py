#!/usr/bin/env python3
"""后台数据采集守护进程 (v2)。

- 保持 TqApi 长连接
- 启动时一次订阅所有品种
- 持续 pump wait_update()
- 每30秒写入 scan_cache.json
- 看板 (server.py) 只读缓存
"""

from __future__ import annotations

import importlib
import json
import os
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml
from tqsdk import TqApi, TqAuth

from src.market_quote import apply_quote_to_signal_dict
from src.sector_pulse import (
    compute_sector_pulse,
    ingest_triggers_from_signals,
    should_run_sector_pulse,
    trim_recent_alerts,
    trim_trigger_buffer,
)
from src.quant_strategies.bar_schedule import (
    bar_close_label,
    bar_cycle_token,
    pending_bar_scan_for_strategy,
    resolve_trading_sessions,
)
from src.db_retention import (
    purge_snapshots_db,
    should_run_scheduled_retention,
    write_last_retention_date,
)
from src.trading_calendar import TradingCalendar
from src.trigger_store import TriggerStore

CACHE_PATH = ROOT / "data" / "scan_cache.json"
PID_PATH = ROOT / "data" / "worker.pid"
RELOAD_FLAG = ROOT / "data" / ".reload_strategies"


def _merge_timeframes(strategy_list) -> dict[str, tuple[int, int]]:
    """从已启用策略汇总 K 线周期 → {label: (seconds, max_bars)}."""
    merged: dict[str, tuple[int, int]] = {}
    for strategy in strategy_list:
        for label, seconds, bars in strategy.required_timeframes:
            if label not in merged or bars > merged[label][1]:
                merged[label] = (seconds, bars)
    if not merged:
        merged = {"30min": (1800, 20), "15min": (900, 20)}
    return merged


def _kline_ready(serial) -> bool:
    try:
        return (
            serial is not None
            and len(serial) > 1
            and float(serial["close"].iloc[-1]) != 0
        )
    except Exception:
        return False


def _build_kline_results(subscriptions: dict, sym: str) -> dict | None:
    kline_data = {}
    for label, serials in subscriptions.items():
        serial = serials.get(sym)
        if not _kline_ready(serial):
            return None
        kline_data[label] = serial.copy() if hasattr(serial, "copy") else serial
    return kline_data


def _build_kline_results_partial(subscriptions: dict, sym: str) -> dict | None:
    """仅提取已有数据的周期（用于止损监控等按需周期策略）。"""
    kline_data = {}
    for label, serials in subscriptions.items():
        serial = serials.get(sym)
        if _kline_ready(serial):
            kline_data[label] = serial.copy() if hasattr(serial, "copy") else serial
    return kline_data or None


def _position_stop_pending_signal(
    slug: str,
    strategy_name: str,
    pos: dict,
    name_map: dict,
    *,
    reason: str,
) -> dict:
    sym = pos.get("symbol", "")
    direction = pos.get("direction", "long")
    dir_label = "做多" if direction == "long" else "做空"
    entry = pos.get("entry_price")
    return {
        "strategy_slug": slug,
        "strategy_name": strategy_name,
        "symbol": sym,
        "contract_name": pos.get("contract_name") or name_map.get(sym, sym),
        "triggered": False,
        "scan_time": datetime.now().strftime("%H:%M:%S"),
        "direction": dir_label,
        "summary": reason,
        "confidence": 0,
        "details": {
            "position_id": str(pos.get("id", "")),
            "entry_price": float(entry) if entry is not None else None,
            "direction_raw": direction,
            "alert_level": 0,
            "alert_label": "待扫描",
        },
        "price": None,
        "change_pct": None,
    }


def setup_worker():
    """Main worker: persist TqApi connection, keep data flowing."""

    PID_PATH.parent.mkdir(parents=True, exist_ok=True)
    PID_PATH.write_text(str(os.getpid()))

    # --- Load config ---
    config_path = ROOT / "config.yaml"
    if not config_path.exists():
        print("[worker] config.yaml 不存在")
        return
    with open(config_path) as f:
        cfg = yaml.safe_load(f)

    tq = cfg.get("tqsdk", {})
    username = (tq.get("username") or "").strip()
    password = (tq.get("password") or "").strip()
    watchlist = cfg.get("watchlist", [])
    scan_interval = cfg.get("scan_interval", 30)

    if not watchlist:
        print("[worker] 品种列表为空")
        return

    try:
        from src.quant_strategies.registry import list_strategies, get_enabled_strategies
        strategy_list = get_enabled_strategies(cfg)
        strategy_meta = list_strategies()
    except Exception as e:
        print(f"[worker] 加载策略失败: {e}")
        strategy_list = []
        strategy_meta = {}

    tf_map = _merge_timeframes(strategy_list)
    timeframes = [(label, secs, bars) for label, (secs, bars) in tf_map.items()]
    subscriptions: dict[str, dict] = {label: {} for label in tf_map}

    print(f"[worker] 连接天勤...")
    api = TqApi(auth=TqAuth(username, password)) if username and password else TqApi()
    print(f"[worker] 已连接，订阅 {len(watchlist)} 个品种 K线 ({', '.join(tf_map)})...")

    for label, seconds, bars in timeframes:
        for item in watchlist:
            sym = item["symbol"]
            try:
                serial = api.get_kline_serial(sym, duration_seconds=seconds, data_length=bars)
                subscriptions[label][sym] = serial
            except Exception as e:
                print(f"  [worker] ✗ {sym} {label}: {e}")

    print(f"[worker] 已订阅 {len(watchlist)} 个品种 × {len(tf_map)} 周期")

    quote_subs: dict[str, object] = {}
    for item in watchlist:
        sym = item["symbol"]
        try:
            quote_subs[sym] = api.get_quote(sym)
        except Exception as e:
            print(f"  [worker] ✗ {sym} quote: {e}")
    print(f"[worker] 已订阅 {len(quote_subs)} 个品种 实时行情")

    change_pct_basis = (
        cfg.get("market", {}).get("change_pct_basis", "pre_settlement")
    )

    # --- Wait for initial data ---
    deadline = time.time() + 20.0
    ready_counts: dict[str, int] = {}
    while time.time() < deadline:
        try:
            api.wait_update(deadline=deadline)
        except Exception:
            pass
        ready_counts = {
            label: sum(1 for s in serials.values() if _kline_ready(s))
            for label, serials in subscriptions.items()
        }
        if all(
            ready_counts.get(label, 0) >= len(serials) * 0.8
            for label, serials in subscriptions.items()
            if serials
        ):
            break

    ready_msg = ", ".join(
        f"{label}={ready_counts.get(label, 0)}/{len(serials)}"
        for label, serials in subscriptions.items()
    )
    print(f"[worker] 初始数据: {ready_msg}")

    # --- Write PID ---
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PID_PATH.write_text(str(os.getpid()))

    name_map = {item["symbol"]: item.get("name", item["symbol"]) for item in watchlist}

    trigger_cfg = cfg.get("trigger_tracking", {}) or {}
    trigger_enabled = bool(trigger_cfg.get("enabled", False))
    snap_cfg = cfg.get("snapshots", {}) or {}
    trigger_db = ROOT / trigger_cfg.get("db_path", snap_cfg.get("db_path", "data/snapshots.db"))
    trigger_store = TriggerStore(trigger_db, trigger_cfg) if trigger_enabled else None
    prev_trigger_states: dict[tuple[str, str], bool] = {}
    last_validation_run = 0.0

    if trigger_enabled:
        print(f"[worker] 触发事件追踪已开启 → {trigger_db}")
        ms_mode = (trigger_cfg.get("market_snapshots") or {}).get("mode", "validation_only")
        if ms_mode == "validation_only":
            print("[worker] 行情快照: 仅验证窗口内按需写入（非每次扫描全量）")
        elif ms_mode == "always":
            print("[worker] 行情快照: 全量写入（每次扫描间隔落库）")
        else:
            print(f"[worker] 行情快照: 已关闭 (mode={ms_mode})")

    retention_cfg = cfg.get("db_retention") or {}

    def _maybe_run_db_retention(now_dt: datetime) -> None:
        if not retention_cfg.get("enabled", True):
            return
        if not should_run_scheduled_retention(cfg, root=ROOT, now=now_dt):
            return
        retain_days = int(retention_cfg.get("retain_calendar_days", 2))
        try:
            stats = purge_snapshots_db(
                trigger_db,
                retain_calendar_days=retain_days,
                vacuum=True,
                now=now_dt,
            )
            write_last_retention_date(ROOT, now_dt.strftime("%Y-%m-%d"))
            deleted_total = sum(stats.deleted.values())
            before_mb = (stats.db_size_before or 0) / 1024 / 1024
            after_mb = (stats.db_size_after or 0) / 1024 / 1024
            print(
                f"[worker] 🧹 数据库清理完成: 删除 {deleted_total} 行 "
                f"(保留最近{retain_days}天, 截止≥{stats.cutoff_ts}) "
                f"体积 {before_mb:.1f}MB→{after_mb:.1f}MB"
                f"{'' if stats.vacuum_ok else ' (VACUUM未执行)'}"
            )
        except Exception as e:
            print(f"[worker] 数据库清理失败: {e}")

    _maybe_run_db_retention(datetime.now())

    trading_sessions = resolve_trading_sessions(cfg)
    trading_cal = TradingCalendar.from_config(cfg)
    try:
        trading_cal.refresh_from_tqsdk(api)
    except Exception as e:
        print(f"[worker] 交易日历初始化: {e}（将使用周末判断 + config 节假日）")
    if trading_sessions:
        labels = "、".join(
            f"{s.get('label', s.get('id', ''))} {s.get('start')}-{s.get('end')}"
            for s in trading_sessions
        )
        print(f"[worker] 策略扫描仅在交易日+交易时段运行: {labels}")
        has_bar = any(getattr(s, "bar_aligned_scan", False) for s in strategy_list)
        if has_bar:
            print(
                "[worker] K 线对齐扫描已启用："
                "锚点=各时段开盘(09:00/10:30/13:30/21:00)，"
                "每 pump 检测收盘时刻（不受 scan_interval 限制）"
            )

    # --- Main loop: pump + periodic scan ---
    last_data_scan = 0  # 全局数据采集间隔
    strategy_last_scan: dict[str, float] = {}  # 各策略独立扫描间隔
    strategy_last_bar_key: dict[str, str] = {}  # K 线收盘对齐策略：已扫描的 bar 键
    strategy_bar_retry_at: dict[str, float] = {}  # 未扫成功的 bar 最早重试时刻
    pump_count = 0
    last_signals_cache: dict[str, list[dict]] = {}  # 缓存的旧信号
    sector_cooldown_state: dict[str, float] = {}
    sector_fired_keys: set[str] = set()
    sector_alerts_recent: list[dict] = []
    sector_trigger_buffer: list[dict] = []
    sector_last_pulse_check: float = 0.0
    last_idle_log = 0.0
    last_calendar_refresh = time.time()
    last_retention_check = 0.0
    last_market_snapshot_run = 0.0

    while True:
        now = time.time()
        now_dt = datetime.now()

        # Pump data (with deadline to avoid blocking after hours)
        try:
            api.wait_update(deadline=time.time() + 1.0)
            pump_count += 1
        except Exception:
            time.sleep(0.1)
            continue

        if now - last_calendar_refresh >= 86400:
            try:
                trading_cal.refresh_from_tqsdk(api)
            except Exception as e:
                print(f"[worker] 交易日历日更失败: {e}")
            last_calendar_refresh = now

        if now - last_retention_check >= 3600:
            last_retention_check = now
            _maybe_run_db_retention(now_dt)

        market = trading_cal.evaluate(now_dt, trading_sessions)
        if not market.market_active:
            if now - last_idle_log >= 300:
                print(f"[worker] {market.reason}，跳过策略扫描（连接保持）")
                last_idle_log = now
            continue

        bar_due_map: dict[str, str] = {}
        for strategy in strategy_list:
            pending = pending_bar_scan_for_strategy(
                strategy, now_dt, trading_sessions, strategy_last_bar_key
            )
            if pending:
                bar_due_map[strategy.slug] = pending

        periodic_due = now - last_data_scan >= scan_interval
        if not bar_due_map and not periodic_due:
            continue

        scan_start = now
        last_data_scan = now
        if bar_due_map:
            due_names = "、".join(
                strategy_meta.get(slug, {}).get("name", slug)
                for slug in bar_due_map
            )
            print(
                f"\n[worker] ⏱ pump#{pump_count} — K线收盘对齐扫描 ({due_names}) @ "
                f"{now_dt.strftime('%H:%M:%S')}"
            )
        else:
            print(f"\n[worker] ⏱ pump#{pump_count} — 刷新 {len(watchlist)} 个品种数据...")

        all_symbols: set[str] = set()
        for serials in subscriptions.values():
            all_symbols.update(serials.keys())
        results = {}
        for sym in all_symbols:
            kline_data = _build_kline_results(subscriptions, sym)
            if kline_data:
                results[sym] = kline_data

        # Run strategies — K 线收盘对齐策略仅在对应时刻计算；其余按 scan_interval
        signals = {}
        if strategy_list and results:
            for strategy in strategy_list:
                slug = strategy.slug
                bar_aligned = getattr(strategy, "bar_aligned_scan", False)
                run_scan = False

                get_positions_fn = getattr(strategy, "get_monitor_positions", None)
                monitored_positions = (
                    get_positions_fn() if callable(get_positions_fn) else []
                )
                has_monitored_positions = bool(monitored_positions)

                if bar_aligned:
                    pending_key = bar_due_map.get(slug)
                    cached = last_signals_cache.get(slug)
                    if pending_key:
                        bar_sec_wait = int(getattr(strategy, "bar_period_seconds", 0) or 0)
                        min_wait = 3 if bar_sec_wait >= 300 else 2
                        if now_dt.second < min_wait:
                            signals[slug] = cached or []
                            continue
                        retry_at = strategy_bar_retry_at.get(slug, 0.0)
                        if now < retry_at:
                            signals[slug] = cached or []
                            continue
                        strategy_bar_retry_at[slug] = now + 5.0
                        run_scan = True
                        strategy_last_bar_key[slug] = pending_key
                    elif periodic_due and has_monitored_positions:
                        # 仅持仓止损随全局刷新；5m/30m 放量等只在 K 线收盘窗口扫描
                        run_scan = True
                    else:
                        signals[slug] = cached or []
                        continue
                else:
                    if not periodic_due:
                        signals[slug] = last_signals_cache.get(slug, [])
                        continue
                    strategy_interval = getattr(strategy, "scan_interval", 30)
                    if slug in strategy_last_scan and (
                        now - strategy_last_scan[slug] < strategy_interval
                    ):
                        signals[slug] = last_signals_cache.get(slug, [])
                        continue
                    run_scan = True
                    strategy_last_scan[slug] = now

                if bar_aligned:
                    bar_sec = int(getattr(strategy, "bar_period_seconds", 0) or 0)
                    is_open = strategy_last_bar_key.get(slug, "").endswith(
                        ":session_open"
                    )
                    if bar_due_map.get(slug):
                        tag = (
                            f"开盘快照 @ {now_dt.strftime('%H:%M')}"
                            if is_open
                            else f"{bar_close_label(bar_sec)}K线收盘 @ {now_dt.strftime('%H:%M')}"
                        )
                    else:
                        tag = f"持仓刷新 @ {now_dt.strftime('%H:%M:%S')}"
                    print(f"  📐 {strategy.name} 计算中... ({tag})")
                else:
                    strategy_interval = getattr(strategy, "scan_interval", 30)
                    next_min = int(strategy_interval / 60)
                    print(
                        f"  📐 {strategy.name} 计算中..."
                        f" (每{next_min}分钟扫描)" if next_min >= 1
                        else f"  📐 {strategy.name} 计算中..."
                    )
                signals[slug] = []
                sym_items = list(results.items())
                get_positions = getattr(strategy, "get_monitor_positions", None)
                position_rows: list[tuple[str, dict, dict]] = []
                if callable(get_positions):
                    for pos in get_positions():
                        sym = pos.get("symbol")
                        if not sym:
                            continue
                        kline_data = results.get(sym) or _build_kline_results_partial(
                            subscriptions, sym
                        )
                        if kline_data:
                            position_rows.append((sym, pos, kline_data))
                    if not position_rows:
                        positions = get_positions()
                        if positions:
                            for pos in positions:
                                sym = pos.get("symbol", "")
                                reason = (
                                    "等待K线数据…"
                                    if sym and sym not in results
                                    else "5m数据加载中…"
                                )
                                signals[slug].append(
                                    _position_stop_pending_signal(
                                        slug,
                                        strategy.name,
                                        pos,
                                        name_map,
                                        reason=reason,
                                    )
                                )
                            last_signals_cache[slug] = signals[slug]
                            continue
                        last_signals_cache[slug] = []
                        continue
                else:
                    get_monitor = getattr(strategy, "get_monitor_symbols", None)
                    if callable(get_monitor):
                        allowed = get_monitor()
                        if not allowed:
                            last_signals_cache[slug] = []
                            continue
                        sym_items = [(s, k) for s, k in sym_items if s in allowed]

                iter_items = (
                    position_rows
                    if position_rows
                    else [(sym, {}, k) for sym, k in sym_items]
                )

                for sym, pos_ctx, kline_data in iter_items:
                    contract_name = name_map.get(sym, sym)
                    if pos_ctx.get("contract_name"):
                        contract_name = pos_ctx["contract_name"]
                    try:
                        if pos_ctx:
                            strategy._active_position = pos_ctx
                        signal = strategy.compute(sym, contract_name, kline_data)
                        if pos_ctx:
                            strategy._active_position = None
                        signal.scan_time = datetime.now().strftime("%H:%M:%S")
                        # Convert to dict
                        d = {
                            "strategy_slug": signal.strategy_slug,
                            "strategy_name": signal.strategy_name,
                            "symbol": signal.symbol,
                            "contract_name": signal.contract_name,
                            "triggered": signal.triggered,
                            "scan_time": signal.scan_time,
                            "direction": signal.direction,
                            "summary": signal.summary,
                            "confidence": signal.confidence,
                            "details": {},
                            "price": float(signal.price) if signal.price is not None else None,
                            "change_pct": float(signal.change_pct) if signal.change_pct is not None else None,
                        }
                        for k, v in (signal.details or {}).items():
                            try:
                                d["details"][k] = float(v) if isinstance(v, (int, float)) else str(v)
                            except Exception:
                                d["details"][k] = str(v)
                        if bar_aligned:
                            d["details"]["scan_mode"] = (
                                "session_open" if is_open else "bar_close"
                            )
                            pending_key = bar_due_map.get(slug)
                            if pending_key:
                                d["details"]["bar_cycle_key"] = pending_key
                            bar_sec = int(getattr(strategy, "bar_period_seconds", 0) or 0)
                            if bar_sec:
                                token = bar_cycle_token(now_dt, bar_sec, trading_sessions)
                                if token:
                                    d["details"]["bar_cycle_token"] = token
                        signals[slug].append(d)
                    except Exception as e:
                        if pos_ctx:
                            strategy._active_position = None
                        signals[slug].append({
                            "strategy_slug": slug,
                            "strategy_name": strategy.name,
                            "symbol": sym,
                            "contract_name": contract_name,
                            "triggered": False,
                            "scan_time": datetime.now().strftime("%H:%M:%S"),
                            "direction": "观望",
                            "summary": f"计算错误: {e}",
                            "confidence": 0,
                            "details": {},
                            "price": None,
                            "change_pct": None,
                        })
            # 缓存本次结果，供下次间隔未到时复用
            for slug, sigs in signals.items():
                last_signals_cache[slug] = sigs
        else:
            signals = {}

        # 用实时 Quote 统一覆盖现价、日涨跌幅（与行情软件口径一致）
        for sigs in signals.values():
            for d in sigs:
                sym = d.get("symbol")
                q = quote_subs.get(sym)
                apply_quote_to_signal_dict(d, q, basis=change_pct_basis)
                if q is not None and bool(getattr(q, "expired", False)):
                    d["quote_expired"] = True
                    stale = "⚠合约已下市，行情非实盘"
                    if stale not in (d.get("summary") or ""):
                        d["summary"] = f"{d.get('summary') or '—'} {stale}".strip()

        # Calculate triggered count
        trig_count = sum(1 for sigs in signals.values() for s in sigs if s.get("triggered"))

        scan_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pulse_cfg = cfg.get("sector_pulse") or {}
        window_minutes = int(pulse_cfg.get("window_minutes", 10))
        check_interval = int(pulse_cfg.get("check_interval_seconds", 600))
        window_seconds = window_minutes * 60

        ingest_triggers_from_signals(
            signals,
            watchlist,
            sector_trigger_buffer,
            scan_time=scan_ts,
        )
        sector_trigger_buffer[:] = trim_trigger_buffer(
            sector_trigger_buffer,
            window_seconds=window_seconds,
        )

        now_ts = time.time()
        sector_new: list[dict] = []
        if should_run_sector_pulse(
            now_ts,
            sector_last_pulse_check,
            check_interval_seconds=check_interval,
        ):
            sector_new, sector_alerts_recent, sector_cooldown_state, sector_fired_keys = (
                compute_sector_pulse(
                    sector_trigger_buffer,
                    watchlist,
                    cfg,
                    scan_time=scan_ts,
                    cooldown_state=sector_cooldown_state,
                    fired_keys=sector_fired_keys,
                    recent_alerts=sector_alerts_recent,
                )
            )
            sector_last_pulse_check = now_ts
        else:
            sector_alerts_recent = trim_recent_alerts(list(sector_alerts_recent))

        # Write cache
        cache = {
            "ok": True,
            "scan_time": scan_ts,
            "watchlist_count": len(watchlist),
            "triggered_count": trig_count,
            "contracts_with_data": len(results),
            "subscribed": len(subscriptions),
            "elapsed": round(time.time() - scan_start, 1),
            "results": signals,
            "sector_alerts": sector_new,
            "sector_alerts_recent": sector_alerts_recent,
        }

        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CACHE_PATH, "w") as f:
            json.dump(cache, f, ensure_ascii=False, default=str)

        sector_msg = ""
        if sector_new:
            sector_msg = " · 板块异动 " + "、".join(
                f"{a['sector']}{a['label']}({a['triggered_count']}/{a['total_count']})"
                for a in sector_new
            )
        print(
            f"[worker] ✅ 扫描完成: {len(results)}/{len(subscriptions)} 有数据, "
            f"{trig_count} 信号, 耗时{cache['elapsed']}s{sector_msg}"
        )

        if trigger_store is not None:
            snap_ts = cache["scan_time"]
            snap_mode = trigger_store.market_snapshot_mode
            snap_iv = trigger_store.market_snapshot_interval
            if snap_mode == "always" and now - last_market_snapshot_run >= snap_iv:
                snap_n = trigger_store.record_market_snapshots(
                    quote_subs, name_map, ts=snap_ts,
                )
                if snap_n:
                    last_market_snapshot_run = now
                    if pump_count % 10 == 1:
                        print(f"[worker] 行情快照(全量): {snap_n} 个品种 @ {snap_ts}")
            elif snap_mode == "validation_only" and now - last_market_snapshot_run >= snap_iv:
                snap_n = trigger_store.record_validation_snapshots(
                    quote_subs, name_map, ts=snap_ts,
                )
                if snap_n:
                    last_market_snapshot_run = now
                    if pump_count % 10 == 1:
                        print(
                            f"[worker] 行情快照(验证): {snap_n} 个品种 @ {snap_ts}"
                        )

            created = trigger_store.process_scan(signals, prev_trigger_states, ts=snap_ts)
            if created:
                print(f"[worker] 触发事件落库: {len(created)} 条")

        if trigger_store is not None and now - last_validation_run >= 30:
            last_validation_run = now
            validated = trigger_store.run_due_validations(quote_subs)
            if validated:
                print(f"[worker] 事后验证完成: {validated} 条")

        # ── 热重载检测：检查 .reload_strategies 标志文件 ──
        if RELOAD_FLAG.exists():
            try:
                print(f"[worker] 🔄 检测到策略重载信号，正在重载...")
                flag_content = RELOAD_FLAG.read_text().strip()
                RELOAD_FLAG.unlink(missing_ok=True)

                # 清空并重新发现策略模块
                import importlib
                from src.quant_strategies import base as quant_base
                from src.quant_strategies import registry
                importlib.reload(quant_base)
                # 也 reload registry，使其 from .base import BaseQuantStrategy 指向新对象
                importlib.reload(registry)
                # 清除所有策略模块（含 _ 前缀基类），强制重新导入以继承新 BaseQuantStrategy
                strategies_dir = ROOT / "src" / "quant_strategies" / "strategies"
                for path in strategies_dir.glob("*.py"):
                    if path.stem == "__init__":
                        continue
                    full = f"src.quant_strategies.strategies.{path.stem}"
                    sys.modules.pop(full, None)

                # 重建 registry 缓存
                registry._REGISTRY.clear()
                registry.discover_strategies()

                # 刷新策略列表
                strategy_list = get_enabled_strategies(cfg)
                strategy_meta = list_strategies()
                new_tf = _merge_timeframes(strategy_list)
                if new_tf != tf_map:
                    print(f"[worker] ⚠ 策略周期变更 {tf_map} → {new_tf}，需重启 worker 以重新订阅 K 线")
                print(f"[worker] ✅ 策略重载完成，当前策略: {', '.join(strategy_meta.keys())} (flag: {flag_content})")
                last_signals_cache.pop("position_stop_loss", None)
                strategy_last_bar_key.pop("position_stop_loss", None)
            except Exception as e:
                print(f"[worker] ❌ 策略重载失败: {e}")


if __name__ == "__main__":
    setup_worker()
