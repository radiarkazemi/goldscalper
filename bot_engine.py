"""Main engine loop — runs in a QThread, emits status to the GUI."""
import logging
import time
import traceback

from PyQt5.QtCore import QThread, pyqtSignal

from market_analyzer import MarketAnalyzer
from confidence_engine import ConfidenceEngine
from entry_engine import EntryEngine
from risk_manager import RiskManager
from position_manager import PositionManager

log = logging.getLogger("engine")


class BotEngine(QThread):
    status_update = pyqtSignal(dict)
    log_line = pyqtSignal(str)

    def __init__(self, cfg, client, db):
        super().__init__()
        self.cfg = cfg
        self.client = client
        self.db = db
        self.analyzer = MarketAnalyzer(cfg, client)
        self.confidence = ConfidenceEngine(cfg, client)
        self.entry = EntryEngine(cfg, client)
        self.risk = RiskManager(cfg, client)
        self.posmgr = PositionManager(cfg, client, self.risk, db)
        self._running = False
        self._last_heartbeat = 0.0
        self.heartbeat_seconds = 60

    def stop(self):
        self._running = False

    def emergency_close(self):
        self.posmgr.emergency_close()
        self.log_line.emit("EMERGENCY CLOSE executed")

    def unlock_risk(self):
        self.risk.unlock()
        self.log_line.emit("Risk locks cleared manually")

    def run(self):
        self._running = True
        self.log_line.emit("Engine started")
        while self._running:
            try:
                self._tick()
            except Exception:
                log.error("Engine tick error:\n%s", traceback.format_exc())
                self.log_line.emit("ERROR — see bot.log")
            time.sleep(self.cfg.engine.poll_seconds)
        self.log_line.emit("Engine stopped")

    def _tick(self):
        ms = self.analyzer.analyze()
        status = {
            "market_state": ms.state,
            "session": ms.session_name or "—",
            "spread": ms.spread_points,
            "atr": ms.atr_value,
            "atr_ratio": ms.atr_ratio,
            "confidence": 0,
            "entry_state": self.entry.state,
            "cycle": None,
            "locked": self.risk.locked_reason,
            "equity": self.client.equity(),
        }

        # Always manage open cycle regardless of new-entry conditions
        self.posmgr.manage(ms)
        if self.posmgr.cycle:
            positions = self.client.bot_positions()
            status["cycle"] = {
                "direction": self.posmgr.cycle.direction,
                "positions": len(positions),
                "lots": sum(p.volume for p in positions),
                "float_pnl": sum(p.profit for p in positions),
                "trailing": self.posmgr.cycle.trailing_active,
            }

        can, why = self.risk.can_trade()
        if not can:
            status["locked"] = why
            self.entry.reset()
            self.status_update.emit(status)
            self._heartbeat(status, ms)
            return

        # One cycle at a time
        if self.posmgr.cycle is not None or not ms.tradable:
            if not ms.tradable:
                self.entry.reset()
            self.status_update.emit(status)
            self._heartbeat(status, ms)
            return

        # Evaluate confidence + entry state machine
        if self.entry.state == "IDLE":
            cr = self.confidence.evaluate(ms.direction)
            status["confidence"] = cr.score
            status["factors"] = cr.factors
            if cr.score >= self.cfg.confidence.threshold_trade:
                self.entry.arm(cr)
                self.log_line.emit(
                    f"ARMED {cr.direction} conf={cr.score} factors={cr.factors}")
        elif self.entry.state == "WAIT_PULLBACK":
            status["confidence"] = self.entry.confidence
            sig = self.entry.check()
            if sig.ready:
                self.log_line.emit(
                    f"ENTRY {sig.direction} @{sig.entry_price:.2f} sl={sig.sl_price:.2f}")
                if self.posmgr.open_cycle(sig):
                    self.log_line.emit("Cycle opened")
                self.entry.reset()
        status["entry_state"] = self.entry.state
        self.status_update.emit(status)
        self._heartbeat(status, ms)

    def _heartbeat(self, status, ms):
        """Periodic status line so the log shows the bot is alive and why
        it is (or isn't) trading."""
        now = time.time()
        if now - self._last_heartbeat < self.heartbeat_seconds:
            return
        self._last_heartbeat = now
        reason = ""
        if ms.reasons:
            reason = f" | why: {'; '.join(ms.reasons)}"
        elif status["locked"]:
            reason = f" | locked: {status['locked']}"
        cyc = status.get("cycle")
        cycle_part = ""
        if cyc:
            cycle_part = (f" | cycle {cyc['direction']} x{cyc['positions']} "
                          f"{cyc['float_pnl']:+.2f}")
        line = (f"[hb] {ms.state} | {status['session']} | "
                f"spread {status['spread']:.0f}pts | "
                f"ATR {status['atr']:.2f} ({status['atr_ratio']:.2f}x) | "
                f"conf {status['confidence']} | {status['entry_state']}"
                f"{cycle_part}{reason}")
        self.log_line.emit(line)
        log.info(line)
