"""TqSdk data provider — fetches K-line data for futures contracts."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pandas as pd


class TqDataProvider:
    """Wraps TqSdk API for fetching K-line data.

    Usage:
        provider = TqDataProvider(username, password)
        provider.connect()

        # Single fetch
        df = provider.get_kline_serial("SHFE.rb2510", 1800, 20)
    """

    def __init__(self, username: str = "", password: str = ""):
        self._api: Any = None
        self._username = username
        self._password = password
        self._connected = False
        self._auth_error = None

    def connect(self) -> bool:
        """Create TqApi connection."""
        try:
            from tqsdk import TqApi, TqAuth

            if self._username and self._password:
                self._api = TqApi(auth=TqAuth(self._username, self._password))
            else:
                self._api = TqApi()
            self._connected = True
            return True
        except Exception as e:
            self._auth_error = str(e)
            self._connected = False
            return False

    def close(self) -> None:
        if self._api is not None:
            try:
                self._api.close()
            except Exception:
                pass
            self._api = None
            self._connected = False

    def get_kline_serial(self, symbol: str, seconds: int, bars: int, timeout: float = 5.0) -> pd.DataFrame | None:
        """Fetch K-line for one symbol. Internal use."""
        if not self._connected:
            return None
        try:
            serial = self._api.get_kline_serial(
                symbol, duration_seconds=seconds, data_length=bars
            )
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    self._api.wait_update()
                except Exception:
                    time.sleep(0.05)
                    continue
                # Check if we have data
                if serial is not None and len(serial) > 1:
                    try:
                        c = serial["close"].iloc[-1]
                        if float(c) != 0:
                            break
                    except Exception:
                        break
            if serial is not None and len(serial) > 1:
                df = serial.copy()
                required = ["open", "high", "low", "close", "volume"]
                for col in required:
                    if col not in df.columns:
                        return None
                return df
            return None
        except Exception as e:
            return None

    def fetch_all(self, watchlist: list[dict], timeframes: dict[str, tuple[int, int]], timeout_per: float = 5.0) -> dict[str, dict[str, pd.DataFrame]]:
        """Fetch data for all contracts, one by one with per-contract timeout.

        Args:
            watchlist: [{symbol, name}, ...]
            timeframes: {label: (seconds, bars), ...}
            timeout_per: seconds per contract per timeframe

        Returns:
            {symbol: {label: DataFrame, ...}, ...}
        """
        result: dict[str, dict[str, pd.DataFrame]] = {}
        total = len(watchlist)

        for idx, item in enumerate(watchlist):
            symbol = item["symbol"]
            name = item.get("name", symbol)
            klines: dict[str, pd.DataFrame] = {}

            for label, (seconds, bars) in timeframes.items():
                try:
                    df = self.get_kline_serial(symbol, seconds, bars, timeout=timeout_per)
                    if df is not None and len(df) > 1:
                        klines[label] = df
                except Exception:
                    pass

            if klines:
                result[symbol] = klines

            if (idx + 1) % 10 == 0 or idx == total - 1:
                print(f"  [fetch] {idx+1}/{total} done, {len(result)} with data")

        return result

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def auth_error(self) -> str | None:
        return self._auth_error


def load_config(config_path: str | Path) -> dict:
    """Load YAML config."""
    import yaml

    with open(config_path) as f:
        return yaml.safe_load(f)
