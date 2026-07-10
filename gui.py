"""PyQt5 dark GUI — v4-style layout:
top status strip, confidence gauge, cycle panel, positions table, live log."""
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QFont, QColor
from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QGroupBox,
    QProgressBar, QHeaderView, QMessageBox
)

DARK_QSS = """
QMainWindow, QWidget { background: #14171c; color: #d7dce2; font-family: 'Segoe UI'; }
QGroupBox { border: 1px solid #2a2f38; border-radius: 6px; margin-top: 10px;
            font-weight: 600; color: #8fa3b8; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QLabel#value { color: #eaeef2; font-size: 15px; font-weight: 600; }
QLabel#good  { color: #4cd97b; font-weight: 700; }
QLabel#bad   { color: #ff5f6e; font-weight: 700; }
QLabel#warn  { color: #ffb44c; font-weight: 700; }
QPushButton { background: #1f2530; border: 1px solid #303845; border-radius: 5px;
              padding: 8px 18px; font-weight: 600; }
QPushButton:hover { background: #29303d; }
QPushButton#start { background: #1d3a2a; border-color: #2f6b47; color: #4cd97b; }
QPushButton#stop  { background: #3a1d22; border-color: #6b2f38; color: #ff5f6e; }
QPushButton#panic { background: #4a1a1a; border-color: #8b2f2f; color: #ffd7d7; }
QTableWidget { background: #171b21; gridline-color: #2a2f38; border: none; }
QHeaderView::section { background: #1c212a; color: #8fa3b8; border: none; padding: 5px; }
QTextEdit { background: #101318; border: 1px solid #2a2f38; border-radius: 5px;
            color: #9fb2c4; font-family: Consolas, monospace; font-size: 11px; }
QProgressBar { background: #1c212a; border: 1px solid #2a2f38; border-radius: 4px;
               text-align: center; color: #d7dce2; height: 22px; }
QProgressBar::chunk { background: #3d6ef7; border-radius: 3px; }
"""


class MainWindow(QMainWindow):
    def __init__(self, cfg, engine, client, db):
        super().__init__()
        self.cfg = cfg
        self.engine = engine
        self.client = client
        self.db = db
        self.setWindowTitle(f"Gold Scalper V1 — {cfg.mt5.symbol}")
        self.resize(1080, 720)
        self.setStyleSheet(DARK_QSS)
        self._build()
        engine.status_update.connect(self._on_status)
        engine.log_line.connect(self._append_log)

        self.pos_timer = QTimer(self)
        self.pos_timer.timeout.connect(self._refresh_positions)
        self.pos_timer.start(2000)

    # ---------- layout ----------
    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # top strip
        strip = QHBoxLayout()
        self.lbl_state = self._metric(strip, "MARKET")
        self.lbl_session = self._metric(strip, "SESSION")
        self.lbl_spread = self._metric(strip, "SPREAD")
        self.lbl_atr = self._metric(strip, "ATR (ratio)")
        self.lbl_equity = self._metric(strip, "EQUITY")
        self.lbl_lock = self._metric(strip, "RISK LOCK")
        root.addLayout(strip)

        # middle row: confidence + cycle
        mid = QHBoxLayout()
        conf_box = QGroupBox("Trend Confidence")
        cl = QVBoxLayout(conf_box)
        self.conf_bar = QProgressBar()
        self.conf_bar.setRange(0, 100)
        self.lbl_entry_state = QLabel("IDLE")
        self.lbl_entry_state.setObjectName("value")
        self.lbl_factors = QLabel("—")
        self.lbl_factors.setWordWrap(True)
        cl.addWidget(self.conf_bar)
        cl.addWidget(self.lbl_entry_state)
        cl.addWidget(self.lbl_factors)
        mid.addWidget(conf_box, 1)

        cyc_box = QGroupBox("Active Cycle")
        gy = QGridLayout(cyc_box)
        self.lbl_cyc_dir = QLabel("—")
        self.lbl_cyc_dir.setObjectName("value")
        self.lbl_cyc_pos = QLabel("—")
        self.lbl_cyc_lots = QLabel("—")
        self.lbl_cyc_pnl = QLabel("—")
        self.lbl_cyc_pnl.setObjectName("value")
        self.lbl_cyc_trail = QLabel("—")
        for r, (t, w) in enumerate([("Direction", self.lbl_cyc_dir),
                                    ("Positions", self.lbl_cyc_pos),
                                    ("Total lots", self.lbl_cyc_lots),
                                    ("Floating P/L", self.lbl_cyc_pnl),
                                    ("Trailing", self.lbl_cyc_trail)]):
            gy.addWidget(QLabel(t), r, 0)
            gy.addWidget(w, r, 1)
        mid.addWidget(cyc_box, 1)

        stat_box = QGroupBox("Session Stats (bot only)")
        sl = QGridLayout(stat_box)
        self.lbl_trades = QLabel("0")
        self.lbl_wr = QLabel("0%")
        self.lbl_pnl = QLabel("0.00")
        self.lbl_pnl.setObjectName("value")
        for r, (t, w) in enumerate([("Closed cycles", self.lbl_trades),
                                    ("Win rate", self.lbl_wr),
                                    ("Realized P/L", self.lbl_pnl)]):
            sl.addWidget(QLabel(t), r, 0)
            sl.addWidget(w, r, 1)
        mid.addWidget(stat_box, 1)
        root.addLayout(mid)

        # positions table
        pos_box = QGroupBox("Bot Positions")
        pl = QVBoxLayout(pos_box)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Ticket", "Type", "Lots", "Entry", "SL", "P/L"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        pl.addWidget(self.table)
        root.addWidget(pos_box, 1)

        # log
        log_box = QGroupBox("Live Log")
        ll = QVBoxLayout(log_box)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        ll.addWidget(self.log)
        root.addWidget(log_box, 1)

        # controls
        ctl = QHBoxLayout()
        self.btn_start = QPushButton("▶  START")
        self.btn_start.setObjectName("start")
        self.btn_stop = QPushButton("■  STOP")
        self.btn_stop.setObjectName("stop")
        self.btn_panic = QPushButton("⚠  CLOSE ALL")
        self.btn_panic.setObjectName("panic")
        self.btn_unlock = QPushButton("Unlock Risk")
        self.btn_stop.setEnabled(False)
        ctl.addWidget(self.btn_start)
        ctl.addWidget(self.btn_stop)
        ctl.addStretch()
        ctl.addWidget(self.btn_unlock)
        ctl.addWidget(self.btn_panic)
        root.addLayout(ctl)

        self.btn_start.clicked.connect(self._start)
        self.btn_stop.clicked.connect(self._stop)
        self.btn_panic.clicked.connect(self._panic)
        self.btn_unlock.clicked.connect(self.engine.unlock_risk)

    def _metric(self, layout, title):
        box = QVBoxLayout()
        t = QLabel(title)
        t.setStyleSheet("color:#5f7185;font-size:10px;font-weight:700;")
        v = QLabel("—")
        v.setObjectName("value")
        box.addWidget(t)
        box.addWidget(v)
        layout.addLayout(box)
        return v

    # ---------- actions ----------
    def _start(self):
        self.engine.start()
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)

    def _stop(self):
        self.engine.stop()
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)

    def _panic(self):
        if QMessageBox.question(self, "Close all",
                                "Close ALL bot positions immediately?") == QMessageBox.Yes:
            self.engine.emergency_close()

    # ---------- updates ----------
    def _on_status(self, s: dict):
        st = s["market_state"]
        self.lbl_state.setText(st)
        self.lbl_state.setObjectName(
            "good" if st.startswith("TRENDING") else
            "bad" if st == "DANGEROUS" else "warn")
        self.lbl_state.setStyleSheet(self.styleSheet())
        self.lbl_session.setText(s["session"])
        self.lbl_spread.setText(f"{s['spread']:.0f} pts")
        self.lbl_atr.setText(f"{s['atr']:.2f} ({s['atr_ratio']:.2f}x)")
        self.lbl_equity.setText(f"{s['equity']:.2f}")
        self.lbl_lock.setText(s["locked"] or "OK")
        self.conf_bar.setValue(int(s.get("confidence", 0)))
        self.lbl_entry_state.setText(s.get("entry_state", "IDLE"))
        f = s.get("factors")
        if f:
            self.lbl_factors.setText(
                "  ".join(f"{k}:{v}" for k, v in f.items()))

        c = s.get("cycle")
        if c:
            self.lbl_cyc_dir.setText(c["direction"])
            self.lbl_cyc_pos.setText(str(c["positions"]))
            self.lbl_cyc_lots.setText(f"{c['lots']:.2f}")
            pnl = c["float_pnl"]
            self.lbl_cyc_pnl.setText(f"{pnl:+.2f}")
            self.lbl_cyc_pnl.setStyleSheet(
                "color:#4cd97b;" if pnl >= 0 else "color:#ff5f6e;")
            self.lbl_cyc_trail.setText(
                "ACTIVE" if c["trailing"] else "waiting 1R")
        else:
            for w in (self.lbl_cyc_dir, self.lbl_cyc_pos, self.lbl_cyc_lots,
                      self.lbl_cyc_pnl, self.lbl_cyc_trail):
                w.setText("—")

        st_ = self.db.stats()
        self.lbl_trades.setText(str(st_["trades"]))
        self.lbl_wr.setText(f"{st_['win_rate']:.0f}%")
        self.lbl_pnl.setText(f"{st_['pnl']:+.2f}")

    def _refresh_positions(self):
        try:
            positions = self.client.bot_positions() if self.client.connected else []
        except Exception:
            positions = []
        self.table.setRowCount(len(positions))
        for r, p in enumerate(positions):
            vals = [str(p.ticket), "BUY" if p.type == 0 else "SELL",
                    f"{p.volume:.2f}", f"{p.price_open:.2f}",
                    f"{p.sl:.2f}", f"{p.profit:+.2f}"]
            for cidx, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignCenter)
                if cidx == 5:
                    item.setForeground(
                        QColor("#4cd97b" if p.profit >= 0 else "#ff5f6e"))
                self.table.setItem(r, cidx, item)

    def _append_log(self, line: str):
        self.log.append(line)

    def closeEvent(self, ev):
        self.engine.stop()
        self.engine.wait(3000)
        ev.accept()
