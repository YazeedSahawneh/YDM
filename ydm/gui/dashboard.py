"""The analytics dashboard: how much came down and when, how fast, what kind of files, from where, and how the
network behaved. Everything is drawn here with QPainter in the theme's colours (read at paint time).

Charts follow one set of rules: one series per chart, in the signal colour (meters are teal, amber is only for
things you press); bars at most 24 px thick with a 4 px rounded end and a square base, 2 px of ground between
neighbours; hairline grid; labels in text colours; every bar has a hover tooltip; the recent-downloads table is
the numbers behind the pictures.
"""
from __future__ import annotations

import math
import time
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from ..config import APP_NAME
from ..utils import human_eta, human_size, human_speed
from . import frame, icons, theme

SPAN_LABELS = (("hour", "Last hour"), ("day", "24 hours"), ("week", "7 days"), ("month", "30 days"))
SPAN_WORDS = {"hour": "in the last hour", "day": "in the last 24 hours", "week": "in the last 7 days",
              "month": "in the last 30 days"}
BAR_MAX = 24.0
GAP = 2.0
UNITS = ("B", "KB", "MB", "GB", "TB")


def _nice_ticks(top: float, count: int = 4) -> tuple[list[float], int]:
    """Round axis steps in the unit that fits the top value: 0 / 250 MB / 500 MB … Returns (ticks, unit index)."""
    unit = 0
    while top >= 1024 and unit < len(UNITS) - 1:
        top /= 1024
        unit += 1
    raw = max(top / count, 1e-9)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    n = max(1, math.ceil(top / step))
    return [i * step * 1024 ** unit for i in range(n + 1)], unit


def _tick_label(v: float, unit: int) -> str:
    x = v / 1024 ** unit
    return f"{x:,.0f} {UNITS[unit]}" if x == int(x) else f"{x:,.1f} {UNITS[unit]}"


def _mark_colors() -> tuple[QColor, QColor]:
    """The signal colour as it reads on this ground (darker in light mode), and its hover step."""
    bar = QColor(theme.INK.get("Downloading") or theme.SIGNAL)
    return bar, (bar.lighter(125) if theme.MODE == "dark" else bar.darker(120))


def _bar_path(r: QRectF, horizontal: bool = False) -> QPainterPath:
    """A bar with a 4 px rounded data end and a square base."""
    rad = min(4.0, (r.height() if horizontal else r.width()) / 2, (r.width() if horizontal else r.height()))
    p = QPainterPath()
    if rad <= 0.5:
        p.addRect(r)
        return p
    if horizontal:                      # grows to the right: round the right end
        p.moveTo(r.left(), r.top())
        p.lineTo(r.right() - rad, r.top())
        p.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
        p.lineTo(r.right(), r.bottom() - rad)
        p.quadTo(r.right(), r.bottom(), r.right() - rad, r.bottom())
        p.lineTo(r.left(), r.bottom())
    else:                               # grows up: round the top
        p.moveTo(r.left(), r.bottom())
        p.lineTo(r.left(), r.top() + rad)
        p.quadTo(r.left(), r.top(), r.left() + rad, r.top())
        p.lineTo(r.right() - rad, r.top())
        p.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
        p.lineTo(r.right(), r.bottom())
    p.closeSubpath()
    return p


class BandwidthChart(QWidget):
    """Bytes per minute / hour / day as columns from one baseline."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.series: list[tuple[float, int]] = []
        self.span = "day"
        self.hover = -1
        self._bars: list[QRectF] = []

    def set_data(self, series: list[tuple[float, int]], span: str) -> None:
        self.series, self.span = series, span
        self.update()

    def _plot(self) -> tuple[QRectF, list[float], int]:
        top = max((b for _t, b in self.series), default=0)
        ticks, unit = _nice_ticks(top or 1024 ** 2)
        fm = QFontMetrics(theme.number_font(8))
        left = max(fm.horizontalAdvance(_tick_label(t, unit)) for t in ticks) + 12
        return QRectF(left, 10, self.width() - left - 8, self.height() - 10 - 26), ticks, unit

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        plot, ticks, unit = self._plot()
        top = ticks[-1] or 1
        grid, muted = QColor(theme.LINE), QColor(theme.MUTED)
        p.setFont(theme.number_font(8))
        fm = p.fontMetrics()
        for t in ticks:                                         # hairline grid, ticks in muted text
            y = plot.bottom() - (t / top) * plot.height()
            p.setPen(grid)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(muted)
            label = _tick_label(t, unit)
            p.drawText(QRectF(0, y - 8, plot.left() - 8, 16), Qt.AlignRight | Qt.AlignVCenter, label)
        n = len(self.series)
        self._bars = []
        if not n:
            return
        slot = plot.width() / n
        width = max(1.0, min(BAR_MAX, slot - GAP))
        bar, lit = _mark_colors()
        for i, (_t, b) in enumerate(self.series):
            x = plot.left() + i * slot + (slot - width) / 2
            h = (b / top) * plot.height()
            r = QRectF(x, plot.bottom() - h, width, h)
            self._bars.append(QRectF(plot.left() + i * slot, plot.top(), slot, plot.height()))
            if b <= 0:
                continue
            p.fillPath(_bar_path(r if h >= 1 else QRectF(x, plot.bottom() - 1, width, 1)), lit if i == self.hover else bar)
        p.setPen(QColor(theme.EDGE or theme.LINE))
        p.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))
        # a few time labels along the bottom, never overlapping
        p.setPen(muted)
        every = max(1, math.ceil(n / max(1, plot.width() / 64)))
        for i in range(0, n, every):
            label = self._time_label(self.series[i][0])
            cx = plot.left() + (i + 0.5) * slot
            w = fm.horizontalAdvance(label)
            if cx - w / 2 < plot.left() - 4 or cx + w / 2 > self.width():
                continue
            p.drawText(QRectF(cx - w / 2 - 2, plot.bottom() + 6, w + 4, 16), Qt.AlignCenter, label)
        if not any(b for _t, b in self.series):
            p.setPen(muted)
            p.setFont(theme.number_font(9.5))
            p.drawText(plot, Qt.AlignCenter, "Nothing downloaded " + SPAN_WORDS[self.span])

    def _time_label(self, t: float) -> str:
        d = datetime.fromtimestamp(t)
        if self.span == "hour":
            return d.strftime("%H:%M")
        if self.span == "day":
            return d.strftime("%H:00")
        if self.span == "week":
            return d.strftime("%a %H:00") if d.hour else d.strftime("%a %d")
        return d.strftime("%d %b")

    def _tip(self, i: int) -> str:
        t, b = self.series[i]
        secs = {"hour": 60, "day": 3600, "week": 3600, "month": 86400}[self.span]
        d0, d1 = datetime.fromtimestamp(t), datetime.fromtimestamp(t + secs)
        when = (d0.strftime("%a %d %b") if self.span == "month"
                else f"{d0.strftime('%a %d %b, %H:%M')}–{d1.strftime('%H:%M')}")
        return f"{when}\n{human_size(b) if b else 'Nothing'}" + (f"  ·  {human_speed(b / secs)} on average" if b else "")

    def mouseMoveEvent(self, e):
        pos = e.position()
        hit = next((i for i, r in enumerate(self._bars) if r.contains(pos)), -1)
        if hit != self.hover:
            self.hover = hit
            self.update()
        if hit >= 0:
            QToolTip.showText(e.globalPosition().toPoint(), self._tip(hit), self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e):
        self.hover = -1
        self.update()


class TypeBars(QWidget):
    """One row per file type: its glyph and name, a bar for its bytes, the bytes and the count at the tip."""
    ROW = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.rows: list[dict] = []
        self.hover = -1

    def set_rows(self, rows: list[dict]) -> None:
        self.rows = rows
        self.setMinimumHeight(max(self.ROW * 2, self.ROW * len(rows) + 4))
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(320, max(self.ROW * 2, self.ROW * len(self.rows) + 4))

    def _geometry(self) -> tuple[float, float]:
        fm = QFontMetrics(self.font())
        name_w = max((fm.horizontalAdvance(r["category"]) for r in self.rows), default=40) + 30
        tip_w = max((QFontMetrics(theme.number_font(8.5)).horizontalAdvance(self._value(r)) for r in self.rows),
                    default=60) + 10
        return name_w, max(40.0, self.width() - name_w - tip_w)

    @staticmethod
    def _value(r: dict) -> str:
        return f"{human_size(r['bytes'])} · {r['count']:,} file{'s' if r['count'] != 1 else ''}"

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.rows:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, "No finished downloads yet")
            return
        name_w, bar_w = self._geometry()
        top = max(r["bytes"] for r in self.rows) or 1
        bar, lit = _mark_colors()
        for i, r in enumerate(self.rows):
            y = i * self.ROW
            mid = y + self.ROW / 2
            p.drawPixmap(0, int(mid - 8), icons.pixmap(icons.CATEGORY_ICONS.get(r["category"], "other"),
                                                       theme.MUTED, 16))
            p.setPen(QColor(theme.TEXT))
            p.setFont(self.font())
            p.drawText(QRectF(24, y, name_w - 28, self.ROW), Qt.AlignVCenter | Qt.AlignLeft, r["category"])
            w = max(2.0, bar_w * r["bytes"] / top)
            p.fillPath(_bar_path(QRectF(name_w, mid - 5, w, 10), horizontal=True), lit if i == self.hover else bar)
            p.setPen(QColor(theme.MUTED))
            p.setFont(theme.number_font(8.5))
            p.drawText(QRectF(name_w + w + 8, y, self.width(), self.ROW), Qt.AlignVCenter | Qt.AlignLeft,
                       self._value(r))

    def mouseMoveEvent(self, e):
        i = int(e.position().y() // self.ROW)
        i = i if 0 <= i < len(self.rows) else -1
        if i != self.hover:
            self.hover = i
            self.update()
        if i >= 0:
            r = self.rows[i]
            whole = sum(x["bytes"] for x in self.rows) or 1
            QToolTip.showText(e.globalPosition().toPoint(),
                              f"{r['category']}: {human_size(r['bytes'])} in {r['count']:,} "
                              f"file{'s' if r['count'] != 1 else ''} ({r['bytes'] * 100 / whole:.0f}% of everything)",
                              self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e):
        self.hover = -1
        self.update()


class Tile(QFrame):
    """A number with a label above it and a line of context under it."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setObjectName("dashTile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(2)
        self.label = QLabel(label)
        self.label.setObjectName("legend")
        self.label.setFont(theme.label_font(7.5))
        self.value = QLabel("—")
        self.value.setObjectName("tileValue")
        self.sub = QLabel("")
        self.sub.setObjectName("muted")
        self.sub.setFont(theme.number_font(8.5))
        for w in (self.label, self.value, self.sub):
            lay.addWidget(w)

    def set(self, value: str, sub: str = "", tip: str = "") -> None:
        if self.value.text() != value:
            self.value.setText(value)
        if self.sub.text() != sub:
            self.sub.setText(sub)
        self.setToolTip(tip)


def _card(title: str, right: QWidget | None = None) -> tuple[QFrame, QVBoxLayout, QLabel]:
    box = QFrame()
    box.setObjectName("dashCard")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 12, 16, 14)
    lay.setSpacing(10)
    head = QHBoxLayout()
    t = QLabel(title)
    t.setObjectName("cardTitle")
    sub = QLabel("")
    sub.setObjectName("muted")
    head.addWidget(t)
    head.addSpacing(8)
    head.addWidget(sub, 1)
    if right is not None:
        head.addWidget(right)
    lay.addLayout(head)
    return box, lay, sub


class Dashboard(frame.Frameless, QWidget):
    """Opened from View → Dashboard (Ctrl+Shift+D) or the toolbar. Updates itself once a second."""

    def __init__(self, main):
        super().__init__(None, Qt.Window)
        self.main, self.manager = main, main.manager
        self.span = "day"
        self._recent_key = None
        self._events_key = None
        self.setWindowTitle(f"Dashboard — {APP_NAME}")
        self.setWindowIcon(theme.app_icon())
        self.setMinimumSize(860, 560)
        self.resize(1180, 860)
        self.titlebar = frame.TitleBar(self, height=32, ground="BG")
        self.install_title_bar(self.titlebar, overlay=True)

        # header: the period and Clear
        title = QLabel("Download analytics")
        title.setObjectName("title")
        self.spans = QButtonGroup(self)
        span_row = QHBoxLayout()
        span_row.setSpacing(0)
        self._span_buttons = []
        for i, (key, label) in enumerate(SPAN_LABELS):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == self.span)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_span(k))
            self.spans.addButton(b)
            span_row.addWidget(b)
            self._span_buttons.append(b)
        clear = QPushButton("Clear history…")
        clear.setObjectName("flat")
        clear.setToolTip("Forget the charts and records (your downloads and files stay)")
        clear.clicked.connect(self._clear)
        head = QHBoxLayout()
        head.addWidget(title)
        head.addStretch(1)
        head.addLayout(span_row)
        head.addSpacing(12)
        head.addWidget(clear)

        # tiles
        self.t_now = Tile("Speed now")
        self.t_today = Tile("Today")
        self.t_week = Tile("Last 7 days")
        self.t_all = Tile("All time")
        self.t_files = Tile("Files finished")
        self.t_avg = Tile("Average speed")
        self.t_peak = Tile("Top speed")
        tiles = self.tiles = QGridLayout()
        tiles.setSpacing(10)

        # bandwidth
        self.chart = BandwidthChart()
        bw, bwl, self.bw_sub = _card("Bandwidth")
        bwl.addWidget(self.chart, 1)

        # by type, sites, network
        self.types = TypeBars()
        ty, tyl, self.ty_sub = _card("By file type")
        tyl.addWidget(self.types)
        tyl.addStretch(1)
        self.sites = QGridLayout()
        self.sites.setHorizontalSpacing(14)
        self.sites.setVerticalSpacing(6)
        self._site_labels: list[tuple[QLabel, QLabel]] = []
        for i in range(7):
            size, host = QLabel(""), QLabel("")
            size.setObjectName("siteSize")
            size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            host.setTextFormat(Qt.PlainText)
            self.sites.addWidget(size, i, 0)
            self.sites.addWidget(host, i, 1)
            self._site_labels.append((size, host))
        self.sites.setColumnStretch(1, 1)
        si, sil, self.si_sub = _card("Top sites")
        sil.addLayout(self.sites)
        sil.addStretch(1)
        self.net_icon = QLabel()
        self.net_state = QLabel("")
        self.net_state.setObjectName("cardTitle")
        self.net_where = QLabel("")
        self.net_where.setObjectName("muted")
        self.net_where.setWordWrap(True)
        self.net_watch = QLabel("")
        self.net_watch.setObjectName("muted")
        self.net_watch.setWordWrap(True)
        self.events = QLabel("")
        self.events.setFont(theme.number_font(8.5))
        self.events.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.events.setWordWrap(True)
        nw, nwl, self.nw_sub = _card("Network")
        state_row = QHBoxLayout()
        state_row.setSpacing(8)
        state_row.addWidget(self.net_icon)
        state_row.addWidget(self.net_state, 1)
        nwl.addLayout(state_row)
        nwl.addWidget(self.net_where)
        nwl.addWidget(self.net_watch)
        nwl.addWidget(self.events, 1)
        mid = self.mid = QGridLayout()
        mid.setSpacing(12)
        self._mid_cards = (ty, si, nw)
        self._tiles_list = (self.t_now, self.t_today, self.t_week, self.t_all, self.t_files, self.t_avg, self.t_peak)
        self._cols = None

        # recent downloads: the numbers behind the charts
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Name", "Type", "Size", "Time", "Average", "Top", "Finished"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(260)
        h = self.table.horizontalHeader()
        for c in range(7):
            self.table.horizontalHeaderItem(c).setTextAlignment(
                int((Qt.AlignRight if c >= 2 else Qt.AlignLeft) | Qt.AlignVCenter))
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 7):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        rc, rcl, self.rc_sub = _card("Recent downloads")
        rcl.addWidget(self.table, 1)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(22, 6, 22, 22)
        bl.setSpacing(12)
        bl.addLayout(head)
        bl.addLayout(tiles)
        bl.addWidget(bw, 3)
        bl.addLayout(mid, 2)
        bl.addWidget(rc, 3)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

        self._reflow()
        self.apply_theme()
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def _reflow(self):
        """Wide: seven tiles in a row, three cards side by side. Narrower: tiles wrap, the type card spans."""
        width = self.width()
        cols = 7 if width >= 1150 else 4 if width >= 760 else 3
        wide = width >= 1150
        if (cols, wide) == self._cols:
            return
        self._cols = (cols, wide)
        for t in self._tiles_list:
            self.tiles.removeWidget(t)
        for i, t in enumerate(self._tiles_list):
            self.tiles.addWidget(t, i // cols, i % cols)
        for c in range(7):
            self.tiles.setColumnStretch(c, 1 if c < cols else 0)
        ty, si, nw = self._mid_cards
        for card in self._mid_cards:
            self.mid.removeWidget(card)
        if wide:
            self.mid.addWidget(ty, 0, 0)
            self.mid.addWidget(si, 0, 1)
            self.mid.addWidget(nw, 0, 2)
            for c, s in enumerate((5, 3, 4)):
                self.mid.setColumnStretch(c, s)
        else:
            self.mid.addWidget(ty, 0, 0, 1, 2)
            self.mid.addWidget(si, 1, 0)
            self.mid.addWidget(nw, 1, 1)
            for c, s in enumerate((1, 1, 0)):
                self.mid.setColumnStretch(c, s)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    # ----------------------------------------------------------------- theme
    def apply_theme(self):
        for i, b in enumerate(self._span_buttons):
            radius = ("border-top-left-radius:0; border-bottom-left-radius:0; margin-left:-1px;" if i else "") + \
                     ("border-top-right-radius:0; border-bottom-right-radius:0;" if i < len(self._span_buttons) - 1
                      else "")
            b.setStyleSheet(f"QPushButton {{ padding: 5px 12px; {radius} }}"
                            f"QPushButton:checked {{ background: {theme.SELECT}; border-color: {theme.ACCENT_INK}; "
                            f"color: {theme.ACCENT_INK}; }}")
        r = max(4, theme.RADIUS)
        self.setStyleSheet(
            f"Dashboard {{ background: {theme.BG}; }}"
            f"QScrollArea, QScrollArea > QWidget > QWidget {{ background: {theme.BG}; }}"
            f"QFrame#dashCard, QFrame#dashTile {{ background: {theme.PANEL}; border: 1px solid {theme.LINE}; "
            f"border-radius: {r}px; }}"
            f"QFrame#dashCard QLabel, QFrame#dashTile QLabel {{ background: transparent; border: none; }}"
            f"QLabel#cardTitle {{ font-weight: 600; }}"
            f"QLabel#tileValue {{ font-family: '{theme.NUMBER_FAMILY}'; font-size: 17pt; font-weight: 600; "
            f"color: {theme.TEXT}; }}"
            f"QLabel#siteSize {{ font-family: '{theme.NUMBER_FAMILY}'; color: {theme.MUTED}; }}")
        self.titlebar.restyle()
        theme.apply_window_chrome(self)
        self.refresh(force=True)

    def showEvent(self, event):
        theme.apply_window_chrome(self)
        super().showEvent(event)

    # ----------------------------------------------------------------- data
    def _set_span(self, span: str):
        self.span = span
        self.refresh()

    def _clear(self):
        if QMessageBox.question(self, APP_NAME, "Forget the download history behind these charts?\n\n"
                                "Your downloads and their files stay where they are.") != QMessageBox.Yes:
            return
        self.manager.stats.clear()
        self.manager.stats.save(force=True)
        self.refresh(force=True)

    def refresh(self, force: bool = False):
        if not self.isVisible() and not force:
            return
        st = self.manager.stats
        now = time.time()
        speed = self.manager.total_speed()
        running = sum(1 for i in self.manager.items() if i.status == "Downloading")
        self.t_now.set(human_speed(speed) or "Idle", f"{running} downloading" if running else "nothing running")
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        self.t_today.set(human_size(st.total_since(midnight)), datetime.now().strftime("%A %d %B"))
        self.t_week.set(human_size(st.total_since(now - 7 * 86400)), "since " +
                        datetime.fromtimestamp(now - 7 * 86400).strftime("%a %d %b"))
        self.t_all.set(human_size(st.total()), f"over {len(st.days):,} day{'s' if len(st.days) != 1 else ''}"
                       if st.days else "no history yet")
        recs = st.recent(100000)
        self.t_files.set(f"{len(recs):,}", f"{sum(1 for r in recs if r.get('finished', 0) >= midnight):,} today")
        sp = st.speeds()
        self.t_avg.set(human_speed(sp["average"]) or "—", f"over {sp['measured']:,} measured download"
                       f"{'s' if sp['measured'] != 1 else ''}" if sp["measured"] else "after the first download",
                       "All the bytes divided by all the time spent downloading")
        fastest = sp["fastest"]
        self.t_peak.set(human_speed(sp["peak"]) or "—",
                        datetime.fromtimestamp(sp["peak_at"]).strftime("%d %b, %H:%M") if sp["peak_at"] else "",
                        f"Fastest download: {fastest['name']} at {human_speed(fastest['avg'])} on average"
                        if fastest else "")

        series = st.series(self.span)
        self.chart.set_data(series, self.span)
        got = sum(b for _t, b in series)
        top = max(series, key=lambda x: x[1], default=(0, 0))
        busiest = (f"  ·  busiest: {self.chart._time_label(top[0])}, {human_size(top[1])}" if top[1] else "")
        self.bw_sub.setText(f"{human_size(got)} {SPAN_WORDS[self.span]}{busiest}")

        rows = st.by_type()
        self.types.set_rows(rows)
        self.ty_sub.setText(f"{sum(r['count'] for r in rows):,} files" if rows else "")
        sites = st.hosts(7)
        for i, (size, host) in enumerate(self._site_labels):
            if i < len(sites):
                h, b, c = sites[i]
                size.setText(human_size(b))
                host.setText(f"{h or '—'}  ·  {c:,} file{'s' if c != 1 else ''}")
            else:
                size.setText("")
                host.setText("Nothing yet" if i == 0 and not sites else "")
            size.setVisible(i < len(sites))
        self.si_sub.setText("by bytes" if sites else "")

        self._network()
        key = (len(recs), recs[0]["id"] if recs else "")
        if force or key != self._recent_key:
            self._recent_key = key
            self._fill_recent(recs[:200])
            self.rc_sub.setText(f"the last {min(200, len(recs)):,}" if recs else "")

    def _network(self):
        st = self.manager.stats
        net = self.manager.network
        watching = self.manager.settings.watch_network and self.manager.net.running
        online = net.online and not self.manager.offline
        self.net_icon.setPixmap(icons.pixmap("network", theme.INK["Completed" if online else "Error"], 18))
        self.net_state.setText("Online" if online else "Offline: downloads wait")
        self.net_where.setText(f"{net.name}  ·  {net.address}" if online and net.name else
                               (net.address if online else "No network connection"))
        self.net_watch.setText("Watching: a dropped network pauses downloads until it's back; another network "
                               "reconnects them at once." if watching else
                               "Not watching the network (Options → Connection).")
        events = st.recent_events(12)
        key = tuple(e["t"] for e in events)
        if key == self._events_key:
            return
        self._events_key = key
        drops = sum(1 for e in st.recent_events(300) if e["kind"] == "offline" and e["t"] > time.time() - 86400)
        self.nw_sub.setText(f"{drops} drop{'s' if drops != 1 else ''} in 24 h" if events else "")
        words = {"offline": "Dropped", "online": "Back", "changed": "Changed"}
        lines = []
        for e in events:
            when = datetime.fromtimestamp(e["t"]).strftime("%d %b %H:%M")
            what = words.get(e["kind"], e["kind"])
            lines.append(f"{when}   {what}" + (f": {e['detail']}" if e["kind"] == "changed" else ""))
        self.events.setText("\n".join(lines) if lines else "No changes seen yet.")

    def _fill_recent(self, recs: list[dict]):
        t = self.table
        t.setUpdatesEnabled(False)
        t.setRowCount(len(recs))
        for row, r in enumerate(recs):
            secs = r.get("seconds", 0)
            vals = [r.get("name") or "—", r.get("category") or "", human_size(r.get("size", 0)),
                    human_eta(secs) if secs >= 1 else ("under 1s" if secs else "—"),
                    human_speed(r.get("avg", 0)) or "—", human_speed(r.get("peak", 0)) or "—",
                    datetime.fromtimestamp(r.get("finished", 0)).strftime("%d %b %Y, %H:%M")]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if col >= 2:
                    it.setTextAlignment(int(Qt.AlignRight | Qt.AlignVCenter))
                    it.setFont(theme.number_font(9))
                if col == 0:
                    it.setToolTip(v)
                t.setItem(row, col, it)
        t.setUpdatesEnabled(True)

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)
