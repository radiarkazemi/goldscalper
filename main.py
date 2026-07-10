"""Gold Scalper V1 — entry point.
Usage: python main.py
Requires: MetaTrader5, pandas, PyQt5  (pip install MetaTrader5 pandas PyQt5)
"""
import sys

from PyQt5.QtWidgets import QApplication, QMessageBox

from config import load_config
from trade_logger import setup_logging, TradeDB
from mt5_client import MT5Client
from bot_engine import BotEngine
from gui import MainWindow


def main():
    cfg = load_config()
    setup_logging(cfg.logging.log_dir)

    app = QApplication(sys.argv)

    client = MT5Client(cfg.mt5.symbol, cfg.mt5.magic_number, cfg.mt5.deviation_points)
    if not client.connect():
        QMessageBox.critical(None, "MT5",
                             "Could not connect to MetaTrader 5.\n"
                             "Make sure the terminal is running and the symbol exists.")
        sys.exit(1)

    db = TradeDB(cfg.logging.db_path)
    engine = BotEngine(cfg, client, db)
    win = MainWindow(cfg, engine, client, db)
    win.show()

    code = app.exec_()
    client.shutdown()
    sys.exit(code)


if __name__ == "__main__":
    main()