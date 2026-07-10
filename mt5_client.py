"""Thin MT5 wrapper. All order operations are isolated by magic number
(bot-only ownership — same discipline as TraderBot v4's ticket-ownership fix)."""
import logging
import MetaTrader5 as mt5
import pandas as pd

log = logging.getLogger("mt5_client")

TF_MAP = {
    "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5, "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30, "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}


class MT5Client:
    def __init__(self, symbol: str, magic: int, deviation: int = 30):
        self.symbol = symbol
        self.magic = magic
        self.deviation = deviation
        self.connected = False

    # ---------- lifecycle ----------
    def connect(self) -> bool:
        if not mt5.initialize():
            log.error("MT5 initialize failed: %s", mt5.last_error())
            return False
        info = mt5.symbol_info(self.symbol)
        if info is None:
            log.error("Symbol %s not found", self.symbol)
            return False
        if not info.visible:
            mt5.symbol_select(self.symbol, True)
        self.connected = True
        log.info("Connected. Symbol=%s point=%s", self.symbol, info.point)
        return True

    def shutdown(self):
        mt5.shutdown()
        self.connected = False

    # ---------- market data ----------
    def get_rates(self, tf: str, count: int = 300) -> pd.DataFrame:
        rates = mt5.copy_rates_from_pos(self.symbol, TF_MAP[tf], 0, count)
        if rates is None or len(rates) == 0:
            return pd.DataFrame()
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        return df

    def get_tick(self):
        return mt5.symbol_info_tick(self.symbol)

    def get_symbol_info(self):
        return mt5.symbol_info(self.symbol)

    def spread_points(self) -> float:
        tick = self.get_tick()
        info = self.get_symbol_info()
        if tick is None or info is None:
            return float("inf")
        return (tick.ask - tick.bid) / info.point

    # ---------- account ----------
    def account(self):
        return mt5.account_info()

    def equity(self) -> float:
        acc = mt5.account_info()
        return acc.equity if acc else 0.0

    # ---------- positions (BOT-ONLY, filtered by magic) ----------
    def bot_positions(self):
        positions = mt5.positions_get(symbol=self.symbol) or []
        return [p for p in positions if p.magic == self.magic]

    def bot_history_deals(self, date_from, date_to):
        deals = mt5.history_deals_get(date_from, date_to) or []
        return [d for d in deals if d.magic == self.magic and d.symbol == self.symbol]

    # ---------- orders ----------
    def open_market(self, direction: str, lots: float, sl: float, tp: float = 0.0,
                    comment: str = "GS") -> int | None:
        """Returns ticket on success, None on failure."""
        tick = self.get_tick()
        if tick is None:
            return None
        is_buy = direction == "BUY"
        price = tick.ask if is_buy else tick.bid
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self.symbol,
            "volume": round(lots, 2),
            "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": self.deviation,
            "magic": self.magic,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        res = mt5.order_send(req)
        if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
            log.error("open_market failed: %s", res)
            return None
        log.info("Opened %s %.2f lots @ %.2f sl=%.2f ticket=%s",
                 direction, lots, price, sl, res.order)
        return res.order

    def modify_sl(self, ticket: int, new_sl: float) -> bool:
        pos = [p for p in self.bot_positions() if p.ticket == ticket]
        if not pos:
            return False
        p = pos[0]
        req = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": self.symbol,
            "position": ticket,
            "sl": round(new_sl, 2),
            "tp": p.tp,
        }
        res = mt5.order_send(req)
        ok = res is not None and res.retcode == mt5.TRADE_RETCODE_DONE
        if not ok:
            log.error("modify_sl failed ticket=%s: %s", ticket, res)
        return ok

    def close_position(self, ticket: int) -> bool:
        pos = [p for p in self.bot_positions() if p.ticket == ticket]
        if not pos:
            return False
        p = pos[0]
        tick = self.get_tick()
        is_buy = p.type == mt5.POSITION_TYPE_BUY
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self.symbol,
            "volume": p.volume,
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "position": ticket,
            "price": tick.bid if is_buy else tick.ask,
            "deviation": self.deviation,
            "magic": self.magic,
            "comment": "GS-close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        res = mt5.order_send(req)
        ok = res is not None and res.retcode == mt5.TRADE_RETCODE_DONE
        if ok:
            log.info("Closed ticket=%s", ticket)
        else:
            log.error("close failed ticket=%s: %s", ticket, res)
        return ok

    def close_all_bot(self):
        for p in self.bot_positions():
            self.close_position(p.ticket)
