"""
NetCutter - Test Tool
----------------------
A tool to instantly cut (or buffer/queue) and restore internet access
for one or more chosen applications (not your whole PC) with a global
hotkey (keyboard key OR mouse button). Built for testing connection-loss
and anti-lag-switch mechanics in your own game while voice chat and
other background apps keep working normally.

Packet modes:
  - Standard Cut (Buffer OFF): drops packets via Windows Filtering Platform.
  - Packet Buffer (Buffer ON): holds packets in memory via WinDivert while
    active, then flushes/sends all queued packets at once on restore.

4 trigger modes:
  - Hold   : active while the key/button is held down, restored on release
  - Toggle : each press flips the state (active / restored)
  - Timed  : a press activates for X seconds, then restores automatically
  - Cycle  : a press starts a repeating On/Off loop in milliseconds until
             pressed again to stop

Must be run as Administrator (required for WFP / WinDivert and global
keyboard/mouse hooks).
"""

import ctypes
import json
import os
import queue
import sys
import threading
import time

import keyboard
import mouse
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizeGrip,
    QVBoxLayout,
    QWidget,
)

import network_control as net
import process_utils

# Extended window style constants (Windows) used to stop the overlay
# from ever taking keyboard/OS focus - see Overlay._prevent_activation.
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

MIN_PRESS_INTERVAL = 0.15
TIMER_TICK_MS = 100

CONFIG_DIR = os.path.join(
    os.getenv("APPDATA") or os.path.expanduser("~"), "NetCutter"
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

MOUSE_NAMES = {
    "right": "RIGHT CLICK",
    "middle": "MIDDLE CLICK",
    "x": "MOUSE 4",
    "x2": "MOUSE 5",
}

MOUSE_VKS = {
    "right": 0x02,
    "middle": 0x04,
    "x": 0x05,
    "x2": 0x06,
}
VK_TO_MOUSE = {vk: btn for btn, vk in MOUSE_VKS.items()}

MODE_INFO = {
    "hold": ("Hold", "Active while held, restores on release"),
    "toggle": ("Toggle", "Each press flips active / restored"),
    "timed": ("Timed", "Active for X seconds, then auto-restores"),
    "cycle": ("Cycle", "Loops On/Off until pressed again"),
}

_MODIFIER_VKS = {
    "shift": (0x10, 0xA0, 0xA1),
    "left shift": (0xA0,),
    "right shift": (0xA1,),
    "ctrl": (0x11, 0xA2, 0xA3),
    "left ctrl": (0xA2,),
    "right ctrl": (0xA3,),
    "alt": (0x12, 0xA4, 0xA5),
    "left alt": (0xA4,),
    "right alt": (0xA5,),
    "alt gr": (0xA5,),
}

_CAPTURE_KB_VKS = tuple(
    vk
    for vk in range(0x08, 0xFF)
    if vk not in (0x0A, 0x0B, 0x0E, 0x0F, 0x10, 0x11, 0x12, 0x5E, 0xE7)
    and not (0x3A <= vk <= 0x40)
    and not (0x88 <= vk <= 0x8F)
    and not (0x92 <= vk <= 0x9F)
    and not (0xB8 <= vk <= 0xB9)
    and not (0xC1 <= vk <= 0xDA)
)

APP_QSS = """
QWidget {
    color: #f4f4f5;
    font-family: "Segoe UI Variable", "Segoe UI", sans-serif;
    font-size: 13px;
}

QFrame#RootFrame {
    background-color: #09090b;
    border: 1px solid #24242c;
    border-radius: 12px;
}

QFrame#TitleBar {
    background-color: #09090b;
    border-top-left-radius: 12px;
    border-top-right-radius: 12px;
    border-bottom: 1px solid #1c1c23;
}

QLabel#TitleText {
    color: #f4f4f5;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 1.5px;
}

QLabel#StatusPill {
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.7px;
    padding: 2px 9px;
    border-radius: 5px;
}
QLabel#StatusPill[state="connected"] {
    color: #22c55e;
    background-color: rgba(34, 197, 94, 0.12);
    border: 1px solid rgba(34, 197, 94, 0.28);
}
QLabel#StatusPill[state="cut"] {
    color: #ef4444;
    background-color: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.35);
}
QLabel#StatusPill[state="buffer"] {
    color: #f59e0b;
    background-color: rgba(245, 158, 11, 0.15);
    border: 1px solid rgba(245, 158, 11, 0.38);
}

QPushButton#WinBtn, QPushButton#WinCloseBtn {
    background: transparent;
    border: none;
    color: #8e8e99;
    font-size: 14px;
    font-weight: 500;
    border-radius: 6px;
    padding: 0px;
}
QPushButton#WinBtn:hover {
    background-color: #1c1c23;
    color: #f4f4f5;
}
QPushButton#WinCloseBtn:hover {
    background-color: #dc2626;
    color: #ffffff;
}

QFrame#Card {
    background-color: #111115;
    border: 1px solid #1f1f27;
    border-radius: 10px;
}

QLabel#SectionTitle {
    color: #7c7c87;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1.1px;
}

QLabel#CardHeadline {
    color: #f4f4f5;
    font-size: 13px;
    font-weight: 600;
}

QLabel#MutedText {
    color: #82828e;
    font-size: 12px;
}

QLabel#TargetSummary[empty="true"] {
    color: #ef4444;
    font-size: 12px;
}
QLabel#TargetSummary[empty="false"] {
    color: #22c55e;
    font-size: 12px;
}

QLineEdit {
    background-color: #09090b;
    border: 1px solid #25252e;
    border-radius: 7px;
    padding: 7px 10px;
    color: #f4f4f5;
    font-size: 13px;
    selection-background-color: #3f3f46;
}
QLineEdit:focus {
    border: 1px solid #52525e;
}
QLineEdit#NumInput {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 13px;
    padding: 5px 9px;
}

QPushButton#GhostBtn {
    background-color: #18181f;
    border: 1px solid #272732;
    border-radius: 6px;
    color: #d4d4d8;
    font-size: 12px;
    font-weight: 500;
    padding: 5px 12px;
}
QPushButton#GhostBtn:hover {
    background-color: #22222b;
    border-color: #383846;
    color: #ffffff;
}
QPushButton#GhostBtn:pressed {
    background-color: #141419;
}

QPushButton#TogglePill {
    background-color: #18181f;
    border: 1px solid #2a2a35;
    border-radius: 7px;
    color: #9ca3af;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.6px;
    padding: 6px 14px;
    min-width: 64px;
}
QPushButton#TogglePill:hover {
    background-color: #202029;
    border-color: #3a3a48;
    color: #e4e4e7;
}
QPushButton#TogglePill:checked {
    background-color: rgba(34, 197, 94, 0.16);
    border: 1px solid #22c55e;
    color: #4ade80;
}
QPushButton#TogglePill:checked:hover {
    background-color: rgba(34, 197, 94, 0.24);
}

QPushButton#ModeBtn {
    background-color: #09090b;
    border: 1px solid #23232c;
    border-radius: 7px;
    color: #a1a1aa;
    font-size: 12px;
    font-weight: 600;
    padding: 8px 6px;
}
QPushButton#ModeBtn:hover {
    background-color: #17171d;
    color: #e4e4e7;
}
QPushButton#ModeBtn:checked {
    background-color: #f4f4f5;
    border-color: #f4f4f5;
    color: #09090b;
}

QLabel#Keycap {
    background-color: #09090b;
    border: 1px solid #2d2d38;
    border-bottom: 2px solid #2d2d38;
    border-radius: 7px;
    color: #f4f4f5;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 13px;
    font-weight: 700;
    padding: 5px 14px;
}

QPushButton#PrimaryBtn {
    background-color: #1d1d26;
    border: 1px solid #2f2f3c;
    border-radius: 7px;
    color: #f4f4f5;
    font-size: 12px;
    font-weight: 600;
    padding: 7px 16px;
}
QPushButton#PrimaryBtn:hover {
    background-color: #272733;
    border-color: #424252;
}
QPushButton#PrimaryBtn[capturing="true"] {
    background-color: rgba(239, 68, 68, 0.16);
    border-color: #ef4444;
    color: #fca5a5;
}

QListWidget#AppList {
    background-color: #09090b;
    border: 1px solid #202028;
    border-radius: 7px;
    outline: none;
    padding: 4px;
}
QListWidget#AppList::item {
    padding: 5px 8px;
    border-radius: 5px;
    color: #d4d4d8;
    min-height: 24px;
}
QListWidget#AppList::item:hover {
    background-color: #16161d;
}
QListWidget#AppList::item:selected {
    background-color: transparent;
    color: #f4f4f5;
}
QListWidget#AppList::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #3f3f4c;
    background-color: #111115;
    margin-right: 8px;
}
QListWidget#AppList::indicator:hover {
    border-color: #71717a;
}
QListWidget#AppList::indicator:checked {
    background-color: #22c55e;
    border-color: #22c55e;
}

QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 3px 0px 3px 0px;
}
QScrollBar::handle:vertical {
    background: #292933;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #3f3f4e;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QLabel#AdminWarn {
    color: #fca5a5;
    background-color: rgba(239, 68, 68, 0.10);
    border: 1px solid rgba(239, 68, 68, 0.28);
    border-radius: 7px;
    font-size: 12px;
    padding: 7px 10px;
}

QMessageBox {
    background-color: #111115;
}
QMessageBox QLabel {
    color: #e4e4e7;
}
QMessageBox QPushButton {
    background-color: #1d1d26;
    border: 1px solid #2f2f3c;
    border-radius: 6px;
    color: #f4f4f5;
    padding: 5px 16px;
    min-width: 70px;
}
QMessageBox QPushButton:hover {
    background-color: #272733;
}
"""

OVERLAY_QSS = """
QFrame#OverlayPill {
    background-color: rgba(9, 9, 11, 238);
    border: 1px solid #282832;
    border-radius: 9px;
}
QFrame#OverlayPill[state="cut"] {
    border: 1px solid rgba(239, 68, 68, 0.65);
}
QFrame#OverlayPill[state="buffer"] {
    border: 1px solid rgba(245, 158, 11, 0.70);
}
QLabel#OverlayDot {
    border-radius: 4px;
    background-color: #22c55e;
}
QLabel#OverlayDot[state="cut"] {
    background-color: #ef4444;
}
QLabel#OverlayDot[state="buffer"] {
    background-color: #f59e0b;
}
QLabel#OverlayState {
    color: #22c55e;
    font-family: "Segoe UI Variable", "Segoe UI", sans-serif;
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.6px;
}
QLabel#OverlayState[state="cut"] {
    color: #ef4444;
}
QLabel#OverlayState[state="buffer"] {
    color: #f59e0b;
}
QLabel#OverlaySep {
    color: #2e2e3a;
    font-size: 13px;
}
QLabel#OverlayTimer {
    color: #7c7c87;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 13px;
    font-weight: 600;
}
QLabel#OverlayTimer[active="true"] {
    color: #f4f4f5;
}
"""


def _official_vk_maps():
    vk_to_name = {0x20: "space", 0x0D: "enter", 0x1B: "esc"}
    name_to_vk = {"space": 0x20, "enter": 0x0D, "esc": 0x1B, "escape": 0x1B}
    try:
        from keyboard import _winkeyboard

        for vk, info in _winkeyboard.official_virtual_keys.items():
            nm = info[0] if isinstance(info, tuple) else info
            if isinstance(nm, str):
                low = nm.lower()
                vk_to_name.setdefault(vk, low)
                name_to_vk.setdefault(low, vk)
    except Exception:
        pass
    name_to_vk.setdefault("left alt", 0xA4)
    name_to_vk.setdefault("right alt", 0xA5)
    vk_to_name[0xA4] = "left alt"
    vk_to_name[0xA5] = "right alt"
    return vk_to_name, name_to_vk


_VK_TO_NAME, _NAME_TO_VK = _official_vk_maps()


def _vk_to_key_name(vk: int) -> str:
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        if vk == 0x49 and (ctypes.windll.user32.VkKeyScanW(ord("ı")) & 0xFF) == 0x49:
            return "ı"
        return chr(vk).lower()
    ch = ctypes.windll.user32.MapVirtualKeyW(vk, 2) & 0xFFFF
    if ch == 0x0130:
        return "i"
    if ch > 32 and not (ch & 0x8000):
        return chr(ch).lower()
    return _VK_TO_NAME.get(vk, f"vk_{vk}")


def _resolve_keyboard_hotkey(hk: dict):
    """Returns (normalized_name, tuple_of_vks, frozenset_of_scan_codes)."""
    user32 = ctypes.windll.user32
    raw = str(hk.get("value") or "")
    norm = raw.strip().lower()
    if raw == "İ":
        norm = "i"

    vks = []
    saved_vk = hk.get("vk")
    if isinstance(saved_vk, int) and 0 < saved_vk < 256:
        vks.append(saved_vk)

    if norm in _MODIFIER_VKS:
        for v in _MODIFIER_VKS[norm]:
            if v not in vks:
                vks.append(v)
    elif norm.startswith("vk_") and norm[3:].isdigit():
        v = int(norm[3:])
        if v not in vks:
            vks.append(v)
    else:
        if len(raw) == 1:
            for ch in (raw, norm, raw.upper()):
                if len(ch) == 1:
                    res = user32.VkKeyScanW(ord(ch))
                    if res != -1 and (res & 0xFF) and (res & 0xFF) not in vks:
                        vks.append(res & 0xFF)
            if not vks and ("a" <= norm <= "z" or "0" <= norm <= "9"):
                vks.append(ord(norm.upper()))
        if norm in _NAME_TO_VK and _NAME_TO_VK[norm] not in vks:
            vks.append(_NAME_TO_VK[norm])

    scans = set()
    saved_sc = hk.get("scan_code")
    if isinstance(saved_sc, int) and saved_sc > 0:
        scans.add(saved_sc)
    for vk in vks:
        sc = user32.MapVirtualKeyW(vk, 0)
        if sc > 0:
            scans.add(sc)
    if not scans and norm:
        try:
            scans.update(
                c
                for c in keyboard.key_to_scan_codes(norm, error_if_missing=False)
                if c > 0
            )
        except Exception:
            pass

    return norm, tuple(vks), frozenset(scans)


def _repolish(widget: QWidget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class _ProcessList(QListWidget):
    """QListWidget where clicking anywhere on a row toggles its checkbox."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if (
                item is not None
                and (item.flags() & Qt.ItemIsUserCheckable)
                and pos.x() > 30
            ):
                new_state = (
                    Qt.Unchecked
                    if item.checkState() == Qt.Checked
                    else Qt.Checked
                )
                item.setCheckState(new_state)
                event.accept()
                return
        super().mousePressEvent(event)


class TitleBar(QFrame):
    """Custom frameless title bar with live status pill, drag, minimize and close."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("TitleBar")
        self.setFixedHeight(44)
        self._drag_offset: QPoint | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 8, 0)
        layout.setSpacing(10)

        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        self.dot.setStyleSheet("background-color: #22c55e; border-radius: 4px;")
        layout.addWidget(self.dot)

        title = QLabel("NETCUTTER")
        title.setObjectName("TitleText")
        layout.addWidget(title)

        self.status_pill = QLabel("CONNECTED")
        self.status_pill.setObjectName("StatusPill")
        self.status_pill.setProperty("state", "connected")
        self.status_pill.setFixedHeight(22)
        layout.addWidget(self.status_pill, 0, Qt.AlignVCenter)

        layout.addStretch(1)

        min_btn = QPushButton("—")
        min_btn.setObjectName("WinBtn")
        min_btn.setFixedSize(32, 28)
        min_btn.setCursor(Qt.PointingHandCursor)
        min_btn.setToolTip("Minimize")
        min_btn.clicked.connect(parent.showMinimized)
        layout.addWidget(min_btn)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("WinCloseBtn")
        close_btn.setFixedSize(32, 28)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setToolTip("Close")
        close_btn.clicked.connect(parent.close)
        layout.addWidget(close_btn)

    def set_status(self, connected: bool, buffering: bool = False):
        if connected:
            self.dot.setStyleSheet("background-color: #22c55e; border-radius: 4px;")
            self.status_pill.setText("CONNECTED")
            self.status_pill.setProperty("state", "connected")
        elif buffering:
            self.dot.setStyleSheet("background-color: #f59e0b; border-radius: 4px;")
            self.status_pill.setText("HOLDING PKTS")
            self.status_pill.setProperty("state", "buffer")
        else:
            self.dot.setStyleSheet("background-color: #ef4444; border-radius: 4px;")
            self.status_pill.setText("CUT")
            self.status_pill.setProperty("state", "cut")
        _repolish(self.status_pill)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint()
                - self.window().frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.window().move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class Overlay(QWidget):
    """Always-on-top, draggable, non-focus-stealing status badge."""

    def __init__(self):
        super().__init__(
            None,
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(OVERLAY_QSS)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(2, 2, 2, 2)

        self._pill = QFrame()
        self._pill.setObjectName("OverlayPill")
        self._pill.setProperty("state", "off")
        outer.addWidget(self._pill)

        row = QHBoxLayout(self._pill)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)

        self._dot = QLabel()
        self._dot.setObjectName("OverlayDot")
        self._dot.setFixedSize(8, 8)
        self._dot.setProperty("state", "off")
        row.addWidget(self._dot)

        self._state_lbl = QLabel("CUT: OFF")
        self._state_lbl.setObjectName("OverlayState")
        self._state_lbl.setProperty("state", "off")
        row.addWidget(self._state_lbl)

        sep = QLabel("|")
        sep.setObjectName("OverlaySep")
        row.addWidget(sep)

        self._timer_lbl = QLabel("0.0s")
        self._timer_lbl.setObjectName("OverlayTimer")
        self._timer_lbl.setProperty("active", False)
        self._timer_lbl.setMinimumWidth(44)
        row.addWidget(self._timer_lbl)

        self._drag_offset: QPoint | None = None
        self._start_time = 0.0
        self._buffering = False
        self._is_active = False
        self._timer = QTimer(self)
        self._timer.setInterval(TIMER_TICK_MS)
        self._timer.timeout.connect(self._on_tick)

        self.move(40, 40)
        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        self._prevent_activation()

    def _prevent_activation(self):
        try:
            hwnd = int(self.winId())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            )
        except Exception:
            pass

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def _start_timer(self):
        self._start_time = time.monotonic()
        self._timer_lbl.setText("0.0s")
        self._timer_lbl.setProperty("active", True)
        _repolish(self._timer_lbl)
        self._timer.start()

    def _stop_timer(self):
        self._timer.stop()
        self._timer_lbl.setProperty("active", False)
        _repolish(self._timer_lbl)

    def _on_tick(self):
        elapsed = time.monotonic() - self._start_time
        self._timer_lbl.setText(f"{elapsed:.1f}s")
        if self._is_active and self._buffering:
            cnt = net.buffered_count()
            txt = f"HOLD: {cnt} pkts"
            if self._state_lbl.text() != txt:
                self._state_lbl.setText(txt)
                self.adjustSize()

    def set_status(self, connected: bool, buffering: bool = False):
        self._buffering = buffering
        self._is_active = not connected
        if connected:
            state = "off"
            label = "HOLD: OFF" if buffering else "CUT: OFF"
        elif buffering:
            state = "buffer"
            label = f"HOLD: {net.buffered_count()} pkts"
        else:
            state = "cut"
            label = "CUT: ON"

        self._pill.setProperty("state", state)
        self._dot.setProperty("state", state)
        self._state_lbl.setProperty("state", state)
        self._state_lbl.setText(label)
        for w in (self._pill, self._dot, self._state_lbl):
            _repolish(w)

        if not connected:
            self._start_timer()
        else:
            self._stop_timer()
        self.adjustSize()


class App(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinimizeButtonHint,
        )
        self.setWindowTitle("NetCutter")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(500, 720)
        self.setMinimumSize(440, 610)

        self._mode_val = "toggle"
        self.buffer_packets = False
        self.hotkey = {"type": "keyboard", "value": "f8"}
        self._duration_str = "5.0"
        self._cycle_on_str = "3000"
        self._cycle_off_str = "2000"

        self.is_cut = False
        self.capturing = False
        self._key_held = False
        self._last_press_time = 0.0
        self._press_lock = threading.Lock()
        self._ignore_until_release = False
        self._stop_poller = False
        self._hk_name = ""
        self._hk_vks = ()
        self._hk_scan_codes = frozenset()
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._closed = False

        # Cycle mode state
        self._cycle_running = False
        self._cycle_thread = None
        self._cycle_stop_event = threading.Event()

        # path -> display name, and selected paths (multi-select)
        self._app_map: dict[str, str] = {}
        self.selected_paths: set[str] = set()
        self._rendering_list = False

        self._load_config()
        self._build_ui()

        self.overlay = Overlay()
        self.overlay.set_status(True, self.buffer_packets)
        self.overlay.show()

        self._register_hotkey()
        threading.Thread(target=self._poll_hotkey_loop, daemon=True).start()

        self._queue_timer = QTimer(self)
        self._queue_timer.setInterval(30)
        self._queue_timer.timeout.connect(self._drain_ui_queue)
        self._queue_timer.start()

        self._refresh_app_list()

    def _drain_ui_queue(self):
        if self._stop_poller:
            return
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

    # ---------------- Saved settings ----------------
    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return

        hk = data.get("hotkey")
        if (
            isinstance(hk, dict)
            and hk.get("type") in ("keyboard", "mouse")
            and hk.get("value")
            and not (hk.get("type") == "mouse" and hk.get("value") == "left")
        ):
            self.hotkey = {
                k: hk[k] for k in ("type", "value", "vk", "scan_code") if k in hk
            }

        mode = data.get("mode")
        if mode in MODE_INFO:
            self._mode_val = mode

        if isinstance(data.get("buffer_packets"), bool):
            self.buffer_packets = data["buffer_packets"]

        if "duration_s" in data:
            self._duration_str = str(data["duration_s"])
        if "cycle_on_ms" in data:
            self._cycle_on_str = str(data["cycle_on_ms"])
        if "cycle_off_ms" in data:
            self._cycle_off_str = str(data["cycle_off_ms"])

    def _save_config(self):
        data = {
            "hotkey": self.hotkey,
            "mode": self._mode_val,
            "buffer_packets": self.buffer_packets,
            "duration_s": self._duration_str,
            "cycle_on_ms": self._cycle_on_str,
            "cycle_off_ms": self._cycle_off_str,
        }
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    # ---------------- UI ----------------
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._root = QFrame()
        self._root.setObjectName("RootFrame")
        outer.addWidget(self._root)

        root_layout = QVBoxLayout(self._root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Custom title bar
        self.title_bar = TitleBar(self)
        root_layout.addWidget(self.title_bar)

        # Main body
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 14, 16, 8)
        body_layout.setSpacing(12)
        root_layout.addWidget(body, 1)

        # ---- Card 1: Target Apps ----
        app_card = QFrame()
        app_card.setObjectName("Card")
        app_layout = QVBoxLayout(app_card)
        app_layout.setContentsMargins(14, 13, 14, 13)
        app_layout.setSpacing(10)

        app_hdr = QHBoxLayout()
        app_hdr.setSpacing(8)
        lbl = QLabel("TARGET APPLICATIONS")
        lbl.setObjectName("SectionTitle")
        app_hdr.addWidget(lbl)
        app_hdr.addStretch(1)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("GhostBtn")
        refresh_btn.setCursor(Qt.PointingHandCursor)
        refresh_btn.clicked.connect(self._refresh_app_list)
        app_hdr.addWidget(refresh_btn)

        browse_btn = QPushButton("Browse .exe")
        browse_btn.setObjectName("GhostBtn")
        browse_btn.setCursor(Qt.PointingHandCursor)
        browse_btn.clicked.connect(self._browse_app)
        app_hdr.addWidget(browse_btn)
        app_layout.addLayout(app_hdr)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search running applications...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._render_app_list)
        app_layout.addWidget(self.search_input)

        self.app_list = _ProcessList()
        self.app_list.setObjectName("AppList")
        self.app_list.setMinimumHeight(120)
        self.app_list.setSpacing(2)
        self.app_list.itemChanged.connect(self._on_item_changed)
        app_layout.addWidget(self.app_list, 1)

        self.target_summary = QLabel("No application selected")
        self.target_summary.setObjectName("TargetSummary")
        self.target_summary.setProperty("empty", True)
        self.target_summary.setWordWrap(False)
        app_layout.addWidget(self.target_summary)

        body_layout.addWidget(app_card, 1)

        # ---- Card 2: Packet Buffer (Queue & Flush) Toggle ----
        buf_card = QFrame()
        buf_card.setObjectName("Card")
        buf_layout = QHBoxLayout(buf_card)
        buf_layout.setContentsMargins(14, 12, 14, 12)
        buf_layout.setSpacing(12)

        buf_text_col = QVBoxLayout()
        buf_text_col.setSpacing(3)
        buf_title = QLabel("Packet Buffer (Queue & Send)")
        buf_title.setObjectName("CardHeadline")
        buf_text_col.addWidget(buf_title)

        self.buf_desc = QLabel()
        self.buf_desc.setObjectName("MutedText")
        buf_text_col.addWidget(self.buf_desc)
        buf_layout.addLayout(buf_text_col, 1)

        self.buf_toggle_btn = QPushButton()
        self.buf_toggle_btn.setObjectName("TogglePill")
        self.buf_toggle_btn.setCheckable(True)
        self.buf_toggle_btn.setChecked(self.buffer_packets)
        self.buf_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.buf_toggle_btn.clicked.connect(self._on_buffer_toggled)
        buf_layout.addWidget(self.buf_toggle_btn, 0, Qt.AlignVCenter)

        body_layout.addWidget(buf_card)

        # ---- Card 3: Mode & Contextual Timing ----
        mode_card = QFrame()
        mode_card.setObjectName("Card")
        mode_layout = QVBoxLayout(mode_card)
        mode_layout.setContentsMargins(14, 13, 14, 13)
        mode_layout.setSpacing(10)

        mode_hdr = QHBoxLayout()
        m_lbl = QLabel("TRIGGER MODE")
        m_lbl.setObjectName("SectionTitle")
        mode_hdr.addWidget(m_lbl)
        mode_hdr.addStretch(1)
        self.mode_desc = QLabel(MODE_INFO[self._mode_val][1])
        self.mode_desc.setObjectName("MutedText")
        mode_hdr.addWidget(self.mode_desc)
        mode_layout.addLayout(mode_hdr)

        seg_row = QHBoxLayout()
        seg_row.setSpacing(7)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str, QPushButton] = {}
        for key, (title, _desc) in MODE_INFO.items():
            btn = QPushButton(title)
            btn.setObjectName("ModeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            if key == self._mode_val:
                btn.setChecked(True)
            btn.clicked.connect(lambda _checked, m=key: self._on_mode_selected(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[key] = btn
            seg_row.addWidget(btn, 1)
        mode_layout.addLayout(seg_row)

        # Timed input row (only shown in Timed mode)
        self.timed_row = QWidget()
        timed_l = QHBoxLayout(self.timed_row)
        timed_l.setContentsMargins(0, 2, 0, 0)
        timed_l.setSpacing(8)
        t_lbl = QLabel("Duration")
        t_lbl.setObjectName("MutedText")
        timed_l.addWidget(t_lbl)
        self.duration_input = QLineEdit(self._duration_str)
        self.duration_input.setObjectName("NumInput")
        self.duration_input.setFixedWidth(90)
        self.duration_input.textChanged.connect(self._on_timing_changed)
        self.duration_input.editingFinished.connect(self._on_timing_committed)
        timed_l.addWidget(self.duration_input)
        sec_lbl = QLabel("seconds")
        sec_lbl.setObjectName("MutedText")
        timed_l.addWidget(sec_lbl)
        timed_l.addStretch(1)
        mode_layout.addWidget(self.timed_row)

        # Cycle inputs row (only shown in Cycle mode)
        self.cycle_row = QWidget()
        cycle_l = QHBoxLayout(self.cycle_row)
        cycle_l.setContentsMargins(0, 2, 0, 0)
        cycle_l.setSpacing(8)
        on_lbl = QLabel("On")
        on_lbl.setObjectName("MutedText")
        cycle_l.addWidget(on_lbl)
        self.cycle_on_input = QLineEdit(self._cycle_on_str)
        self.cycle_on_input.setObjectName("NumInput")
        self.cycle_on_input.setFixedWidth(84)
        self.cycle_on_input.textChanged.connect(self._on_timing_changed)
        self.cycle_on_input.editingFinished.connect(self._on_timing_committed)
        cycle_l.addWidget(self.cycle_on_input)
        ms1 = QLabel("ms")
        ms1.setObjectName("MutedText")
        cycle_l.addWidget(ms1)

        cycle_l.addSpacing(12)
        off_lbl = QLabel("Off")
        off_lbl.setObjectName("MutedText")
        cycle_l.addWidget(off_lbl)
        self.cycle_off_input = QLineEdit(self._cycle_off_str)
        self.cycle_off_input.setObjectName("NumInput")
        self.cycle_off_input.setFixedWidth(84)
        self.cycle_off_input.textChanged.connect(self._on_timing_changed)
        self.cycle_off_input.editingFinished.connect(self._on_timing_committed)
        cycle_l.addWidget(self.cycle_off_input)
        ms2 = QLabel("ms")
        ms2.setObjectName("MutedText")
        cycle_l.addWidget(ms2)
        cycle_l.addStretch(1)
        mode_layout.addWidget(self.cycle_row)

        body_layout.addWidget(mode_card)

        # ---- Card 4: Hotkey ----
        hk_card = QFrame()
        hk_card.setObjectName("Card")
        hk_layout = QHBoxLayout(hk_card)
        hk_layout.setContentsMargins(14, 11, 14, 11)
        hk_layout.setSpacing(12)

        hk_lbl = QLabel("HOTKEY")
        hk_lbl.setObjectName("SectionTitle")
        hk_layout.addWidget(hk_lbl)

        self.hotkey_badge = QLabel(self._hotkey_display_text())
        self.hotkey_badge.setObjectName("Keycap")
        hk_layout.addWidget(self.hotkey_badge)

        hk_layout.addStretch(1)

        self.hotkey_btn = QPushButton("Change Hotkey")
        self.hotkey_btn.setObjectName("PrimaryBtn")
        self.hotkey_btn.setProperty("capturing", False)
        self.hotkey_btn.setCursor(Qt.PointingHandCursor)
        self.hotkey_btn.clicked.connect(self._capture_hotkey)
        hk_layout.addWidget(self.hotkey_btn)

        body_layout.addWidget(hk_card)

        # Admin warning (shown only when not elevated)
        if not net.is_admin():
            warn = QLabel(
                "Not running as Administrator — firewall, packet buffer & hotkeys may fail."
            )
            warn.setObjectName("AdminWarn")
            warn.setWordWrap(True)
            body_layout.addWidget(warn)

        # Bottom-right resize grip for the frameless window
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 3, 3)
        grip_row.addStretch(1)
        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        grip_row.addWidget(grip)
        root_layout.addLayout(grip_row)

        self._sync_buffer_ui()
        self._update_mode_visibility()
        self._root.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress:
            focused = QApplication.focusWidget()
            if isinstance(focused, QLineEdit):
                focused.clearFocus()
        return super().eventFilter(obj, event)

    def _sync_buffer_ui(self):
        self.buf_toggle_btn.setChecked(self.buffer_packets)
        self.buf_toggle_btn.setText("ON" if self.buffer_packets else "OFF")
        if self.buffer_packets:
            self.buf_desc.setText(
                "Holds packets in memory and sends all on release"
            )
        else:
            self.buf_desc.setText(
                "Standard cut — drops packets while active"
            )

    def _on_buffer_toggled(self, checked: bool):
        if self._cycle_running:
            self._stop_cycle()
        if self.is_cut:
            self._restore()
        self.buffer_packets = bool(checked)
        self._sync_buffer_ui()
        self.title_bar.set_status(not self.is_cut, self.buffer_packets)
        if hasattr(self, "overlay"):
            self.overlay.set_status(not self.is_cut, self.buffer_packets)
        self._save_config()

    def _update_mode_visibility(self):
        self.timed_row.setVisible(self._mode_val == "timed")
        self.cycle_row.setVisible(self._mode_val == "cycle")
        self.mode_desc.setText(MODE_INFO[self._mode_val][1])

    def _on_timing_changed(self):
        self._duration_str = self.duration_input.text()
        self._cycle_on_str = self.cycle_on_input.text()
        self._cycle_off_str = self.cycle_off_input.text()

    def _on_timing_committed(self):
        self._on_timing_changed()
        self._save_config()

    # ---------------- Target application(s) ----------------
    def _refresh_app_list(self):
        running = process_utils.list_running_apps()
        combined = {path: name for name, path in running}
        for path, name in self._app_map.items():
            combined.setdefault(path, name)
        self._app_map = combined
        self._render_app_list()

    def _render_app_list(self):
        query = self.search_input.text().strip().lower()
        self._rendering_list = True
        self.app_list.clear()

        items = sorted(self._app_map.items(), key=lambda kv: kv[1].lower())
        if query:
            items = [(path, name) for path, name in items if query in name.lower()]

        if not items:
            empty = QListWidgetItem(
                "No matching apps" if query else "No running apps found"
            )
            empty.setFlags(Qt.NoItemFlags)
            empty.setForeground(QColor("#7c7c87"))
            self.app_list.addItem(empty)
        else:
            for path, name in items:
                item = QListWidgetItem(name)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.Checked if path in self.selected_paths else Qt.Unchecked
                )
                item.setData(Qt.UserRole, path)
                item.setToolTip(path)
                self.app_list.addItem(item)

        self._rendering_list = False
        self._update_target_summary()

    def _on_item_changed(self, item: QListWidgetItem):
        if self._rendering_list:
            return
        path = item.data(Qt.UserRole)
        if not path:
            return
        if item.checkState() == Qt.Checked:
            self.selected_paths.add(path)
        else:
            self.selected_paths.discard(path)
        self._update_target_summary()

    def _browse_app(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select target application",
            "",
            "Executable files (*.exe);;All files (*.*)",
        )
        if not path:
            return
        path = os.path.normpath(path)
        name = os.path.basename(path)
        self._app_map[path] = name
        self.selected_paths.add(path)
        self._render_app_list()

    def _update_target_summary(self):
        if self.selected_paths:
            names = sorted(
                self._app_map.get(p, os.path.basename(p)) for p in self.selected_paths
            )
            full = f"Selected ({len(names)}): " + ", ".join(names)
            elided = self.target_summary.fontMetrics().elidedText(
                full, Qt.ElideRight, max(260, self.width() - 64)
            )
            self.target_summary.setText(elided)
            self.target_summary.setToolTip(full)
            self.target_summary.setProperty("empty", False)
        else:
            self.target_summary.setText("No application selected")
            self.target_summary.setToolTip("")
            self.target_summary.setProperty("empty", True)
        _repolish(self.target_summary)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "target_summary"):
            self._update_target_summary()

    def _update_hotkey_label(self):
        self.hotkey_badge.setText(self._hotkey_display_text())

    def _hotkey_display_text(self):
        if self.hotkey["type"] == "keyboard":
            return self.hotkey["value"].upper()
        return MOUSE_NAMES.get(self.hotkey["value"], self.hotkey["value"].upper())

    def _on_mode_selected(self, mode: str):
        if mode == self._mode_val:
            return
        self._mode_val = mode
        if mode in self._mode_buttons:
            self._mode_buttons[mode].setChecked(True)
        if mode != "cycle" and self._cycle_running:
            self._stop_cycle()
        self._update_mode_visibility()
        self._register_hotkey()
        self._save_config()

    # ---------------- Hotkey capture (keyboard + mouse) ----------------
    def _capture_hotkey(self):
        if self.capturing:
            return
        self.capturing = True
        self.hotkey_btn.setText("Press key / mouse...")
        self.hotkey_btn.setProperty("capturing", True)
        _repolish(self.hotkey_btn)

        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            mouse.unhook_all()
        except Exception:
            pass
        with self._press_lock:
            self._hk_vks = ()
            self._key_held = False

        hooks = {}
        done_lock = threading.Lock()

        def cleanup():
            try:
                keyboard.unhook(hooks["kb"])
            except Exception:
                pass
            try:
                mouse.unhook(hooks["mo"])
            except Exception:
                pass

        def finish(new_hotkey):
            with done_lock:
                if not self.capturing:
                    return
                self.capturing = False
            self.hotkey = new_hotkey
            cleanup()
            self._register_hotkey(from_capture=True)
            self._save_config()

            def _reset_btn():
                self._update_hotkey_label()
                self.hotkey_btn.setText("Change Hotkey")
                self.hotkey_btn.setProperty("capturing", False)
                _repolish(self.hotkey_btn)

            self._ui_queue.put(_reset_btn)

        def on_key(event):
            if not self.capturing:
                return
            sc = getattr(event, "scan_code", 0) or 0
            vk = (
                -sc
                if sc < 0
                else (
                    ctypes.windll.user32.MapVirtualKeyW(sc & 0xFF, 1)
                    if sc > 0
                    else 0
                )
            )
            name = getattr(event, "name", None)
            if not name or name == "unknown":
                if vk:
                    name = _vk_to_key_name(vk)
                else:
                    return
            hk = {"type": "keyboard", "value": name}
            if vk:
                hk["vk"] = int(vk)
            if sc > 0:
                hk["scan_code"] = int(sc)
            finish(hk)

        def on_mouse(event):
            if not self.capturing:
                return
            if isinstance(event, mouse.ButtonEvent) and event.event_type == mouse.DOWN:
                if event.button == mouse.LEFT or event.button not in MOUSE_NAMES:
                    return
                finish({"type": "mouse", "value": event.button})

        def poll_capture():
            user32 = ctypes.windll.user32
            all_vks = tuple(VK_TO_MOUSE.keys()) + _CAPTURE_KB_VKS
            initially_down = {
                vk for vk in all_vks if user32.GetAsyncKeyState(vk) & 0x8000
            }
            while self.capturing and not self._stop_poller:
                for vk in list(initially_down):
                    if not (user32.GetAsyncKeyState(vk) & 0x8000):
                        initially_down.discard(vk)
                for vk in all_vks:
                    if vk in initially_down:
                        continue
                    if user32.GetAsyncKeyState(vk) & 0x8000:
                        if vk in VK_TO_MOUSE:
                            finish({"type": "mouse", "value": VK_TO_MOUSE[vk]})
                        else:
                            sc = user32.MapVirtualKeyW(vk, 0)
                            hk = {
                                "type": "keyboard",
                                "value": _vk_to_key_name(vk),
                                "vk": int(vk),
                            }
                            if sc > 0:
                                hk["scan_code"] = int(sc)
                            finish(hk)
                        return
                time.sleep(0.01)

        try:
            hooks["kb"] = keyboard.on_press(on_key)
        except Exception:
            pass
        try:
            hooks["mo"] = mouse.hook(on_mouse)
        except Exception:
            pass
        threading.Thread(target=poll_capture, daemon=True).start()

    # ---------------- Hotkey binding ----------------
    def _register_hotkey(self, from_capture=False):
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            mouse.unhook_all()
        except Exception:
            pass

        if (
            self.hotkey.get("type") == "mouse"
            and self.hotkey.get("value") not in MOUSE_NAMES
        ):
            self.hotkey = {"type": "keyboard", "value": "f8"}

        htype = self.hotkey["type"]
        val = self.hotkey["value"]

        if htype == "keyboard":
            norm, vks, scans = _resolve_keyboard_hotkey(self.hotkey)
        else:
            norm = val
            vk = MOUSE_VKS.get(val)
            vks = (vk,) if vk else ()
            scans = frozenset()

        user32 = ctypes.windll.user32
        currently_down = any(user32.GetAsyncKeyState(v) & 0x8000 for v in vks)

        with self._press_lock:
            self._key_held = False
            self._hk_name = norm
            self._hk_vks = vks
            self._hk_scan_codes = scans
            self._bind_gen = getattr(self, "_bind_gen", 0) + 1
            self._ignore_until_release = bool(currently_down)

        if htype == "keyboard":
            try:
                keyboard.hook(self._on_key_event)
            except Exception:
                pass
        else:
            try:
                mouse.on_button(self._on_press, buttons=(val,), types=(mouse.DOWN,))
                mouse.on_button(self._on_release, buttons=(val,), types=(mouse.UP,))
            except Exception:
                pass

    def _matches_keyboard_hotkey(self, event) -> bool:
        sc = getattr(event, "scan_code", 0) or 0
        if sc > 0 and sc in self._hk_scan_codes:
            return True
        if sc < 0 and (-sc) in self._hk_vks:
            return True
        name = getattr(event, "name", None)
        if name:
            low = "i" if name == "İ" else name.lower()
            if low == self._hk_name:
                return True
        return False

    def _on_key_event(self, event):
        if self.capturing or not self._matches_keyboard_hotkey(event):
            return
        if event.event_type == keyboard.KEY_DOWN:
            self._on_press()
        elif event.event_type == keyboard.KEY_UP:
            self._on_release()

    def _poll_hotkey_loop(self):
        user32 = ctypes.windll.user32
        was_down = False
        last_gen = -1
        while not self._stop_poller:
            try:
                if self.capturing:
                    was_down = False
                    time.sleep(0.015)
                    continue
                gen = getattr(self, "_bind_gen", 0)
                vks = self._hk_vks
                is_down = bool(vks) and any(
                    user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks
                )
                if gen != last_gen:
                    last_gen = gen
                    was_down = is_down
                    if not is_down and self._ignore_until_release:
                        with self._press_lock:
                            self._ignore_until_release = False
                elif vks:
                    if is_down and not was_down:
                        was_down = True
                        self._on_press()
                    elif not is_down and was_down:
                        was_down = False
                        self._on_release()
                    elif not is_down and self._ignore_until_release:
                        with self._press_lock:
                            self._ignore_until_release = False
            except Exception:
                pass
            time.sleep(0.01)

    def _on_press(self, *_args):
        with self._press_lock:
            if self._ignore_until_release or self._key_held:
                return

            now = time.monotonic()
            if now - self._last_press_time < MIN_PRESS_INTERVAL:
                return
            self._last_press_time = now
            self._key_held = True

        mode = self._mode_val
        if mode == "hold":
            self._cut()
        elif mode == "toggle":
            self._toggle()
        elif mode == "timed":
            self._timed_cut()
        elif mode == "cycle":
            self._toggle_cycle()

    def _on_release(self, *_args):
        with self._press_lock:
            if self._ignore_until_release:
                self._ignore_until_release = False
                return
            if not self._key_held:
                return
            self._key_held = False
        if self._mode_val == "hold":
            self._restore()

    # ---------------- Network actions ----------------
    def _cut(self):
        if self.is_cut:
            return
        if not self.selected_paths:
            self._ui_queue.put(self._warn_no_app)
            return
        self.is_cut = True
        use_buf = self.buffer_packets
        try:
            net.cut_apps(list(self.selected_paths), buffer_packets=use_buf)
        except Exception as exc:
            self.is_cut = False
            msg = str(exc)
            self._ui_queue.put(
                lambda m=msg: QMessageBox.critical(self, "Network Engine Error", m)
            )
            return
        self._ui_queue.put(lambda b=use_buf: self._set_status(False, b))

    def _restore(self):
        if not self.is_cut:
            return
        self.is_cut = False
        try:
            net.restore_apps()
        except Exception:
            pass
        use_buf = self.buffer_packets
        self._ui_queue.put(lambda b=use_buf: self._set_status(True, b))

    def _warn_no_app(self):
        QMessageBox.warning(
            self,
            "No Application Selected",
            "Please select at least one target application before using the hotkey.",
        )

    def _toggle(self):
        self._restore() if self.is_cut else self._cut()

    def _timed_cut(self):
        if self.is_cut:
            return
        if not self.selected_paths:
            self._ui_queue.put(self._warn_no_app)
            return
        try:
            dur = max(0.1, float(self._duration_str.replace(",", ".")))
        except ValueError:
            dur = 5.0
        self._cut()
        threading.Thread(target=self._timed_restore, args=(dur,), daemon=True).start()

    def _timed_restore(self, dur):
        time.sleep(dur)
        self._restore()

    # ---------------- Cycle mode (repeating On/Off loop) ----------------
    def _toggle_cycle(self):
        if self._cycle_running:
            self._stop_cycle()
        else:
            self._start_cycle()

    def _start_cycle(self):
        if self._cycle_running:
            return
        if not self.selected_paths:
            self._ui_queue.put(self._warn_no_app)
            return

        try:
            on_ms = max(1, int(float(self._cycle_on_str.replace(",", "."))))
        except ValueError:
            on_ms = 3000
        try:
            off_ms = max(1, int(float(self._cycle_off_str.replace(",", "."))))
        except ValueError:
            off_ms = 2000

        self._cycle_stop_event.clear()
        self._cycle_running = True
        self._cycle_thread = threading.Thread(
            target=self._cycle_loop,
            args=(on_ms / 1000.0, off_ms / 1000.0),
            daemon=True,
        )
        self._cycle_thread.start()

    def _stop_cycle(self):
        if not self._cycle_running:
            return
        self._cycle_running = False
        self._cycle_stop_event.set()

    def _cycle_loop(self, on_s, off_s):
        while not self._cycle_stop_event.is_set():
            self._cut()
            if self._cycle_stop_event.wait(on_s):
                break
            self._restore()
            if self._cycle_stop_event.wait(off_s):
                break
        self._restore()
        self._cycle_running = False

    def _set_status(self, connected: bool, buffering: bool | None = None):
        if buffering is None:
            buffering = self.buffer_packets
        self.title_bar.set_status(connected, buffering)
        self.overlay.set_status(connected, buffering)

    def closeEvent(self, event):
        self.on_close()
        event.accept()

    def on_close(self):
        if self._closed:
            return
        self._closed = True
        self._stop_poller = True
        self._stop_cycle()
        self._queue_timer.stop()
        self._save_config()
        net.force_clean()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            mouse.unhook_all()
        except Exception:
            pass
        try:
            self.overlay.close()
        except Exception:
            pass


def main():
    qt_app = QApplication(sys.argv)
    qt_app.setStyleSheet(APP_QSS)
    qt_app.setFont(QFont("Segoe UI", 10))

    win = App()
    win.show()
    sys.exit(qt_app.exec())


if __name__ == "__main__":
    main()
