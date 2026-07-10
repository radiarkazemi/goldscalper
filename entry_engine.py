"""Module 3 — Entry Logic.
State machine: IDLE -> ARMED (impulse+confidence) -> WAIT_PULLBACK -> TRIGGERED.
Entry only after price pulls back into FVG or 50% of displacement leg AND a
continuation candle closes in trend direction. Advisory data included so the
GUI can display why the entry fired.
"""
import logging
import time
from dataclasses import dataclass, field

from market_analyzer import atr

log = logging.getLogger("entry")


@dataclass
class EntrySignal:
    ready: bool = False
    direction: str = ""
    entry_price: float = 0.0
    sl_price: float = 0.0
    zone: tuple | None = None
    confidence: int = 0
    reason: str = ""


class EntryEngine:
    def __init__(self, cfg, client):
        self.cfg = cfg
        self.client = client
        self.reset()

    def reset(self):
        self.state = "IDLE"
        self.direction = ""
        self.zone = None
        self.leg = None
        self.confidence = 0
        self.armed_at_bar = None
        self._last_bar_time = None

    def arm(self, conf_result):
        """Called by engine when confidence >= threshold."""
        self.direction = conf_result.direction
        self.confidence = conf_result.score
        # Pullback target: FVG if present, else 50% of displacement leg
        if conf_result.fvg_zone:
            self.zone = conf_result.fvg_zone
        elif conf_result.displacement_range:
            lo, hi = conf_result.displacement_range
            mid = (lo + hi) / 2
            pad = (hi - lo) * 0.1
            self.zone = (mid - pad, mid + pad)
        else:
            self.reset()
            return
        self.leg = conf_result.displacement_range
        self.state = "WAIT_PULLBACK"
        self.armed_at_bar = time.time()
        log.info("ARMED %s conf=%d zone=%s",
                 self.direction, self.confidence, self.zone)

    def check(self) -> EntrySignal:
        sig = EntrySignal()
        if self.state != "WAIT_PULLBACK":
            return sig

        m5 = self.client.get_rates(self.cfg.timeframes.entry_tf, 60)
        if m5.empty:
            return sig

        bar_time = m5["time"].iloc[-2]
        if self._last_bar_time == bar_time:
            return sig  # evaluate once per closed bar
        self._last_bar_time = bar_time

        # Expire if too old
        bars_waited = int((time.time() - self.armed_at_bar) / 300)
        if bars_waited > self.cfg.entry.pullback_max_bars:
            log.info("Setup expired after %d bars", bars_waited)
            self.reset()
            return sig

        bull = self.direction == "BUY"
        # prev = pullback bar, last = confirmation
        prev, last = m5.iloc[-3], m5.iloc[-2]
        lo, hi = self.zone

        touched = prev["low"] <= hi if bull else prev["high"] >= lo
        # invalidation: full close through the zone
        invalid = prev["close"] < lo if bull else prev["close"] > hi
        if invalid:
            log.info("Zone invalidated by close-through")
            self.reset()
            return sig
        if not touched:
            return sig

        body = abs(last["close"] - last["open"])
        rng = last["high"] - last["low"]
        cont = (rng > 0 and body / rng >= self.cfg.entry.continuation_body_ratio
                and (last["close"] > last["open"]) == bull)
        if not cont:
            return sig

        # Build signal
        a5 = atr(m5, self.cfg.filters.atr_period).iloc[-2]
        tick = self.client.get_tick()
        entry = tick.ask if bull else tick.bid
        struct_sl = float(lo) if bull else float(hi)
        atr_sl = entry - self.cfg.risk.sl_atr_multiplier * a5 if bull \
            else entry + self.cfg.risk.sl_atr_multiplier * a5
        sl = min(struct_sl, atr_sl) if bull else max(
            struct_sl, atr_sl)  # farther one

        sig.ready = True
        sig.direction = self.direction
        sig.entry_price = float(entry)
        sig.sl_price = round(float(sl), 2)
        sig.zone = self.zone
        sig.confidence = self.confidence
        sig.reason = f"Pullback into {'FVG' if self.leg else 'zone'} + continuation close"
        self.state = "TRIGGERED"
        return sig
