"""Modules 12/15/16 — Position Scaling, Intelligent Trailing, Exit System.

Scaling (FLATTENED — no pyramid martingale):
  - max_positions (default 3)
  - each add = add_lot_ratio * first lot (default 0.75x, i.e. DEcreasing adds)
  - add only after price moved add_trigger_atr in favor since last fill
  - hard exposure cap enforced in RiskManager.calc room

Trailing:
  - activates after 1R
  - SL to last confirmed swing low/high (M5) minus ATR buffer, never backward
"""
import logging
import time

from market_analyzer import atr
from confidence_engine import swings

log = logging.getLogger("posmgr")


class Cycle:
    """One strategy cycle = the initial position plus its scale-ins."""

    def __init__(self, direction, first_ticket, first_lots, entry, sl, confidence):
        self.direction = direction
        self.tickets = [first_ticket]
        self.first_lots = first_lots
        self.first_entry = entry
        self.initial_sl = sl
        self.confidence = confidence
        self.last_add_price = entry
        self.last_add_time = time.time()
        self.trailing_active = False


class PositionManager:
    def __init__(self, cfg, client, risk, logger_db):
        self.cfg = cfg
        self.client = client
        self.risk = risk
        self.db = logger_db
        self.cycle: Cycle | None = None

    # ---------- open ----------
    def open_cycle(self, sig) -> bool:
        lots = self.risk.calc_lots(
            sig.entry_price, sig.sl_price, sig.confidence)
        if lots <= 0:
            log.warning("Lot calc returned 0 — no room or bad data")
            return False
        ticket = self.client.open_market(sig.direction, lots, sig.sl_price,
                                         comment=f"GS-c{sig.confidence}")
        if ticket is None:
            return False
        self.cycle = Cycle(sig.direction, ticket, lots, sig.entry_price,
                           sig.sl_price, sig.confidence)
        self.db.log_event("ENTRY", direction=sig.direction, price=sig.entry_price,
                          sl=sig.sl_price, lots=lots, confidence=sig.confidence,
                          note=sig.reason)
        return True

    # ---------- per-tick management ----------
    def manage(self, market_state):
        if self.cycle is None:
            return
        positions = {p.ticket: p for p in self.client.bot_positions()}
        # prune tickets closed by broker (SL hit etc.)
        alive = [t for t in self.cycle.tickets if t in positions]
        if not alive:
            self._finalize_cycle()
            return
        self.cycle.tickets = alive

        m5 = self.client.get_rates(self.cfg.timeframes.entry_tf, 120)
        if m5.empty:
            return
        a = float(atr(m5, self.cfg.filters.atr_period).iloc[-2])
        tick = self.client.get_tick()
        bull = self.cycle.direction == "BUY"
        price = tick.bid if bull else tick.ask

        self._maybe_scale(price, a)
        self._maybe_trail(positions, m5, a, price, bull)
        self._maybe_exit(market_state, m5, positions, bull)

    # ---------- scaling ----------
    def _maybe_scale(self, price, a):
        c = self.cycle
        if len(c.tickets) >= self.cfg.scaling.max_positions:
            return
        if time.time() - c.last_add_time < self.cfg.scaling.min_seconds_between_adds:
            return
        bull = c.direction == "BUY"
        moved = (price - c.last_add_price) if bull else (c.last_add_price - price)
        if moved < self.cfg.scaling.add_trigger_atr * a:
            return
        lots = round(c.first_lots * self.cfg.scaling.add_lot_ratio, 2)
        info = self.client.get_symbol_info()
        if lots < info.volume_min:
            return
        current = sum(p.volume for p in self.client.bot_positions())
        if current + lots > self.cfg.risk.max_total_exposure_lots:
            log.info("Scale-in skipped: exposure cap")
            return
        sl = price - self.cfg.risk.sl_atr_multiplier * a if bull \
            else price + self.cfg.risk.sl_atr_multiplier * a
        t = self.client.open_market(
            c.direction, lots, round(sl, 2), comment="GS-add")
        if t:
            c.tickets.append(t)
            c.last_add_price = price
            c.last_add_time = time.time()
            self.db.log_event("SCALE_IN", direction=c.direction, price=price,
                              sl=sl, lots=lots, confidence=c.confidence)

    # ---------- trailing ----------
    def _maybe_trail(self, positions, m5, a, price, bull):
        c = self.cycle
        first = positions.get(c.tickets[0])
        if first is None:
            return
        risk_dist = abs(c.first_entry - c.initial_sl)
        gained = (price - c.first_entry) if bull else (c.first_entry - price)
        if not c.trailing_active:
            if risk_dist > 0 and gained >= self.cfg.trailing.activate_after_rr * risk_dist:
                c.trailing_active = True
                self.db.log_event("TRAIL_ON", price=price)
            else:
                return

        closed = m5.iloc[:-1].tail(self.cfg.trailing.swing_lookback + 5)
        highs, lows = swings(closed)
        buf = self.cfg.trailing.atr_buffer_multiplier * a
        if bull and lows:
            new_sl = float(closed["low"].iloc[lows[-1]]) - buf
        elif not bull and highs:
            new_sl = float(closed["high"].iloc[highs[-1]]) + buf
        else:
            return

        for t in c.tickets:
            p = positions.get(t)
            if p is None:
                continue
            improve = (new_sl > p.sl + 0.01) if bull else (p.sl ==
                                                           0 or new_sl < p.sl - 0.01)
            valid = (new_sl < price) if bull else (new_sl > price)
            if improve and valid:
                if self.client.modify_sl(t, new_sl):
                    self.db.log_event("TRAIL", price=price,
                                      sl=new_sl, note=f"ticket {t}")

    # ---------- exits ----------
    def _maybe_exit(self, market_state, m5, positions, bull):
        reasons = []
        # Opposite BOS on entry TF
        closed = m5.iloc[:-1]
        highs, lows = swings(closed.tail(60))
        base = len(closed) - 60 if len(closed) > 60 else 0
        last_close = closed["close"].iloc[-1]
        if bull and lows:
            if last_close < closed["low"].iloc[base + lows[-1] if base else lows[-1]]:
                reasons.append("Opposite BOS")
        elif not bull and highs:
            if last_close > closed["high"].iloc[base + highs[-1] if base else highs[-1]]:
                reasons.append("Opposite BOS")
        # ATR contraction
        a_series = atr(m5, self.cfg.filters.atr_period)
        if a_series.iloc[-2] < 0.5 * a_series.tail(50).mean():
            reasons.append("ATR contraction")
        # Market flipped to dangerous
        if market_state and market_state.state == "DANGEROUS":
            reasons.append("Dangerous market state")

        if reasons:
            log.info("Exit cycle: %s", reasons)
            for t in list(self.cycle.tickets):
                self.client.close_position(t)
            self.db.log_event("EXIT", note=", ".join(reasons))
            self._finalize_cycle()

    def _finalize_cycle(self):
        if self.cycle is None:
            return
        # sum realized profit of the cycle from today's bot deals
        from datetime import datetime, timezone, timedelta
        start = datetime.now(timezone.utc) - timedelta(hours=24)
        deals = self.client.bot_history_deals(
            start, datetime.now(timezone.utc) + timedelta(days=1))
        pos_ids = set(self.cycle.tickets)
        profit = sum(d.profit + d.commission + d.swap
                     for d in deals if d.position_id in pos_ids)
        self.risk.register_result(profit)
        self.db.log_trade_close(self.cycle, profit)
        log.info("Cycle closed. P/L=%.2f consec_losses=%d",
                 profit, self.risk.consecutive_losses)
        self.cycle = None

    def emergency_close(self):
        if self.cycle:
            self.client.close_all_bot()
            self._finalize_cycle()
