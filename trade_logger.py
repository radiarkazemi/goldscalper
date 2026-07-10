"""Modules 20/22 — Logging + ML-ready trade journal (SQLite)."""
import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler


def setup_logging(log_dir: str):
    os.makedirs(log_dir, exist_ok=True)
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(os.path.join(log_dir, "bot.log"),
                             maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


class TradeDB:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self._init()

    def _init(self):
        with self._lock:
            self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT, kind TEXT, direction TEXT,
                price REAL, sl REAL, lots REAL,
                confidence INTEGER, note TEXT
            );
            CREATE TABLE IF NOT EXISTS trades(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_close TEXT, direction TEXT,
                first_entry REAL, initial_sl REAL,
                positions INTEGER, confidence INTEGER,
                profit REAL, meta TEXT
            );""")
            self.conn.commit()

    def log_event(self, kind, direction="", price=0.0, sl=0.0,
                  lots=0.0, confidence=0, note=""):
        with self._lock:
            self.conn.execute(
                "INSERT INTO events(ts,kind,direction,price,sl,lots,confidence,note) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), kind, direction,
                 price, sl, lots, confidence, note))
            self.conn.commit()

    def log_trade_close(self, cycle, profit: float):
        meta = json.dumps({"tickets": cycle.tickets})
        with self._lock:
            self.conn.execute(
                "INSERT INTO trades(ts_close,direction,first_entry,initial_sl,"
                "positions,confidence,profit,meta) VALUES(?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), cycle.direction,
                 cycle.first_entry, cycle.initial_sl, len(cycle.tickets),
                 cycle.confidence, profit, meta))
            self.conn.commit()

    def recent_events(self, n=100):
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts,kind,direction,price,confidence,note FROM events "
                "ORDER BY id DESC LIMIT ?", (n,))
            return cur.fetchall()

    def stats(self):
        with self._lock:
            cur = self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(profit),0), "
                "COALESCE(SUM(CASE WHEN profit>0 THEN 1 ELSE 0 END),0) FROM trades")
            total, pnl, wins = cur.fetchone()
        wr = (wins / total * 100) if total else 0.0
        return {"trades": total, "pnl": pnl, "win_rate": wr}
