"""Module 1 — Market Analyzer.
Determines if the environment is tradable BEFORE any signal logic runs.
States: TRENDING_UP / TRENDING_DOWN / RANGING / DANGEROUS / CLOSED_SESSION
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone, time as dtime

import pandas as pd

log = logging.getLogger("market_analyzer")


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(),
                   (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False).mean()


@dataclass
class MarketState:
    state: str = "UNKNOWN"
    tradable: bool = False
    direction: str = ""          # "BUY" / "SELL" / ""
    atr_value: float = 0.0
    atr_ratio: float = 0.0
    spread_points: float = 0.0
    session_name: str = ""
    reasons: list = field(default_factory=list)


class MarketAnalyzer:
    def __init__(self, cfg, client):
        self.cfg = cfg
        self.client = client

    # ---------- session ----------
    def _current_session(self, now_utc: datetime) -> str:
        # Friday late-session block
        if now_utc.weekday() == 4:
            h, m = map(int, self.cfg.sessions.block_friday_after_utc.split(":"))
            if now_utc.time() >= dtime(h, m):
                return ""
        for s in self.cfg.sessions.allowed_utc:
            sh, sm = map(int, s["start"].split(":"))
            eh, em = map(int, s["end"].split(":"))
            if dtime(sh, sm) <= now_utc.time() < dtime(eh, em):
                return s["name"]
        return ""

    # ---------- main ----------
    def analyze(self) -> MarketState:
        ms = MarketState()
        now = datetime.now(timezone.utc)

        ms.session_name = self._current_session(now)
        if not ms.session_name:
            ms.state = "CLOSED_SESSION"
            ms.reasons.append("Outside allowed sessions")
            return ms

        ms.spread_points = self.client.spread_points()
        if ms.spread_points > self.cfg.filters.max_spread_points:
            ms.state = "DANGEROUS"
            ms.reasons.append(f"Spread {ms.spread_points:.0f} > max")
            return ms

        df = self.client.get_rates(self.cfg.timeframes.structure_tf, 300)
        if df.empty or len(df) < 210:
            ms.state = "DANGEROUS"
            ms.reasons.append("Insufficient rate data")
            return ms

        a = atr(df, self.cfg.filters.atr_period)
        ms.atr_value = float(a.iloc[-2])  # last CLOSED bar
        avg_atr = float(a.tail(self.cfg.filters.atr_lookback_avg).mean())
        ms.atr_ratio = ms.atr_value / avg_atr if avg_atr > 0 else 0.0
        if ms.atr_ratio < self.cfg.filters.atr_min_ratio:
            ms.state = "RANGING"
            ms.reasons.append(f"ATR ratio {ms.atr_ratio:.2f} below threshold")
            return ms

        # Trend: EMA50 vs EMA200 + structure of closed bars
        close = df["close"]
        e50, e200 = ema(close, 50).iloc[-2], ema(close, 200).iloc[-2]
        last = close.iloc[-2]
        recent = df.iloc[-40:-1]
        hh = recent["high"].iloc[-10:].max() > recent["high"].iloc[:-10].max()
        ll = recent["low"].iloc[-10:].min() < recent["low"].iloc[:-10].min()

        if e50 > e200 and last > e50 and hh:
            ms.state, ms.direction, ms.tradable = "TRENDING_UP", "BUY", True
        elif e50 < e200 and last < e50 and ll:
            ms.state, ms.direction, ms.tradable = "TRENDING_DOWN", "SELL", True
        else:
            ms.state = "RANGING"
            ms.reasons.append("No aligned trend structure")
        return ms
