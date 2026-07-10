"""Modules 13/17/19 — Risk Management & Daily Protection.
All P&L checks are BOT-ONLY (magic-number filtered) so manual trades or other
bots on the same account never trip these guards — v4 lesson applied.
"""
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger("risk")


class RiskManager:
    def __init__(self, cfg, client):
        self.cfg = cfg
        self.client = client
        self.consecutive_losses = 0
        self.locked_reason = ""

    # ---------- lot sizing ----------
    def risk_percent_for(self, confidence: int) -> float:
        if confidence >= self.cfg.risk.confidence_high:
            return self.cfg.risk.risk_percent_high
        return self.cfg.risk.risk_percent_base

    def calc_lots(self, entry: float, sl: float, confidence: int) -> float:
        info = self.client.get_symbol_info()
        equity = self.client.equity()
        if info is None or equity <= 0:
            return 0.0
        risk_money = equity * self.risk_percent_for(confidence) / 100.0
        sl_dist = abs(entry - sl)
        if sl_dist <= 0:
            return 0.0
        # value per lot per price unit
        tick_val = info.trade_tick_value
        tick_size = info.trade_tick_size or info.point
        loss_per_lot = (sl_dist / tick_size) * tick_val
        if loss_per_lot <= 0:
            return 0.0
        lots = risk_money / loss_per_lot
        step = info.volume_step or 0.01
        lots = max(info.volume_min, (lots // step) * step)
        lots = min(lots, info.volume_max)
        # exposure cap including current bot positions
        current = sum(p.volume for p in self.client.bot_positions())
        room = self.cfg.risk.max_total_exposure_lots - current
        return round(max(0.0, min(lots, room)), 2)

    # ---------- daily / weekly guards ----------
    def _bot_pnl_since(self, since: datetime) -> float:
        deals = self.client.bot_history_deals(
            since, datetime.now(timezone.utc) + timedelta(days=1))
        return sum(d.profit + d.commission + d.swap for d in deals)

    def can_trade(self) -> tuple[bool, str]:
        if self.locked_reason:
            return False, self.locked_reason
        equity = self.client.equity()
        if equity <= 0:
            return False, "No equity data"

        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=day_start.weekday())

        daily = self._bot_pnl_since(day_start)
        weekly = self._bot_pnl_since(week_start)

        if daily <= -equity * self.cfg.risk.max_daily_loss_percent / 100:
            self.locked_reason = f"Daily loss limit hit ({daily:.2f})"
        elif weekly <= -equity * self.cfg.risk.max_weekly_loss_percent / 100:
            self.locked_reason = f"Weekly loss limit hit ({weekly:.2f})"
        elif daily >= equity * self.cfg.risk.daily_profit_target_percent / 100:
            self.locked_reason = f"Daily profit target reached ({daily:.2f})"
        elif self.consecutive_losses >= self.cfg.risk.max_consecutive_losses:
            self.locked_reason = f"{self.consecutive_losses} consecutive losses"

        if self.locked_reason:
            log.warning("Trading locked: %s", self.locked_reason)
            return False, self.locked_reason
        return True, ""

    def register_result(self, profit: float):
        if profit < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0

    def unlock(self):
        self.locked_reason = ""
        self.consecutive_losses = 0
