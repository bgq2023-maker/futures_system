"""触发信号事件库 — 落库与多时间点验证.

- trigger_events: 触发瞬间记录（false→true 边沿检测）
- trigger_validations: T+5/15/30/60/90/120 分钟价格验证
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.quant_strategies.bar_schedule import DEFAULT_TRADING_SESSIONS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trigger_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT NOT NULL,
    strategy_slug TEXT NOT NULL,
    strategy_name TEXT,
    symbol TEXT NOT NULL,
    contract_name TEXT,
    direction TEXT,
    confidence INTEGER,
    summary TEXT,
    trigger_price REAL,
    change_pct REAL,
    change_pct_basis TEXT,
    details_json TEXT,
    dedupe_key TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS trigger_validations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    horizon_minutes INTEGER NOT NULL,
    due_ts TEXT NOT NULL,
    validated_ts TEXT,
    price REAL,
    change_from_trigger_pct REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    FOREIGN KEY (event_id) REFERENCES trigger_events(id),
    UNIQUE(event_id, horizon_minutes)
);

CREATE INDEX IF NOT EXISTS idx_trigger_ts ON trigger_events(ts);
CREATE INDEX IF NOT EXISTS idx_trigger_session ON trigger_events(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_trigger_slug ON trigger_events(strategy_slug, ts);
CREATE INDEX IF NOT EXISTS idx_validation_due ON trigger_validations(status, due_ts);
CREATE INDEX IF NOT EXISTS idx_validation_event ON trigger_validations(event_id);
"""

DEFAULT_SESSIONS = DEFAULT_TRADING_SESSIONS

DEFAULT_HORIZONS = [5, 15, 30, 60, 90, 120]


def _hm_to_minutes(hm: str) -> int:
    parts = hm.strip().split(":")
    h, m = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    return h * 60 + m


def _parse_ts(ts: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%f"):
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue
    raise ValueError(f"invalid ts: {ts}")


def session_for_time(dt: datetime, sessions: list[dict] | None = None) -> str | None:
    """返回 dt 所属 session_id，不在任何时段则 None。"""
    sessions = sessions or DEFAULT_SESSIONS
    mod = dt.hour * 60 + dt.minute
    for sess in sessions:
        start_m = _hm_to_minutes(sess["start"])
        end_m = _hm_to_minutes(sess["end"])
        if start_m <= end_m:
            if start_m <= mod <= end_m:
                return sess["id"]
        elif mod >= start_m or mod <= end_m:
            return sess["id"]
    return None


def session_progress(dt: datetime, session: dict) -> float:
    """在时段内的相对位置 0~1。"""
    mod = dt.hour * 60 + dt.minute
    start_m = _hm_to_minutes(session["start"])
    end_m = _hm_to_minutes(session["end"])
    if start_m <= end_m:
        span = max(end_m - start_m, 1)
        return max(0.0, min(1.0, (mod - start_m) / span))
    if mod >= start_m:
        span = max((24 * 60 - start_m) + end_m, 1)
        return (mod - start_m) / span
    span = max((24 * 60 - start_m) + end_m, 1)
    return ((24 * 60 - start_m) + mod) / span


def session_duration_minutes(session: dict) -> int:
    start_m = _hm_to_minutes(session["start"])
    end_m = _hm_to_minutes(session["end"])
    if start_m <= end_m:
        return max(end_m - start_m, 1)
    return max((24 * 60 - start_m) + end_m, 1)


def validation_return_pct(
    trigger_price: float,
    price: float,
    direction: str | None,
) -> float:
    """策略收益率：做多涨为正，做空跌为正."""
    trig = float(trigger_price)
    if not trig:
        return 0.0
    raw = (float(price) - trig) / trig * 100.0
    d = (direction or "").strip()
    if d in ("做空", "short"):
        return -raw
    return raw


class TriggerStore:
    def __init__(self, db_path: str | Path, cfg: dict | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg or {}
        self.sessions = self.cfg.get("sessions") or DEFAULT_SESSIONS
        self.horizons = list(self.cfg.get("validation_horizons") or DEFAULT_HORIZONS)
        self.min_gap_seconds = int(self.cfg.get("min_gap_seconds", 300))
        ms_cfg = self.cfg.get("market_snapshots") or {}
        self.market_snapshot_mode = str(ms_cfg.get("mode", "validation_only")).strip().lower()
        self.market_snapshot_interval = int(ms_cfg.get("interval_seconds", 60))
        self.market_snapshot_lookahead = int(ms_cfg.get("lookahead_seconds", 180))
        self.market_snapshot_catchup = int(ms_cfg.get("catchup_seconds", 900))
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _session_by_id(self, session_id: str) -> dict | None:
        for s in self.sessions:
            if s.get("id") == session_id:
                return s
        return None

    def _last_event_ts(self, slug: str, symbol: str) -> datetime | None:
        cur = self._conn.execute(
            "SELECT ts FROM trigger_events WHERE strategy_slug=? AND symbol=? ORDER BY ts DESC LIMIT 1",
            (slug, symbol),
        )
        row = cur.fetchone()
        if not row:
            return None
        return _parse_ts(row["ts"])

    def process_scan(
        self,
        signals: dict[str, list[dict]],
        prev_states: dict[tuple[str, str], bool],
        *,
        ts: str | None = None,
    ) -> list[int]:
        """检测 false→true 边沿，在交易时段内落库触发事件。"""
        now = _parse_ts(ts) if ts else datetime.now()
        ts_str = now.strftime("%Y-%m-%d %H:%M:%S")
        sess_id = session_for_time(now, self.sessions)
        if not sess_id:
            return []

        created: list[int] = []
        for slug, sigs in signals.items():
            for s in sigs:
                sym = s.get("symbol")
                if not sym:
                    continue
                key = (slug, sym)
                cur_trig = bool(s.get("triggered"))
                was_trig = prev_states.get(key, False)
                prev_states[key] = cur_trig
                if not cur_trig or was_trig:
                    continue

                last_ts = self._last_event_ts(slug, sym)
                if last_ts and (now - last_ts).total_seconds() < self.min_gap_seconds:
                    continue

                dedupe_key = f"{slug}|{sym}|{now.strftime('%Y-%m-%d %H:%M')}"
                event_id = self._insert_event(
                    ts_str=ts_str,
                    session_id=sess_id,
                    signal=s,
                    dedupe_key=dedupe_key,
                )
                if event_id:
                    created.append(event_id)
        return created

    def _insert_event(
        self,
        *,
        ts_str: str,
        session_id: str,
        signal: dict,
        dedupe_key: str,
    ) -> int | None:
        details = signal.get("details") or {}
        try:
            cur = self._conn.execute(
                """INSERT INTO trigger_events (
                    ts, session_id, strategy_slug, strategy_name, symbol, contract_name,
                    direction, confidence, summary, trigger_price, change_pct,
                    change_pct_basis, details_json, dedupe_key
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ts_str,
                    session_id,
                    signal.get("strategy_slug"),
                    signal.get("strategy_name"),
                    signal.get("symbol"),
                    signal.get("contract_name"),
                    signal.get("direction"),
                    signal.get("confidence"),
                    signal.get("summary"),
                    signal.get("price"),
                    signal.get("change_pct"),
                    signal.get("change_pct_basis"),
                    json.dumps(details, ensure_ascii=False, default=str),
                    dedupe_key,
                ),
            )
            event_id = int(cur.lastrowid)
            trigger_dt = _parse_ts(ts_str)
            for horizon in self.horizons:
                due = trigger_dt + timedelta(minutes=int(horizon))
                self._conn.execute(
                    """INSERT INTO trigger_validations (
                        event_id, horizon_minutes, due_ts, status
                    ) VALUES (?,?,?,?)""",
                    (event_id, int(horizon), due.strftime("%Y-%m-%d %H:%M:%S"), "pending"),
                )
            self._conn.commit()
            return event_id
        except sqlite3.IntegrityError:
            return None

    def _snapshot_fresh(self, snap_ts: str, target: datetime, *, max_stale_seconds: int) -> bool:
        try:
            age = abs((_parse_ts(snap_ts) - target).total_seconds())
        except ValueError:
            return False
        return age <= max_stale_seconds

    def _nearest_market_price(
        self,
        symbol: str,
        target: datetime,
        *,
        max_stale_seconds: int = 900,
    ) -> float | None:
        """从 market_snapshots 取最接近 target 的价格（过期快照丢弃）。"""
        target_str = target.strftime("%Y-%m-%d %H:%M:%S")
        cur = self._conn.execute(
            """SELECT last_price, ts FROM market_snapshots
               WHERE symbol=? AND ts <= ?
               ORDER BY ts DESC LIMIT 1""",
            (symbol, target_str),
        )
        row = cur.fetchone()
        if (
            row
            and row["last_price"] is not None
            and self._snapshot_fresh(row["ts"], target, max_stale_seconds=max_stale_seconds)
        ):
            return float(row["last_price"])
        cur = self._conn.execute(
            """SELECT last_price, ts FROM market_snapshots
               WHERE symbol=? AND ts >= ?
               ORDER BY ts ASC LIMIT 1""",
            (symbol, target_str),
        )
        row = cur.fetchone()
        if (
            row
            and row["last_price"] is not None
            and self._snapshot_fresh(row["ts"], target, max_stale_seconds=max_stale_seconds)
        ):
            return float(row["last_price"])
        return None

    def symbols_needing_snapshots(
        self,
        *,
        lookahead_seconds: int | None = None,
        catchup_seconds: int | None = None,
        now: datetime | None = None,
    ) -> set[str]:
        """临近或刚过到期时刻、仍待验证的品种（仅这些需要行情快照备份）。"""
        now = now or datetime.now()
        lookahead = int(
            lookahead_seconds if lookahead_seconds is not None else self.market_snapshot_lookahead
        )
        catchup = int(
            catchup_seconds if catchup_seconds is not None else self.market_snapshot_catchup
        )
        due_until = (now + timedelta(seconds=lookahead)).strftime("%Y-%m-%d %H:%M:%S")
        due_since = (now - timedelta(seconds=catchup)).strftime("%Y-%m-%d %H:%M:%S")
        cur = self._conn.execute(
            """SELECT DISTINCT e.symbol
               FROM trigger_validations v
               JOIN trigger_events e ON e.id = v.event_id
               WHERE v.status='pending'
                 AND v.due_ts <= ?
                 AND v.due_ts >= ?""",
            (due_until, due_since),
        )
        return {str(row["symbol"]) for row in cur.fetchall() if row["symbol"]}

    def record_market_snapshots(
        self,
        quote_subs: dict[str, Any],
        name_map: dict[str, str] | None = None,
        *,
        ts: str | None = None,
        symbols: set[str] | list[str] | None = None,
    ) -> int:
        """写入行情快照；symbols 为空则写全部，否则仅写指定品种。"""
        if not quote_subs:
            return 0
        ts_str = ts or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        name_map = name_map or {}
        allow = set(symbols) if symbols is not None else None
        rows: list[tuple] = []
        for symbol, quote in quote_subs.items():
            if allow is not None and symbol not in allow:
                continue
            if quote is None:
                continue
            price = self._quote_price(quote)
            if price is None:
                continue
            rows.append((
                ts_str,
                symbol,
                name_map.get(symbol),
                price,
            ))
        if not rows:
            return 0
        self._conn.executemany(
            """INSERT INTO market_snapshots (ts, symbol, contract_name, last_price)
               VALUES (?,?,?,?)""",
            rows,
        )
        self._conn.commit()
        return len(rows)

    def record_validation_snapshots(
        self,
        quote_subs: dict[str, Any],
        name_map: dict[str, str] | None = None,
        *,
        ts: str | None = None,
    ) -> int:
        """仅为待验证品种写入快照（验证窗口内备份价）。"""
        symbols = self.symbols_needing_snapshots()
        if not symbols:
            return 0
        return self.record_market_snapshots(
            quote_subs,
            name_map,
            ts=ts,
            symbols=symbols,
        )

    @staticmethod
    def _quote_price(quote: Any) -> float | None:
        if quote is None:
            return None
        for attr in ("last_price", "close"):
            try:
                v = float(getattr(quote, attr))
                if v > 0:
                    return v
            except (TypeError, ValueError, AttributeError):
                continue
        return None

    def run_due_validations(
        self,
        quote_subs: dict[str, Any] | None = None,
        *,
        max_snapshot_stale_seconds: int = 900,
        live_quote_grace_seconds: int = 180,
    ) -> int:
        """执行到期的验证任务。"""
        now = datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        cur = self._conn.execute(
            """SELECT v.id AS vid, v.event_id, v.horizon_minutes, v.due_ts,
                      e.symbol, e.trigger_price, e.direction
               FROM trigger_validations v
               JOIN trigger_events e ON e.id = v.event_id
               WHERE v.status='pending' AND v.due_ts <= ?
               ORDER BY v.due_ts ASC
               LIMIT 200""",
            (now_str,),
        )
        rows = cur.fetchall()
        done = 0
        for row in rows:
            due_dt = _parse_ts(row["due_ts"])
            symbol = row["symbol"]
            trigger_price = row["trigger_price"]
            lag_seconds = (now - due_dt).total_seconds()

            price = None
            # 到期后短时间内用实时行情（即 T+N 验证价），比陈旧快照准确
            if quote_subs and lag_seconds <= live_quote_grace_seconds:
                price = self._quote_price(quote_subs.get(symbol))
            if price is None:
                price = self._nearest_market_price(
                    symbol,
                    due_dt,
                    max_stale_seconds=max_snapshot_stale_seconds,
                )
            if price is None and quote_subs:
                price = self._quote_price(quote_subs.get(symbol))

            if price is None or not trigger_price:
                self._conn.execute(
                    "UPDATE trigger_validations SET status='missed' WHERE id=?",
                    (row["vid"],),
                )
                done += 1
                continue

            change_pct = validation_return_pct(
                float(trigger_price),
                float(price),
                row["direction"],
            )
            self._conn.execute(
                """UPDATE trigger_validations SET
                    status='done', validated_ts=?, price=?, change_from_trigger_pct=?
                   WHERE id=?""",
                (now_str, price, round(change_pct, 4), row["vid"]),
            )
            done += 1
        if done:
            self._conn.commit()
        return done

    def list_events_for_date(self, date_str: str) -> list[dict[str, Any]]:
        start = f"{date_str} 00:00:00"
        end = f"{date_str} 23:59:59"
        cur = self._conn.execute(
            """SELECT * FROM trigger_events
               WHERE ts >= ? AND ts <= ?
               ORDER BY ts ASC""",
            (start, end),
        )
        events = []
        for row in cur.fetchall():
            events.append(self._row_to_event(row))
        return events

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT * FROM trigger_events WHERE id=?", (event_id,))
        row = cur.fetchone()
        if not row:
            return None
        ev = self._row_to_event(row)
        cur = self._conn.execute(
            """SELECT horizon_minutes, due_ts, validated_ts, price,
                      change_from_trigger_pct, status
               FROM trigger_validations WHERE event_id=?
               ORDER BY horizon_minutes ASC""",
            (event_id,),
        )
        ev["validations"] = [dict(r) for r in cur.fetchall()]
        return ev

    def _row_to_event(self, row: sqlite3.Row) -> dict[str, Any]:
        dt = _parse_ts(row["ts"])
        sess_id = row["session_id"]
        sess = self._session_by_id(sess_id) or {"id": sess_id, "start": "09:00", "end": "10:15"}
        details = {}
        if row["details_json"]:
            try:
                details = json.loads(row["details_json"])
            except json.JSONDecodeError:
                details = {}
        return {
            "id": row["id"],
            "ts": row["ts"],
            "time": dt.strftime("%H:%M"),
            "session_id": sess_id,
            "session_pct": round(session_progress(dt, sess), 4),
            "strategy_slug": row["strategy_slug"],
            "strategy_name": row["strategy_name"],
            "symbol": row["symbol"],
            "contract_name": row["contract_name"],
            "direction": row["direction"],
            "confidence": row["confidence"],
            "summary": row["summary"],
            "trigger_price": row["trigger_price"],
            "change_pct": row["change_pct"],
            "change_pct_basis": row["change_pct_basis"],
            "details": details,
        }

    def build_timeline_payload(self, date_str: str | None = None) -> dict[str, Any]:
        date_str = date_str or datetime.now().strftime("%Y-%m-%d")
        now = datetime.now()
        sessions_out = []
        for sess in self.sessions:
            dur = session_duration_minutes(sess)
            sessions_out.append({
                "id": sess["id"],
                "label": sess.get("label", sess["id"]),
                "start": sess["start"],
                "end": sess["end"],
                "duration_minutes": dur,
            })

        total_min = sum(s["duration_minutes"] for s in sessions_out) or 1
        sess_id = session_for_time(now, self.sessions)
        now_marker = None
        if sess_id:
            sess = self._session_by_id(sess_id)
            if sess:
                offset_min = 0
                for s in sessions_out:
                    if s["id"] == sess_id:
                        pct_in_sess = session_progress(now, sess)
                        global_pct = (offset_min + pct_in_sess * s["duration_minutes"]) / total_min
                        now_marker = {
                            "session_id": sess_id,
                            "session_pct": round(pct_in_sess, 4),
                            "global_pct": round(global_pct, 4),
                        }
                        break
                    offset_min += s["duration_minutes"]

        events = self.list_events_for_date(date_str)
        offset_map = {}
        acc = 0
        for s in sessions_out:
            offset_map[s["id"]] = acc / total_min
            acc += s["duration_minutes"]

        for ev in events:
            sid = ev["session_id"]
            sess = self._session_by_id(sid)
            if sess:
                base = offset_map.get(sid, 0)
                frac = ev["session_pct"] * (session_duration_minutes(sess) / total_min)
                ev["global_pct"] = round(base + frac, 4)

        return {
            "date": date_str,
            "sessions": sessions_out,
            "total_duration_minutes": total_min,
            "now_marker": now_marker,
            "events": events,
            "horizons": self.horizons,
        }

    def stats(self) -> dict[str, Any]:
        cur = self._conn.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM trigger_events")
        e_count, e_min, e_max = cur.fetchone()
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM trigger_validations WHERE status='pending'"
        )
        pending = cur.fetchone()[0]
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM trigger_validations WHERE status='done'"
        )
        done = cur.fetchone()[0]
        return {
            "trigger_events": e_count or 0,
            "first_event": e_min,
            "last_event": e_max,
            "validations_pending": pending or 0,
            "validations_done": done or 0,
        }
