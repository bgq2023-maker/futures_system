#!/usr/bin/env python3
"""期货量化策略监控 Dashboard — HTTP 服务端.

读取后台数据采集器(data_worker.py)写入的缓存文件，无需直接连接天勤。
访问 http://localhost:8766/ 查看监控面板
"""

from __future__ import annotations

import importlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import argparse
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.quant_strategies.registry import discover_strategies, list_strategies
from src.data_provider import load_config
from src.position_store import (
    add_position,
    load_positions,
    remove_position,
    remove_position_by_symbol,
)
from src.trading_calendar import evaluate_market
from src.trigger_store import TriggerStore

CONFIG_PATH = ROOT / "config.yaml"
SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8766
STATIC_ROOT = ROOT / "dashboard" / "static"
SERVER_STAMP_PATH = ROOT / "data" / ".server_started_at"
CACHE_PATH = ROOT / "data" / "scan_cache.json"
PID_PATH = ROOT / "data" / "worker.pid"
RELOAD_FLAG = ROOT / "data" / ".reload_strategies"  # 热重载标志文件
WORKER_LOG_PATH = ROOT / "data" / "worker.log"
# Worker 看门狗：仅检测进程是否存活，死了才拉起；不触碰天勤连接与 scan_cache
WORKER_WATCHDOG_INTERVAL_SEC = 900  # 15 分钟

# 策略文件目录
STRATEGY_DIR = ROOT / "src" / "quant_strategies" / "strategies"

# ---- Global state ----
_config: dict | None = None
_worker_proc: subprocess.Popen | None = None


def _slug_to_class_name(slug: str) -> str:
    return "".join(part.capitalize() for part in slug.split("_")) + "Strategy"


def _validate_slug(slug: str) -> str | None:
    slug = (slug or "").strip().lower()
    if not SLUG_RE.match(slug):
        return "标识须为小写字母开头，仅含小写字母、数字和下划线"
    if slug in {"base", "registry", "scanner", "__init__"}:
        return "该标识为保留名称"
    return None


def _strategy_template(slug: str, name: str, description: str) -> str:
    class_name = _slug_to_class_name(slug)
    desc = description or f"{name} — 自定义策略"
    return f'''"""{desc}"""

from __future__ import annotations

from typing import Any

from ..base import BaseQuantStrategy, StrategySignal


class {class_name}(BaseQuantStrategy):
    """{name}"""

    @property
    def slug(self) -> str:
        return "{slug}"

    @property
    def name(self) -> str:
        return "{name}"

    @property
    def description(self) -> str:
        return "{desc}"

    @property
    def required_timeframes(self) -> list[tuple[str, int, int]]:
        return [
            ("30min", 1800, 20),
            ("15min", 900, 20),
        ]

    def compute(
        self,
        symbol: str,
        contract_name: str,
        kline_data: dict[str, Any],
    ) -> StrategySignal:
        signal = StrategySignal(
            strategy_slug=self.slug,
            strategy_name=self.name,
            symbol=symbol,
            contract_name=contract_name,
            triggered=False,
            scan_time="",
            direction="观望",
            summary="未触发",
            confidence=0,
            details={{}},
        )

        k30 = kline_data.get("30min")
        k15 = kline_data.get("15min")
        if k30 is None or k15 is None:
            signal.summary = "缺少K线数据"
            return signal

        if len(k30) < 5 or len(k15) < 5:
            signal.summary = f"数据不足(30min={{len(k30)}},15min={{len(k15)}})"
            return signal

        try:
            close = float(k30["close"].iloc[-1])
            signal.price = close
            if len(k30) >= 2:
                prev = float(k30["close"].iloc[-2])
                if prev:
                    signal.change_pct = (close - prev) / prev * 100
        except Exception:
            pass

        # 从 config.yaml 读取参数，例如:
        # fast_ma = int(self.params.get("fast_ma", 5))
        _ = self.params

        # TODO: 在此编写策略逻辑
        signal.summary = "模板策略：请编辑 compute() 实现信号逻辑"
        return signal
'''


def _load_config_raw() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False, sort_keys=False)


def _parse_strategy_params(payload: dict) -> dict:
    """Parse params from JSON body: params dict and/or params_yaml string."""
    merged: dict = {}
    raw = payload.get("params")
    if isinstance(raw, dict):
        merged.update(raw)
    yaml_text = (payload.get("params_yaml") or "").strip()
    if yaml_text:
        parsed = yaml.safe_load(yaml_text)
        if parsed is None:
            pass
        elif not isinstance(parsed, dict):
            raise ValueError("参数须为 YAML 键值对，例如 fast_ma: 5")
        else:
            merged.update(parsed)
    return {k: v for k, v in merged.items() if k != "enabled"}


def _get_strategy_params(slug: str) -> dict:
    block = _load_config_raw().get("strategies", {}).get(slug, {}) or {}
    return {k: v for k, v in block.items() if k != "enabled"}


def _set_strategy_params(slug: str, params: dict) -> None:
    global _config
    cfg = _load_config_raw()
    strategies = cfg.setdefault("strategies", {})
    enabled = True
    if slug in strategies:
        enabled = strategies[slug].get("enabled", True)
    strategies[slug] = {"enabled": enabled, **params}
    _save_config(cfg)
    if CONFIG_PATH.exists():
        _config = load_config(str(CONFIG_PATH))


def _update_config_strategy(slug: str, *, add: bool, params: dict | None = None) -> None:
    global _config
    cfg = _load_config_raw()
    strategies = cfg.setdefault("strategies", {})
    if add:
        entry = strategies.setdefault(slug, {"enabled": True})
        if params:
            entry.update(params)
    elif slug in strategies:
        del strategies[slug]
    _save_config(cfg)
    if CONFIG_PATH.exists():
        _config = load_config(str(CONFIG_PATH))


def _reload_registry() -> dict:
    from src.quant_strategies import registry

    for path in STRATEGY_DIR.glob("*.py"):
        if path.stem == "__init__" or path.stem.startswith("_"):
            continue
        full = f"src.quant_strategies.strategies.{path.stem}"
        sys.modules.pop(full, None)
    registry._REGISTRY.clear()
    discover_strategies()
    return list_strategies()


def _signal_worker_reload() -> None:
    RELOAD_FLAG.parent.mkdir(parents=True, exist_ok=True)
    RELOAD_FLAG.write_text(datetime.now().isoformat())


_WORKER_SCRIPT = "src/data_worker.py"


def _worker_pid_from_file() -> int | None:
    if not PID_PATH.exists():
        return None
    try:
        pid = int(PID_PATH.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        try:
            PID_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def _discover_worker_pid() -> int | None:
    """PID 文件可能过期（进程已退出但文件未删）；回退 pgrep 并回写。"""
    pid = _worker_pid_from_file()
    if pid is not None:
        return pid
    try:
        out = subprocess.run(
            ["pgrep", "-f", _WORKER_SCRIPT],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        for line in out.stdout.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                candidate = int(line)
                os.kill(candidate, 0)
                try:
                    PID_PATH.parent.mkdir(parents=True, exist_ok=True)
                    PID_PATH.write_text(str(candidate))
                except OSError:
                    pass
                return candidate
            except (OSError, ValueError):
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _cache_age_sec() -> float | None:
    if not CACHE_PATH.exists():
        return None
    try:
        return time.time() - CACHE_PATH.stat().st_mtime
    except OSError:
        return None


def _cache_is_fresh(max_age: float = 120.0) -> bool:
    age = _cache_age_sec()
    return age is not None and age <= max_age


def _static_asset_version() -> str:
    """静态资源版本号（文件 mtime），用于浏览器缓存失效。"""
    files = [STATIC_ROOT / "app.js", STATIC_ROOT / "styles.css", STATIC_ROOT / "index.html"]
    mtimes = [f.stat().st_mtime for f in files if f.exists()]
    return str(int(max(mtimes))) if mtimes else str(int(time.time()))


def _is_worker_alive() -> bool:
    """Worker 可能由本 server 拉起，也可能由 launch 脚本/Hermes 单独启动。"""
    global _worker_proc
    if _worker_proc is not None and _worker_proc.poll() is None:
        return True
    return _discover_worker_pid() is not None


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_ROOT), **kwargs)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            worker_alive = _is_worker_alive()
            if not worker_alive:
                _start_worker(reason="health")
            worker_pid = _discover_worker_pid()
            worker_alive = _is_worker_alive()
            cache_exists = CACHE_PATH.exists()
            cache_age_sec = _cache_age_sec()
            cache_fresh = _cache_is_fresh()
            cfg = _get_safe_config()
            market = evaluate_market(cfg).to_dict()
            self._send_json({
                "ok": True,
                "api_version": 2,
                "static_version": _static_asset_version(),
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "worker_alive": worker_alive,
                "worker_pid": worker_pid,
                "cache_exists": cache_exists,
                "cache_age_sec": round(cache_age_sec, 1) if cache_age_sec is not None else None,
                "cache_fresh": cache_fresh,
                "features": [
                    "create_strategy",
                    "delete_strategy",
                    "strategy_config",
                    "trigger_timeline",
                    "position_stops",
                ],
                **market,
            })
            return

        if path == "/api/trigger-timeline":
            qs = parse_qs(parsed.query)
            date_str = (qs.get("date") or [None])[0]
            store = _get_trigger_store()
            if store is None:
                self._send_json({
                    "ok": True,
                    "enabled": False,
                    "date": date_str or datetime.now().strftime("%Y-%m-%d"),
                    "sessions": [],
                    "events": [],
                    "now_marker": None,
                    "horizons": [],
                })
                return
            try:
                payload = store.build_timeline_payload(date_str)
                payload["ok"] = True
                payload["enabled"] = True
                self._send_json(payload)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            finally:
                store.close()
            return

        if path.startswith("/api/trigger-events/"):
            parts = path.split("/")
            if len(parts) >= 4 and parts[3].isdigit():
                event_id = int(parts[3])
                store = _get_trigger_store()
                if store is None:
                    self._send_json({"ok": False, "error": "触发追踪未启用"}, status=404)
                    return
                try:
                    ev = store.get_event(event_id)
                    if not ev:
                        self._send_json({"ok": False, "error": "事件不存在"}, status=404)
                        return
                    self._send_json({"ok": True, "event": ev})
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=500)
                finally:
                    store.close()
                return

        if path == "/api/strategies":
            self._send_json({
                "ok": True,
                "strategies": list_strategies(),
            })
            return

        if path == "/api/config":
            cfg = _get_safe_config()
            self._send_json({"ok": True, "config": cfg})
            return

        if path == "/api/position-stops":
            self._send_json({"ok": True, "positions": load_positions()})
            return

        if path == "/api/scan":
            """Read from cache file."""
            cache = _read_cache()
            if cache is None:
                self._send_json({
                    "ok": False,
                    "error": "数据采集器尚未完成首次扫描，请等待30秒后重试",
                    "hint": "后台数据采集器(data_worker.py)正在运行，首次扫描需要时间",
                })
                return

            self._send_json({
                "ok": True,
                "scan_time": cache.get("scan_time", ""),
                "watchlist_count": cache.get("watchlist_count", 0),
                "triggered_count": cache.get("triggered_count", 0),
                "contracts_with_data": cache.get("contracts_with_data", 0),
                "elapsed": cache.get("elapsed", 0),
                "results": cache.get("results", {}),
            })
            return

        # API: 获取策略源码
        if path.startswith("/api/strategy/") and path.endswith("/source"):
            slug = path.split("/")[3]
            self._handle_get_strategy_source(slug)
            return

        if path.startswith("/api/strategy/") and path.endswith("/config"):
            slug = path.split("/")[3]
            if slug:
                self._handle_get_strategy_config(slug)
                return

        if path in ("/", "/index.html"):
            self._serve_index()
            return

        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/api/strategies", "/api/strategy/create"):
            self._handle_create_strategy()
            return

        # API: 删除策略（POST，兼容不支持 DELETE 的旧进程/代理）
        if path.startswith("/api/strategy/") and path.endswith("/delete"):
            slug = path.split("/")[3]
            if slug:
                self._handle_delete_strategy(slug)
                return

        # API: 保存策略源码
        if path.startswith("/api/strategy/") and path.endswith("/source"):
            slug = path.split("/")[3]
            self._handle_save_strategy_source(slug)
            return

        if path.startswith("/api/strategy/") and path.endswith("/config"):
            slug = path.split("/")[3]
            if slug:
                self._handle_save_strategy_config(slug)
                return

        # API: 通知 worker 热重载
        if path == "/api/worker/reload":
            self._handle_reload_worker()
            return

        if path == "/api/position-stops":
            payload = self._read_json_body()
            if payload is None:
                return
            if payload.get("action") == "remove":
                self._handle_remove_position_stop(payload)
                return
            self._handle_add_position_stop(payload)
            return

        self.send_error(404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/strategy/") and path.count("/") == 3:
            slug = path.split("/")[3]
            if slug:
                self._handle_delete_strategy(slug)
                return

        if path == "/api/position-stops":
            qs = parse_qs(parsed.query)
            self._handle_remove_position_stop({
                "id": (qs.get("id") or [""])[0].strip(),
                "symbol": (qs.get("symbol") or [""])[0].strip(),
                "direction": (qs.get("direction") or [""])[0].strip(),
            })
            return

        self.send_error(404)

    # ── 持仓止损 ─────────────────────────────────

    def _handle_remove_position_stop(self, payload: dict) -> None:
        pos_id = (payload.get("id") or "").strip()
        symbol = (payload.get("symbol") or "").strip()
        direction = (payload.get("direction") or "").strip().lower() or None

        removed = False
        if pos_id:
            removed = remove_position(pos_id)
        if not removed and symbol:
            removed = remove_position_by_symbol(symbol, direction or None)

        if not removed:
            # 已不在清单中视为成功，避免缓存 id 过期时反复报错
            if pos_id or symbol:
                _signal_worker_reload()
                self._send_json({"ok": True, "already_removed": True})
                return
            self._send_json({"ok": False, "error": "缺少 id 或 symbol 参数"}, status=400)
            return

        _signal_worker_reload()
        self._send_json({"ok": True, "id": pos_id or None, "symbol": symbol or None})

    def _handle_add_position_stop(self, payload: dict):
        symbol = (payload.get("symbol") or "").strip()
        contract_name = (payload.get("contract_name") or symbol).strip()
        direction = (payload.get("direction") or "").strip().lower()
        if not symbol:
            self._send_json({"ok": False, "error": "缺少 symbol"}, status=400)
            return
        if direction not in ("long", "short"):
            self._send_json({"ok": False, "error": "direction 须为 long 或 short"}, status=400)
            return
        try:
            entry_price = float(payload.get("entry_price"))
            if entry_price <= 0:
                raise ValueError("entry_price 须大于 0")
        except (TypeError, ValueError):
            self._send_json({"ok": False, "error": "入场价无效"}, status=400)
            return
        atr_mult = float(payload.get("atr_mult", 1.5))
        stop_raw = payload.get("stop_price")
        stop_price = None
        if stop_raw is not None and str(stop_raw).strip() != "":
            try:
                stop_price = float(stop_raw)
            except (TypeError, ValueError):
                self._send_json({"ok": False, "error": "止损价无效"}, status=400)
                return
        try:
            pos = add_position(
                symbol=symbol,
                contract_name=contract_name,
                direction=direction,
                entry_price=entry_price,
                atr_mult=atr_mult,
                stop_price=stop_price,
            )
            _signal_worker_reload()
            self._send_json({"ok": True, "position": pos})
        except ValueError as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)

    # ── 策略参数 config.yaml ─────────────────────

    def _handle_get_strategy_config(self, slug: str):
        slug = slug.strip().lower()
        params = _get_strategy_params(slug)
        self._send_json({
            "ok": True,
            "slug": slug,
            "params": params,
            "params_yaml": yaml.dump(
                params, allow_unicode=True, default_flow_style=False, sort_keys=False
            ).strip() if params else "",
            "config_path": "config.yaml → strategies." + slug,
        })

    def _handle_save_strategy_config(self, slug: str):
        payload = self._read_json_body()
        if payload is None:
            return
        slug = slug.strip().lower()
        try:
            params = _parse_strategy_params(payload)
        except ValueError as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)
            return
        try:
            _set_strategy_params(slug, params)
            _signal_worker_reload()
            self._send_json({
                "ok": True,
                "slug": slug,
                "params": params,
                "reload_signaled": True,
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    # ── 策略源码 GET ──────────────────────────────

    def _handle_get_strategy_source(self, slug: str):
        strategy_path = STRATEGY_DIR / f"{slug}.py"
        if not strategy_path.exists():
            self._send_json({"ok": False, "error": f"策略文件不存在: {slug}.py"}, status=404)
            return

        try:
            code = strategy_path.read_text(encoding="utf-8")
            self._send_json({
                "ok": True,
                "slug": slug,
                "file_path": str(strategy_path.relative_to(ROOT)),
                "code": code,
                "modified": datetime.fromtimestamp(strategy_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    # ── 策略源码 POST（保存） ────────────────────

    def _handle_save_strategy_source(self, slug: str):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            self._send_json({"ok": False, "error": "请求体为空"}, status=400)
            return

        body = self.rfile.read(content_length).decode("utf-8")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            self._send_json({"ok": False, "error": "JSON 解析失败"}, status=400)
            return

        code = payload.get("code", "").strip()
        if not code:
            self._send_json({"ok": False, "error": "代码内容为空"}, status=400)
            return

        strategy_path = STRATEGY_DIR / f"{slug}.py"
        if not strategy_path.exists():
            self._send_json({"ok": False, "error": f"策略文件不存在: {slug}.py"}, status=404)
            return

        # 基础语法检查
        try:
            compile(code, str(strategy_path), "exec")
        except SyntaxError as e:
            self._send_json({
                "ok": False,
                "error": f"语法错误 (行{e.lineno}): {e.msg}",
                "lineno": e.lineno,
            }, status=400)
            return

        try:
            # 写入文件
            strategy_path.write_text(code, encoding="utf-8")
            # 写入重载标志（worker 下次扫描时检测并重载）
            RELOAD_FLAG.write_text(datetime.now().isoformat())

            self._send_json({
                "ok": True,
                "slug": slug,
                "message": "策略已保存，下次扫描时自动重载",
                "reload_signaled": True,
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    # ── 创建策略 ──────────────────────────────────

    def _handle_create_strategy(self):
        payload = self._read_json_body()
        if payload is None:
            return

        slug = (payload.get("slug") or "").strip().lower()
        name = (payload.get("name") or "").strip() or slug
        description = (payload.get("description") or "").strip()

        try:
            params = _parse_strategy_params(payload)
        except ValueError as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        err = _validate_slug(slug)
        if err:
            self._send_json({"ok": False, "error": err}, status=400)
            return

        strategy_path = STRATEGY_DIR / f"{slug}.py"
        if strategy_path.exists():
            self._send_json({"ok": False, "error": f"策略已存在: {slug}.py"}, status=409)
            return

        code = _strategy_template(slug, name, description)
        try:
            compile(code, str(strategy_path), "exec")
        except SyntaxError as e:
            self._send_json({"ok": False, "error": f"模板生成失败: {e.msg}"}, status=500)
            return

        try:
            STRATEGY_DIR.mkdir(parents=True, exist_ok=True)
            strategy_path.write_text(code, encoding="utf-8")
            _update_config_strategy(slug, add=True, params=params)
            strategies = _reload_registry()
            _signal_worker_reload()
            self._send_json({
                "ok": True,
                "slug": slug,
                "name": name,
                "file_path": str(strategy_path.relative_to(ROOT)),
                "strategies": strategies,
                "reload_signaled": True,
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    # ── 删除策略 ──────────────────────────────────

    def _handle_delete_strategy(self, slug: str):
        slug = slug.strip().lower()
        err = _validate_slug(slug)
        if err and slug not in {s for s in _list_strategy_slugs_on_disk()}:
            self._send_json({"ok": False, "error": err}, status=400)
            return

        strategy_path = STRATEGY_DIR / f"{slug}.py"
        if not strategy_path.exists():
            self._send_json({"ok": False, "error": f"策略文件不存在: {slug}.py"}, status=404)
            return

        registered = list_strategies()
        if len(registered) <= 1 and slug in registered:
            self._send_json({"ok": False, "error": "至少保留一个策略，无法删除最后一个"}, status=400)
            return

        try:
            strategy_path.unlink()
            _update_config_strategy(slug, add=False)
            full = f"src.quant_strategies.strategies.{slug}"
            sys.modules.pop(full, None)
            strategies = _reload_registry()
            _signal_worker_reload()
            self._send_json({
                "ok": True,
                "slug": slug,
                "strategies": strategies,
                "reload_signaled": True,
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    def _read_json_body(self) -> dict | None:
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            self._send_json({"ok": False, "error": "请求体为空"}, status=400)
            return None
        body = self.rfile.read(content_length).decode("utf-8")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            self._send_json({"ok": False, "error": "JSON 解析失败"}, status=400)
            return None

    # ── Worker 重载 ──────────────────────────────

    def _handle_reload_worker(self):
        """立即通知 worker 重载策略（写入标志文件）"""
        try:
            _reload_registry()
            _signal_worker_reload()
            self._send_json({
                "ok": True,
                "message": f"重载信号已发送，下次扫描将加载新策略 (flag: {RELOAD_FLAG})",
            })
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    def log_message(self, format, *args):
        print(f"[futures-dashboard] {self.address_string()} - {format % args}")

    def _send_json(self, payload, *, status=200):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_index(self):
        index_path = STATIC_ROOT / "index.html"
        try:
            body = index_path.read_text(encoding="utf-8")
        except OSError:
            self.send_error(404, "index.html not found")
            return

        ver = _static_asset_version()
        body = body.replace('href="./styles.css"', f'href="./styles.css?v={ver}"')
        body = body.replace('src="./app.js"', f'src="./app.js?v={ver}"')
        if 'name="static-version"' not in body:
            body = body.replace(
                "<head>",
                f'<head>\n  <meta name="static-version" content="{ver}"/>',
                1,
            )
        else:
            body = re.sub(
                r'(<meta name="static-version" content=")[^"]*(")',
                rf"\g<1>{ver}\2",
                body,
                count=1,
            )

        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        parsed = urlparse(self.path)
        p = parsed.path.rstrip("/") or "/"
        if p.endswith((".js", ".css", ".html")) or p == "/" or parsed.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()


def _list_strategy_slugs_on_disk() -> list[str]:
    return [p.stem for p in STRATEGY_DIR.glob("*.py") if p.stem != "__init__"]


def _get_trigger_store() -> TriggerStore | None:
    cfg = _load_config_raw() if CONFIG_PATH.exists() else (_config or {})
    tcfg = cfg.get("trigger_tracking", {}) or {}
    if not tcfg.get("enabled", False):
        return None
    snap_cfg = cfg.get("snapshots", {}) or {}
    db_path = ROOT / tcfg.get("db_path", snap_cfg.get("db_path", "data/snapshots.db"))
    return TriggerStore(db_path, tcfg)


def _read_cache() -> dict | None:
    if not CACHE_PATH.exists():
        return None
    try:
        with open(CACHE_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _get_safe_config() -> dict:
    global _config
    if not _config:
        return {}
    safe = dict(_config)
    if "tqsdk" in safe:
        safe["tqsdk"] = {
            "username": "****" if safe["tqsdk"].get("username") else "",
            "password": "****" if safe["tqsdk"].get("password") else "",
        }
    return safe


def _start_worker(*, reason: str = "startup") -> bool:
    """Start the background data worker as a subprocess."""
    global _worker_proc

    existing = _discover_worker_pid()
    if existing is not None:
        if reason != "startup":
            print(f"[futures-dashboard] 数据采集器已在运行 (PID {existing})")
        return True

    try:
        WORKER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(WORKER_LOG_PATH, "a", encoding="utf-8")
        _worker_proc = subprocess.Popen(
            [sys.executable, str(ROOT / "src" / "data_worker.py")],
            cwd=str(ROOT),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        print(
            f"[futures-dashboard] 后台数据采集器已启动 (PID {_worker_proc.pid}, 原因: {reason})"
        )
        return True
    except Exception as e:
        print(f"[futures-dashboard] 启动数据采集器失败 ({reason}): {e}")
        return False


def _worker_watchdog_loop(interval_sec: float) -> None:
    """后台线程：周期性确认 Worker 进程存活，仅在已退出时重启。"""
    while True:
        time.sleep(interval_sec)
        if _is_worker_alive():
            continue
        print(
            f"[futures-dashboard] 看门狗: 数据采集器未运行，尝试重启 "
            f"(间隔 {int(interval_sec)}s)"
        )
        _start_worker(reason="watchdog")


def _start_worker_watchdog(interval_sec: float = WORKER_WATCHDOG_INTERVAL_SEC) -> None:
    thread = threading.Thread(
        target=_worker_watchdog_loop,
        args=(interval_sec,),
        name="worker-watchdog",
        daemon=True,
    )
    thread.start()
    print(
        f"[futures-dashboard] Worker 看门狗已启动 "
        f"(每 {int(interval_sec // 60)} 分钟自检，仅进程不存在时重启)"
    )


def _candidate_urls(port: int) -> list[str]:
    import socket
    urls = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip != "127.0.0.1":
                urls.append(f"http://{ip}:{port}/")
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        urls.append(f"http://{s.getsockname()[0]}:{port}/")
        s.close()
    except OSError:
        pass
    return urls


def main():
    global _config

    parser = argparse.ArgumentParser(description="期货量化策略监控仪表盘")
    parser.add_argument("--host", default=os.environ.get("DASHBOARD_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("DASHBOARD_PORT", DEFAULT_PORT)))
    args = parser.parse_args()

    # Load config
    if CONFIG_PATH.exists():
        _config = load_config(str(CONFIG_PATH))
        print(f"[futures-dashboard] 配置已加载: {len(_config.get('watchlist', []))} 个监控品种")

    # Start background data worker + periodic watchdog (no browser required)
    _start_worker()
    _start_worker_watchdog()

    SERVER_STAMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    SERVER_STAMP_PATH.write_text(str(int(time.time())), encoding="utf-8")

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"\n{'='*50}")
    print(f" 期货量化策略监控仪表盘")
    print(f"{'='*50}")
    print(f" 本地访问: http://localhost:{args.port}/")
    if args.host in {"0.0.0.0", "::"}:
        for url in _candidate_urls(args.port):
            print(f" 局域网:    {url}")
    print(f" 已注册策略: {', '.join(list_strategies().keys())}")
    print(f" 策略管理 API: POST /api/strategies, DELETE /api/strategy/<slug>")
    print(f" 策略编辑器 API (POST): /api/strategy/<slug>/source")
    print(f" 热重载触发: 保存后自动写入 .reload_strategies 标志")
    print(f" 数据采集器: {'已启动' if _is_worker_alive() else '启动失败'}")
    print(f"{'='*50}\n")

    def _sigterm(signum, frame):
        print("\n[futures-dashboard] 收到停止信号，清理...")
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _sigterm)
    signal.signal(signal.SIGINT, _sigterm)

    server.serve_forever()


if __name__ == "__main__":
    main()
