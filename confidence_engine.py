"""Module 2 — Trend Confidence Engine (graded scoring version).

Factors give PARTIAL credit instead of all-or-nothing, so a strong intraday
setup can trade even when the H1 trend is lazy:

  htf_trend        30 full (H1 EMA50/200 aligned + price side)
                   15 partial (price on right side of H1 EMA50 only)
  bos              25 full (M15 close beyond last opposite swing)
                   12 partial (last swing tested by wick within 5 bars)
  displacement     20  — displacement candle on M5 (config-driven size)
  fvg              15  — fresh Fair Value Gap on M5 in trend direction
  liquidity_sweep  10  — recent sweep of a prior swing before the impulse

Score 0-100. Trade only at/above threshold (config: confidence.threshold_trade).
"""
import logging
from dataclasses import dataclass, field

import pandas as pd

from market_analyzer import atr, ema

log = logging.getLogger("confidence")


def swings(df: pd.DataFrame, left: int = 2, right: int = 2):
    """Return (swing_high_idx, swing_low_idx) lists on closed bars."""
    highs, lows = [], []
    h, l = df["high"].values, df["low"].values
    for i in range(left, len(df) - right):
        if h[i] == max(h[i - left:i + right + 1]):
            highs.append(i)
        if l[i] == min(l[i - left:i + right + 1]):
            lows.append(i)
    return highs, lows


@dataclass
class ConfidenceResult:
    score: int = 0
    direction: str = ""
    factors: dict = field(default_factory=dict)
    fvg_zone: tuple | None = None            # (low, high) of most recent aligned FVG
    displacement_range: tuple | None = None  # (low, high) of impulse leg
    notes: list = field(default_factory=list)


class ConfidenceEngine:
    def __init__(self, cfg, client):
        self.cfg = cfg
        self.client = client

    def evaluate(self, direction: str) -> ConfidenceResult:
        r = ConfidenceResult(direction=direction)
        w = self.cfg.confidence.weights.raw()
        bull = direction == "BUY"

        h1 = self.client.get_rates(self.cfg.timeframes.bias_tf, 260)
        m15 = self.client.get_rates(self.cfg.timeframes.structure_tf, 200)
        m5 = self.client.get_rates(self.cfg.timeframes.entry_tf, 200)
        if h1.empty or m15.empty or m5.empty:
            r.notes.append("Missing data")
            return r

        info = self.client.get_symbol_info()
        point = info.point if info else 0.01

        # 1) HTF trend (H1) — graded
        e50 = ema(h1["close"], 50).iloc[-2]
        e200 = ema(h1["close"], 200).iloc[-2]
        px = h1["close"].iloc[-2]
        full = (e50 > e200 and px > e50) if bull else (e50 < e200 and px < e50)
        partial = (px > e50) if bull else (px < e50)
        if full:
            r.factors["htf_trend"] = w["htf_trend"]
        elif partial:
            r.factors["htf_trend"] = w["htf_trend"] // 2
        else:
            r.factors["htf_trend"] = 0

        # 2) BOS on M15 — graded (close-break full, wick-test partial)
        highs, lows = swings(m15.iloc[:-1])
        last_close = m15["close"].iloc[-2]
        score_bos = 0
        if bull and highs:
            lvl = m15["high"].iloc[highs[-1]]
            if last_close > lvl:
                score_bos = w["bos"]
            elif (m15["high"].iloc[-6:-1] >= lvl).any():
                score_bos = w["bos"] // 2
        elif not bull and lows:
            lvl = m15["low"].iloc[lows[-1]]
            if last_close < lvl:
                score_bos = w["bos"]
            elif (m15["low"].iloc[-6:-1] <= lvl).any():
                score_bos = w["bos"] // 2
        r.factors["bos"] = score_bos

        # 3) Displacement on M5 within last 3 closed bars
        a5 = atr(m5, self.cfg.filters.atr_period)
        disp = False
        for i in range(-4, -1):
            bar = m5.iloc[i]
            body = abs(bar["close"] - bar["open"])
            rng = bar["high"] - bar["low"]
            if rng <= 0 or pd.isna(a5.iloc[i]):
                continue
            right_dir = bar["close"] > bar["open"] if bull else bar["close"] < bar["open"]
            if (right_dir
                    and body >= self.cfg.entry.displacement_body_atr * a5.iloc[i]
                    and body / rng >= self.cfg.entry.displacement_body_ratio):
                disp = True
                r.displacement_range = (float(bar["low"]), float(bar["high"]))
                break
        r.factors["displacement"] = w["displacement"] if disp else 0

        # 4) FVG on M5 (3-candle gap), aligned & unfilled, within last 15 bars
        fvg_min = self.cfg.entry.fvg_min_points * point
        zone = None
        for i in range(len(m5) - 3, max(len(m5) - 18, 2), -1):
            c0, c2 = m5.iloc[i - 2], m5.iloc[i]
            if bull and c2["low"] - c0["high"] >= fvg_min:
                lo, hi = float(c0["high"]), float(c2["low"])
                if m5["low"].iloc[i + 1:].min() > lo:  # not fully filled
                    zone = (lo, hi); break
            if not bull and c0["low"] - c2["high"] >= fvg_min:
                lo, hi = float(c2["high"]), float(c0["low"])
                if m5["high"].iloc[i + 1:].max() < hi:
                    zone = (lo, hi); break
        r.fvg_zone = zone
        r.factors["fvg"] = w["fvg"] if zone else 0

        # 5) Liquidity sweep: within last 20 M5 bars a wick pierced a prior
        #    swing against trend direction then closed back
        sw_h, sw_l = swings(m5.iloc[:-21]) if len(m5) > 40 else ([], [])
        sweep = False
        recent = m5.iloc[-21:-1]
        if bull and sw_l:
            lvl = m5["low"].iloc[sw_l[-1]]
            sweep = ((recent["low"] < lvl) & (recent["close"] > lvl)).any()
        elif not bull and sw_h:
            lvl = m5["high"].iloc[sw_h[-1]]
            sweep = ((recent["high"] > lvl) & (recent["close"] < lvl)).any()
        r.factors["liquidity_sweep"] = w["liquidity_sweep"] if sweep else 0

        r.score = int(sum(r.factors.values()))
        return r