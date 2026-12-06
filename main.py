"""
NetCutter
---------
Per-application network cut, packet buffer, delay & loss utility for Windows.
Supports independent BOTH / OUT / IN global hotkeys per mode, per-mode
overlay toggles, click-through overlay lock, overlay scaling, and full
session persistence.
"""

from collections import deque
import ctypes
from ctypes import wintypes
import json
import os
import queue
import sys
import threading
import time

import keyboard
import mouse
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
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

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

_user32_w = ctypes.WinDLL("user32", use_last_error=True)
_user32_w.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
_user32_w.SetWindowPos.restype = wintypes.BOOL
_user32_w.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32_w.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32_w.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_user32_w.SetWindowLongPtrW.restype = ctypes.c_ssize_t

MIN_PRESS_INTERVAL = 0.15
TIMER_TICK_MS = 100

MODES = ("hold", "toggle", "timed", "cycle", "delay", "loss")
DIRS = ("both", "out", "in")
MODE_LABELS = {
    "hold": "Hold",
    "toggle": "Toggle",
    "timed": "Timed",
    "cycle": "Cycle",
    "delay": "Delay",
    "loss": "Loss",
}

CONFIG_DIR = os.path.join(
    os.getenv("APPDATA") or os.path.expanduser("~"), "NetCutter"
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

MOUSE_NAMES = {
    "right": "M-RIGHT",
    "middle": "M-MID",
    "x": "M4",
    "x2": "M5",
}

MOUSE_VKS = {
    "right": 0x02,
    "middle": 0x04,
    "x": 0x05,
    "x2": 0x06,
}
VK_TO_MOUSE = {vk: btn for btn, vk in MOUSE_VKS.items()}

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
    color: #e5e5e5;
    font-family: "Segoe UI", sans-serif;
    font-size: 12px;
}

QFrame#RootFrame {
    background-color: #050505;
    border: 1px solid #1f1f1f;
}

QFrame#TitleBar {
    background-color: #050505;
    border-bottom: 1px solid #161616;
}

QLabel#AppTitle {
    color: #f0f0f0;
    font-size: 12px;
    font-weight: 600;
}

QLabel#HeaderStatus {
    color: #666666;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 11px;
}
QLabel#HeaderStatus[state="cut"] {
    color: #ef4444;
}
QLabel#HeaderStatus[state="buffer"] {
    color: #f59e0b;
}
QLabel#HeaderStatus[state="shape"] {
    color: #38bdf8;
}

QPushButton#WinBtn, QPushButton#WinCloseBtn {
    background: transparent;
    border: none;
    color: #777777;
    font-size: 12px;
    border-radius: 0px;
}
QPushButton#WinBtn:hover {
    background-color: #141414;
    color: #ededed;
}
QPushButton#WinCloseBtn:hover {
    background-color: #c42b1c;
    color: #ffffff;
}

QFrame#Divider {
    background-color: #151515;
    max-height: 1px;
    min-height: 1px;
}

QFrame#StripBox {
    background-color: #090909;
    border: 1px solid #181818;
    border-radius: 4px;
}

QFrame#ControlGroup {
    background-color: #0e0e0e;
    border: 1px solid #222222;
    border-radius: 3px;
}

QLabel#ColHeader {
    color: #5a5a5a;
    font-size: 10px;
    font-weight: 600;
}

QLabel#Muted {
    color: #666666;
    font-size: 11px;
}

QLabel#SelectionInfo {
    color: #666666;
    font-size: 11px;
}
QLabel#SelectionInfo[has_sel="true"] {
    color: #cccccc;
}

QLineEdit {
    background-color: #0a0a0a;
    border: 1px solid #1c1c1c;
    border-radius: 3px;
    padding: 4px 8px;
    color: #ededed;
    font-size: 12px;
    selection-background-color: #333333;
}
QLineEdit:focus {
    border: 1px solid #3d3d3d;
    background-color: #0d0d0d;
}

QLineEdit#NumInput {
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 11px;
    padding: 2px 5px;
}

QPushButton#FlatBtn {
    background-color: #0d0d0d;
    border: 1px solid #1f1f1f;
    border-radius: 3px;
    color: #b8b8b8;
    font-size: 11px;
    padding: 3px 9px;
}
QPushButton#FlatBtn:hover {
    background-color: #161616;
    border-color: #2e2e2e;
    color: #ffffff;
}
QPushButton#FlatBtn:pressed {
    background-color: #090909;
}

QPushButton#SwitchBtn {
    background-color: #0a0a0a;
    border: 1px solid #1f1f1f;
    border-radius: 3px;
    color: #666666;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 8px;
}
QPushButton#SwitchBtn:hover {
    border-color: #333333;
    color: #aaaaaa;
}
QPushButton#SwitchBtn:checked {
    background-color: #ededed;
    border-color: #ededed;
    color: #050505;
}

QPushButton#SegBtn {
    background-color: #0a0a0a;
    border: 1px solid #1f1f1f;
    border-radius: 3px;
    color: #666666;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 8px;
}
QPushButton#SegBtn:hover {
    border-color: #333333;
    color: #bbbbbb;
}
QPushButton#SegBtn:checked {
    background-color: #ededed;
    border-color: #ededed;
    color: #050505;
}

QPushButton#OvlBtn {
    background-color: #0a0a0a;
    border: 1px solid #1d1d1d;
    border-radius: 3px;
    color: #555555;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 10px;
    font-weight: 600;
    padding: 2px 4px;
}
QPushButton#OvlBtn:hover {
    border-color: #303030;
    color: #999999;
}
QPushButton#OvlBtn:checked {
    background-color: #ededed;
    border-color: #ededed;
    color: #050505;
}

QPushButton#BindBtn {
    background-color: #0a0a0a;
    border: 1px solid #1f1f1f;
    border-radius: 3px;
    color: #d4d4d4;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 10.5px;
    padding: 2px 4px;
}
QPushButton#BindBtn:hover {
    background-color: #141414;
    border-color: #333333;
    color: #ffffff;
}
QPushButton#BindBtn[unbound="true"] {
    color: #444444;
}
QPushButton#BindBtn[capturing="true"] {
    background-color: #1a1a1a;
    border-color: #ededed;
    color: #ffffff;
}

QFrame#ModeRow {
    background-color: #090909;
    border: 1px solid #161616;
    border-radius: 3px;
}
QFrame#ModeRow[active="true"] {
    border-color: #333333;
    background-color: #0e0e0e;
}

QLabel#ModeName {
    color: #e5e5e5;
    font-size: 12px;
    font-weight: 600;
}

QListWidget#ProcTable {
    background-color: #080808;
    border: 1px solid #191919;
    border-radius: 3px;
    outline: none;
    padding: 2px;
    font-size: 11.5px;
}
QListWidget#ProcTable::item {
    padding: 1px 6px;
    margin: 0px;
    border-radius: 2px;
    color: #bcbcbc;
}
QListWidget#ProcTable::item:hover {
    background-color: #121212;
    color: #f0f0f0;
}
QListWidget#ProcTable::item:selected {
    background-color: transparent;
    color: #bcbcbc;
}
QListWidget#ProcTable::indicator {
    width: 11px;
    height: 11px;
    border-radius: 2px;
    border: 1px solid #363636;
    background-color: #080808;
    margin-right: 6px;
}
QListWidget#ProcTable::indicator:hover {
    border-color: #666666;
}
QListWidget#ProcTable::indicator:checked {
    background-color: #ededed;
    border-color: #ededed;
}

QScrollBar:vertical {
    background: #080808;
    width: 6px;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: #242424;
    min-height: 24px;
    border-radius: 0px;
}
QScrollBar::handle:vertical:hover {
    background: #383838;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QMessageBox {
    background-color: #0a0a0a;
}
QMessageBox QLabel {
    color: #e5e5e5;
}
QMessageBox QPushButton {
    background-color: #141414;
    border: 1px solid #2a2a2a;
    border-radius: 3px;
    color: #ededed;
    padding: 4px 14px;
    min-width: 64px;
}
QMessageBox QPushButton:hover {
    background-color: #1f1f1f;
}
"""

OVERLAY_QSS_TMPL = """
QFrame#OverlayBox {{
    background-color: rgba(5, 5, 5, 240);
    border: 1px solid #222222;
    border-radius: 4px;
}}
QLabel#OvlMode {{
    color: #999999;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: {font_px}px;
    font-weight: 700;
}}
QLabel#OvlMode[active="true"] {{
    color: #f5f5f5;
}}
QLabel#OvlState {{
    color: #555555;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: {font_px}px;
    font-weight: 600;
}}
QLabel#OvlState[state="cut"] {{
    color: #ef4444;
}}
QLabel#OvlState[state="buffer"] {{
    color: #f59e0b;
}}
QLabel#OvlState[state="wait"] {{
    color: #888888;
}}
QLabel#OvlState[state="delay"] {{
    color: #38bdf8;
}}
QLabel#OvlState[state="loss"] {{
    color: #f97316;
}}
QLabel#OvlTimer {{
    color: #555555;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: {font_px}px;
}}
QLabel#OvlTimer[active="true"] {{
    color: #dddddd;
}}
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


def _same_hotkey(a: dict | None, b: dict | None) -> bool:
    if not a or not b:
        return False
    if a.get("type") != b.get("type"):
        return False
    return str(a.get("value", "")).lower() == str(b.get("value", "")).lower()


def _hotkey_text(hk: dict | None) -> str:
    if not hk or not hk.get("value"):
        return "--"
    if hk.get("type") == "keyboard":
        return str(hk["value"]).upper()
    return MOUSE_NAMES.get(hk["value"], str(hk["value"]).upper())


def _repolish(widget: QWidget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _resource_path(filename: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, filename)


def _clamp_to_screens(x: int, y: int, w: int = 120, h: int = 40) -> tuple[int, int]:
    try:
        screens = QApplication.screens()
        if screens:
            for s in screens:
                g = s.availableGeometry()
                if g.contains(x + 20, y + 20):
                    return x, y
            g = QApplication.primaryScreen().availableGeometry()
            cx = max(g.left(), min(x, g.right() - min(w, g.width())))
            cy = max(g.top(), min(y, g.bottom() - min(h, g.height())))
            return cx, cy
    except Exception:
        pass
    return x, y


class _ProcessList(QListWidget):
    """Compact Task-Manager-style process list where row clicks toggle selection."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if (
                item is not None
                and (item.flags() & Qt.ItemIsUserCheckable)
                and pos.x() > 22
            ):
                item.setCheckState(
                    Qt.Unchecked
                    if item.checkState() == Qt.Checked
                    else Qt.Checked
                )
                event.accept()
                return
        super().mousePressEvent(event)


class _BindButton(QPushButton):
    """Hotkey slot button supporting left-click to bind and right-click to clear."""

    def __init__(self, on_bind, on_clear):
        super().__init__()
        self._on_bind = on_bind
        self._on_clear = on_clear
        self.setObjectName("BindBtn")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(68, 24)

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self._on_clear()
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self._on_bind()
            event.accept()
            return
        super().mousePressEvent(event)


class TitleBar(QFrame):
    """Minimal flush pure-black title bar."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("TitleBar")
        self.setFixedHeight(34)
        self._drag_offset: QPoint | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        layout.setSpacing(8)

        self.dot = QLabel()
        self.dot.setFixedSize(6, 6)
        self.dot.setStyleSheet("background-color: #22c55e; border-radius: 3px;")
        layout.addWidget(self.dot)

        title = QLabel("NetCutter")
        title.setObjectName("AppTitle")
        layout.addWidget(title)

        self.status_lbl = QLabel("IDLE")
        self.status_lbl.setObjectName("HeaderStatus")
        self.status_lbl.setProperty("state", "idle")
        layout.addWidget(self.status_lbl)

        layout.addStretch(1)

        min_btn = QPushButton("—")
        min_btn.setObjectName("WinBtn")
        min_btn.setFixedSize(38, 34)
        min_btn.clicked.connect(parent.showMinimized)
        layout.addWidget(min_btn)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("WinCloseBtn")
        close_btn.setFixedSize(38, 34)
        close_btn.clicked.connect(parent.close)
        layout.addWidget(close_btn)

    def set_status(self, out_spec: dict, in_spec: dict):
        def _dir_tag(name: str, s: dict, dkey: str):
            bits = []
            if s["cut"]:
                bits.append(
                    f"BUF {net.buffered_count(dkey)}p" if s["buffer"] else "CUT"
                )
            if s["delay_ms"] > 0:
                bits.append(f"{s['delay_ms']}ms")
            if s["loss_pct"] > 0:
                bits.append(f"{s['loss_pct']:g}%")
            return f"{name}:{'+'.join(bits)}" if bits else ""

        if out_spec == in_spec:
            tag = _dir_tag("", out_spec, "both").lstrip(":")
            text = tag or "IDLE"
        else:
            parts = [
                p
                for p in (
                    _dir_tag("OUT", out_spec, "out"),
                    _dir_tag("IN", in_spec, "in"),
                )
                if p
            ]
            text = " · ".join(parts) if parts else "IDLE"

        any_cut = out_spec["cut"] or in_spec["cut"]
        any_buf = (out_spec["cut"] and out_spec["buffer"]) or (
            in_spec["cut"] and in_spec["buffer"]
        )
        any_shape = (
            out_spec["delay_ms"] > 0
            or in_spec["delay_ms"] > 0
            or out_spec["loss_pct"] > 0
            or in_spec["loss_pct"] > 0
        )

        if not any_cut and not any_shape:
            col, st = "#22c55e", "idle"
        elif any_buf:
            col, st = "#f59e0b", "buffer"
        elif any_cut:
            col, st = "#ef4444", "cut"
        else:
            col, st = "#38bdf8", "shape"

        self.dot.setStyleSheet(f"background-color: {col}; border-radius: 3px;")
        if self.status_lbl.text() != text:
            self.status_lbl.setText(text)
        if self.status_lbl.property("state") != st:
            self.status_lbl.setProperty("state", st)
            _repolish(self.status_lbl)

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
        was_dragging = self._drag_offset is not None
        self._drag_offset = None
        super().mouseReleaseEvent(event)
        if was_dragging and hasattr(self.window(), "_save_config"):
            self.window()._save_config()


def _apply_overlay_win32(widget: QWidget, locked: bool):
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        style = _user32_w.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        style |= WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED
        if locked:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        _user32_w.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
        _user32_w.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


def _raise_overlay_topmost(widget: QWidget):
    if not widget.isVisible():
        return
    try:
        _user32_w.SetWindowPos(
            wintypes.HWND(int(widget.winId())),
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


class Overlay(QWidget):
    """Always-on-top, non-activating multi-row overlay with exact auto-sizing."""

    def __init__(self, on_moved=None):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._on_moved = on_moved
        self._scale = 1.0
        self._dot_size = 6
        self._locked = False
        self._free_resize = False
        self._applying_font = False

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(1, 1, 1, 1)
        # SetFixedSize guarantees exact growth AND shrinkage on scale/row changes.
        self._outer.setSizeConstraint(QLayout.SetFixedSize)

        self._box = QFrame()
        self._box.setObjectName("OverlayBox")
        self._outer.addWidget(self._box)

        self._box_layout = QVBoxLayout(self._box)
        self._box_layout.setContentsMargins(10, 6, 10, 6)
        self._box_layout.setSpacing(4)
        self._box_layout.setSizeConstraint(QLayout.SetFixedSize)

        self._rows: dict[str, dict] = {}
        for m in MODES:
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 1, 0, 1)
            rl.setSpacing(8)

            dot = QLabel()
            dot.setFixedSize(6, 6)
            dot.setStyleSheet("background-color: #3a3a3a; border-radius: 3px;")
            rl.addWidget(dot)

            name_lbl = QLabel(MODE_LABELS[m].upper().ljust(6))
            name_lbl.setObjectName("OvlMode")
            name_lbl.setProperty("active", False)
            rl.addWidget(name_lbl)

            state_lbl = QLabel("OFF")
            state_lbl.setObjectName("OvlState")
            state_lbl.setProperty("state", "off")
            state_lbl.setMinimumWidth(82)
            rl.addWidget(state_lbl)

            timer_lbl = QLabel("0.0s")
            timer_lbl.setObjectName("OvlTimer")
            timer_lbl.setProperty("active", False)
            timer_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            timer_lbl.setMinimumWidth(42)
            rl.addWidget(timer_lbl)

            self._box_layout.addWidget(row_w)
            self._rows[m] = {
                "widget": row_w,
                "layout": rl,
                "dot": dot,
                "name": name_lbl,
                "state": state_lbl,
                "timer": timer_lbl,
            }

        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.addStretch(1)
        self._grip = QSizeGrip(self)
        self._grip.setFixedSize(12, 12)
        self._grip.setVisible(False)
        grip_row.addWidget(self._grip)
        self._box_layout.addLayout(grip_row)

        self._drag_offset: QPoint | None = None
        self.set_scale(1.0)
        self.move(36, 36)

    def _refit(self):
        if self._free_resize:
            return
        for r in self._rows.values():
            for key in ("name", "state", "timer"):
                lbl = r[key]
                lbl.ensurePolished()
                lbl.updateGeometry()
            r["layout"].invalidate()
            r["widget"].updateGeometry()
        self._box_layout.invalidate()
        self._box.updateGeometry()
        self._outer.invalidate()
        self._outer.activate()
        self.adjustSize()

    def _apply_visual_scale(self, scale: float):
        if self._applying_font:
            return
        self._applying_font = True
        try:
            scale = max(0.7, min(3.2, round(float(scale), 2)))
            font_px = max(8, round(11 * scale))
            self._dot_size = max(4, round(6 * scale))
            dot_r = self._dot_size // 2
            pad_x = max(6, round(10 * scale))
            pad_y = max(3, round(6 * scale))
            row_gap = max(2, round(4 * scale))
            col_gap = max(4, round(8 * scale))

            self.setStyleSheet(OVERLAY_QSS_TMPL.format(font_px=font_px))
            self._box_layout.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
            self._box_layout.setSpacing(row_gap)

            for r in self._rows.values():
                r["layout"].setSpacing(col_gap)
                r["dot"].setFixedSize(self._dot_size, self._dot_size)
                r["state"].setMinimumWidth(max(56, round(82 * scale)))
                r["timer"].setMinimumWidth(max(30, round(42 * scale)))
                cur_style = r["dot"].styleSheet()
                if "background-color:" in cur_style:
                    col = cur_style.split("background-color:")[1].split(";")[0].strip()
                    r["dot"].setStyleSheet(
                        f"background-color: {col}; border-radius: {dot_r}px;"
                    )
        finally:
            self._applying_font = False

    def set_scale(self, scale: float):
        scale = max(0.7, min(2.0, round(float(scale), 2)))
        self._scale = scale
        if not self._free_resize:
            self._apply_visual_scale(scale)
            self._refit()

    def _free_scale_for_size(self) -> float:
        vis_rows = max(
            1,
            sum(1 for r in self._rows.values() if r["widget"].isVisibleTo(self._box)),
        )
        scale_w = self.width() / 230.0
        scale_h = max(0.7, (self.height() - 28) / (vis_rows * 26.0))
        return max(0.7, min(3.0, min(scale_w, scale_h)))

    def set_free_resize(self, enabled: bool, saved_size: list[int] | None = None):
        self._free_resize = bool(enabled)
        self._grip.setVisible(self._free_resize)
        if self._free_resize:
            self._outer.setSizeConstraint(QLayout.SetDefaultConstraint)
            self._box_layout.setSizeConstraint(QLayout.SetDefaultConstraint)
            self._box.setMinimumSize(0, 0)
            self._box.setMaximumSize(16777215, 16777215)
            self.setMinimumSize(200, 56)
            self.setMaximumSize(1600, 900)
            if saved_size and len(saved_size) == 2:
                self.resize(max(200, int(saved_size[0])), max(56, int(saved_size[1])))
            else:
                self.resize(max(340, self.width()), max(96, self.height()))
            self._apply_visual_scale(self._free_scale_for_size())
            self._outer.invalidate()
            self._outer.activate()
        else:
            self._outer.setSizeConstraint(QLayout.SetFixedSize)
            self._box_layout.setSizeConstraint(QLayout.SetFixedSize)
            self._apply_visual_scale(self._scale)
            self._refit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._free_resize and not self._applying_font:
            self._apply_visual_scale(self._free_scale_for_size())
            if self._on_moved is not None and self.isVisible():
                self._on_moved()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_win32_styles()
        self._refit()

    def set_click_through(self, locked: bool):
        self._locked = bool(locked)
        self._apply_win32_styles()

    def _apply_win32_styles(self):
        _apply_overlay_win32(self, self._locked)

    def mousePressEvent(self, event):
        if self._locked:
            return
        if event.button() == Qt.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._locked:
            return
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._locked:
            self._drag_offset = None
            return
        was_dragging = self._drag_offset is not None
        self._drag_offset = None
        super().mouseReleaseEvent(event)
        if was_dragging and self._on_moved is not None:
            self._on_moved()

    def sync(
        self,
        enabled: dict[str, bool],
        row_info: dict[str, tuple[str, str, str]],
        start_times: dict[str, float],
    ):
        any_visible = False
        layout_dirty = False
        now = time.monotonic()

        for m in MODES:
            vis = bool(enabled.get(m, False))
            r = self._rows[m]
            if r["widget"].isVisibleTo(self._box) != vis:
                r["widget"].setVisible(vis)
                layout_dirty = True
            if not vis:
                continue
            any_visible = True

            st_prop, st_txt, dot_col = row_info[m]
            is_active = st_prop != "off"

            r["dot"].setStyleSheet(
                f"background-color: {dot_col}; border-radius: {self._dot_size // 2}px;"
            )
            if r["state"].text() != st_txt:
                r["state"].setText(st_txt)
            if r["state"].property("state") != st_prop:
                r["state"].setProperty("state", st_prop)
                _repolish(r["state"])

            if r["name"].property("active") != is_active:
                r["name"].setProperty("active", is_active)
                _repolish(r["name"])

            if r["timer"].property("active") != is_active:
                r["timer"].setProperty("active", is_active)
                _repolish(r["timer"])

            if is_active and m in start_times:
                elapsed = max(0.0, now - start_times[m])
                r["timer"].setText(f"{elapsed:.1f}s")

        if any_visible:
            if layout_dirty:
                self._refit()
            if not self.isVisible():
                self.show()
                self._refit()
        else:
            if self.isVisible():
                self.hide()


class _DualGraph(QWidget):
    """Lightweight matte-black dual-series live line graph (OUT=amber, IN=cyan)."""

    def __init__(self, unit: str, fixed_ceil: int = 200):
        super().__init__()
        self._unit = unit
        self._fixed_ceil = max(1, int(fixed_ceil))
        self._out: list[int] = [0] * 60
        self._in: list[int] = [0] * 60
        self.setMinimumSize(230, 56)

    def set_series(self, out_vals: list[int], in_vals: list[int]):
        self._out = out_vals[-60:] if out_vals else [0]
        self._in = in_vals[-60:] if in_vals else [0]
        self.update()

    def paintEvent(self, _event):
        w, h = self.width(), self.height()
        if w < 10 or h < 10:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        # Canvas + 1px border + faint guide lines
        p.fillRect(0, 0, w, h, QColor("#080808"))
        p.setPen(QPen(QColor("#141414"), 1))
        p.drawLine(1, h // 2, w - 2, h // 2)
        p.drawLine(1, h // 4, w - 2, h // 4)
        p.drawLine(1, (3 * h) // 4, w - 2, (3 * h) // 4)

        peak = self._fixed_ceil

        def _draw_series(vals: list[int], stroke_hex: str, fill_rgba: tuple):
            n = len(vals)
            if n < 2:
                return
            pad_x, pad_top, pad_bot = 3.0, 6.0, 3.0
            usable_w = max(1.0, w - pad_x * 2)
            usable_h = max(1.0, h - pad_top - pad_bot)
            step = usable_w / max(1, n - 1)

            line_path = QPainterPath()
            for i, v in enumerate(vals):
                x = pad_x + i * step
                y = pad_top + usable_h * (1.0 - min(1.0, max(0.0, v / peak)))
                if i == 0:
                    line_path.moveTo(QPointF(x, y))
                else:
                    line_path.lineTo(QPointF(x, y))

            fill_path = QPainterPath(line_path)
            fill_path.lineTo(QPointF(pad_x + (n - 1) * step, h - pad_bot))
            fill_path.lineTo(QPointF(pad_x, h - pad_bot))
            fill_path.closeSubpath()
            p.fillPath(fill_path, QColor(*fill_rgba))
            p.setPen(QPen(QColor(stroke_hex), 1.4))
            p.drawPath(line_path)

        _draw_series(self._in, "#38bdf8", (56, 189, 248, 28))
        _draw_series(self._out, "#f59e0b", (245, 158, 11, 34))

        # Scale label (top-right)
        p.setPen(QColor("#525252"))
        p.setFont(QFont("Consolas", 8))
        p.drawText(w - 64, 11, f"{peak}{self._unit}")

        # Outer 1px border
        p.setPen(QPen(QColor("#1c1c1c"), 1))
        p.drawRect(0, 0, w - 1, h - 1)
        p.end()


class TrafficOverlay(QWidget):
    """Separate always-on-top overlay with 2 live graphs: OUT/IN packets and byte sizes."""

    def __init__(self, on_moved=None):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._on_moved = on_moved
        self._scale = 1.0
        self._locked = False
        self._free_resize = False
        self._drag_offset: QPoint | None = None

        self._out_rate_hist: deque[int] = deque([0] * 60, maxlen=60)
        self._in_rate_hist: deque[int] = deque([0] * 60, maxlen=60)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(1, 1, 1, 1)
        self._outer.setSizeConstraint(QLayout.SetFixedSize)

        self._box = QFrame()
        self._box.setObjectName("OverlayBox")
        self._outer.addWidget(self._box)

        self._box_layout = QVBoxLayout(self._box)
        self._box_layout.setContentsMargins(10, 8, 10, 8)
        self._box_layout.setSpacing(6)
        self._box_layout.setSizeConstraint(QLayout.SetFixedSize)

        # Header + legend
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._title_lbl = QLabel("TRAFFIC MONITOR")
        self._title_lbl.setStyleSheet(
            'color: #cccccc; font-family: "Consolas", monospace; font-size: 10px; font-weight: 700;'
        )
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)
        self._leg_out = QLabel("● OUT")
        self._leg_out.setStyleSheet(
            'color: #f59e0b; font-family: "Consolas", monospace; font-size: 10px; font-weight: 600;'
        )
        hdr.addWidget(self._leg_out)
        self._leg_in = QLabel("● IN")
        self._leg_in.setStyleSheet(
            'color: #38bdf8; font-family: "Consolas", monospace; font-size: 10px; font-weight: 600;'
        )
        hdr.addWidget(self._leg_in)
        self._box_layout.addLayout(hdr)

        # Graph 1: Packets/s (OUT / IN)
        r1 = QHBoxLayout()
        self._g1_title = QLabel("PACKETS")
        self._g1_title.setStyleSheet(
            'color: #666666; font-family: "Consolas", monospace; font-size: 10px;'
        )
        r1.addWidget(self._g1_title)
        r1.addStretch(1)
        self._g1_val = QLabel("OUT 0/s · IN 0/s")
        self._g1_val.setStyleSheet(
            'color: #b5b5b5; font-family: "Consolas", monospace; font-size: 10px;'
        )
        r1.addWidget(self._g1_val)
        self._box_layout.addLayout(r1)

        self._pkt_graph = _DualGraph("/s", fixed_ceil=200)
        self._box_layout.addWidget(self._pkt_graph, 1)

        # Graph 2: Packet Size (Bytes)
        r2 = QHBoxLayout()
        self._g2_title = QLabel("SIZE (BYTES)")
        self._g2_title.setStyleSheet(
            'color: #666666; font-family: "Consolas", monospace; font-size: 10px;'
        )
        r2.addWidget(self._g2_title)
        r2.addStretch(1)
        self._g2_val = QLabel("OUT 0B · IN 0B")
        self._g2_val.setStyleSheet(
            'color: #b5b5b5; font-family: "Consolas", monospace; font-size: 10px;'
        )
        r2.addWidget(self._g2_val)
        self._box_layout.addLayout(r2)

        self._size_graph = _DualGraph("B", fixed_ceil=1500)
        self._box_layout.addWidget(self._size_graph, 1)

        tgrip_row = QHBoxLayout()
        tgrip_row.setContentsMargins(0, 0, 0, 0)
        tgrip_row.addStretch(1)
        self._grip = QSizeGrip(self)
        self._grip.setFixedSize(12, 12)
        self._grip.setVisible(False)
        tgrip_row.addWidget(self._grip)
        self._box_layout.addLayout(tgrip_row)

        self.setStyleSheet(
            'QFrame#OverlayBox { background-color: rgba(5, 5, 5, 240); border: 1px solid #222222; border-radius: 4px; }'
        )
        self.set_scale(1.0)
        self.move(36, 170)

    def set_scale(self, scale: float):
        scale = max(0.7, min(2.0, round(float(scale), 2)))
        self._scale = scale
        if not self._free_resize:
            gw = max(180, round(250 * scale))
            gh = max(44, round(58 * scale))
            self._pkt_graph.setFixedSize(gw, gh)
            self._size_graph.setFixedSize(gw, gh)
            self._outer.invalidate()
            self._outer.activate()
            self.adjustSize()

    def set_free_resize(self, enabled: bool, saved_size: list[int] | None = None):
        self._free_resize = bool(enabled)
        self._grip.setVisible(self._free_resize)
        if self._free_resize:
            self._outer.setSizeConstraint(QLayout.SetDefaultConstraint)
            self._box_layout.setSizeConstraint(QLayout.SetDefaultConstraint)
            self._box.setMinimumSize(0, 0)
            self._box.setMaximumSize(16777215, 16777215)
            for g in (self._pkt_graph, self._size_graph):
                g.setMinimumSize(180, 48)
                g.setMaximumSize(16777215, 16777215)
            self.setMinimumSize(220, 170)
            self.setMaximumSize(1600, 1000)
            if saved_size and len(saved_size) == 2:
                self.resize(max(220, int(saved_size[0])), max(170, int(saved_size[1])))
            else:
                self.resize(400, 280)
            self._outer.invalidate()
            self._outer.activate()
        else:
            self._outer.setSizeConstraint(QLayout.SetFixedSize)
            self._box_layout.setSizeConstraint(QLayout.SetFixedSize)
            self.set_scale(self._scale)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._free_resize and self._on_moved is not None and self.isVisible():
            self._on_moved()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_win32_styles()

    def set_click_through(self, locked: bool):
        self._locked = bool(locked)
        self._apply_win32_styles()

    def _apply_win32_styles(self):
        _apply_overlay_win32(self, self._locked)

    def mousePressEvent(self, event):
        if self._locked:
            return
        if event.button() == Qt.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._locked:
            return
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._locked:
            self._drag_offset = None
            return
        was_dragging = self._drag_offset is not None
        self._drag_offset = None
        super().mouseReleaseEvent(event)
        if was_dragging and self._on_moved is not None:
            self._on_moved()

    def push_sample(
        self, out_pkts: int, in_pkts: int, out_sizes: list[int], in_sizes: list[int]
    ):
        # Convert 100ms bucket count to packets/sec
        out_rate = out_pkts * 10
        in_rate = in_pkts * 10
        self._out_rate_hist.append(out_rate)
        self._in_rate_hist.append(in_rate)
        self._pkt_graph.set_series(list(self._out_rate_hist), list(self._in_rate_hist))
        self._g1_val.setText(f"OUT {out_rate}/s · IN {in_rate}/s")

        # Pad size histories to 60 points for smooth graph rendering
        os_pad = ([0] * max(0, 60 - len(out_sizes))) + out_sizes[-60:]
        is_pad = ([0] * max(0, 60 - len(in_sizes))) + in_sizes[-60:]
        self._size_graph.set_series(os_pad, is_pad)
        last_o = out_sizes[-1] if out_sizes else 0
        last_i = in_sizes[-1] if in_sizes else 0
        self._g2_val.setText(f"OUT {last_o}B · IN {last_i}B")


class App(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinimizeButtonHint,
        )
        self.setWindowTitle("NetCutter")
        self.resize(630, 720)
        self.setMinimumSize(590, 580)

        # hotkeys[mode][dir] -> dict | None
        self.hotkeys: dict[str, dict[str, dict | None]] = {
            m: {d: None for d in DIRS} for m in MODES
        }
        self.hotkeys["toggle"]["both"] = {"type": "keyboard", "value": "f8"}
        self.overlays: dict[str, bool] = {m: (m == "toggle") for m in MODES}
        self.buffer_packets = False
        self.protocol = "all"
        self.max_active_on = False
        self._max_active_str = "12"
        self._active_since: float | None = None
        self.overlay_scale = 1.0
        self.overlay_locked = False
        self.overlay_second_mon = False
        self.traffic_overlay_on = False
        self._overlay_pos: list[int] | None = None
        self._overlay_free_size: list[int] | None = None
        self._traffic_overlay_pos: list[int] | None = None
        self._traffic_free_size: list[int] | None = None
        self._window_geometry: list[int] | None = None
        self._duration_str = "5.0"
        self._cycle_on_str = "3000"
        self._cycle_off_str = "2000"
        self._delay_ms_str = "150"
        self._loss_pct_str = "25"

        # Independent runtime states per (mode, direction)
        self._slot_active: dict[tuple[str, str], bool] = {
            (m, d): False for m in MODES for d in DIRS
        }
        self._mode_start_time: dict[str, float] = {}
        self._timed_gen: dict[str, int] = {d: 0 for d in DIRS}
        self._cycle_state: dict[str, dict] = {
            d: {"running": False, "cut": False, "stop": threading.Event()}
            for d in DIRS
        }

        self._net_active = False
        self._net_lock = threading.Lock()
        self._press_lock = threading.Lock()
        self.capturing_slot: tuple[str, str] | None = None
        self._stop_poller = False
        self._bind_gen = 0
        self._bindings: dict[tuple[str, str], dict] = {}
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._closed = False

        self._app_map: dict[str, str] = {}
        self.selected_paths: set[str] = set()
        self.saved_apps: list[str] = []
        self._rendering_list = False

        self._load_config()
        self._build_ui()

        if self._window_geometry and len(self._window_geometry) == 4:
            wx, wy, ww, wh = self._window_geometry
            ww = max(self.minimumWidth(), ww)
            wh = max(self.minimumHeight(), wh)
            wx, wy = _clamp_to_screens(wx, wy, ww, wh)
            self.resize(ww, wh)
            self.move(wx, wy)

        self.overlay = Overlay(on_moved=self._save_config)
        self.overlay.set_scale(self.overlay_scale)
        self.overlay.set_free_resize(self.overlay_second_mon, self._overlay_free_size)
        self.overlay.set_click_through(self.overlay_locked)
        if self._overlay_pos and len(self._overlay_pos) == 2:
            ox, oy = _clamp_to_screens(
                int(self._overlay_pos[0]), int(self._overlay_pos[1])
            )
            self.overlay.move(ox, oy)

        self.traffic_overlay = TrafficOverlay(on_moved=self._save_config)
        self.traffic_overlay.set_scale(self.overlay_scale)
        self.traffic_overlay.set_free_resize(
            self.overlay_second_mon, self._traffic_free_size
        )
        self.traffic_overlay.set_click_through(self.overlay_locked)
        if self._traffic_overlay_pos and len(self._traffic_overlay_pos) == 2:
            tx, ty = _clamp_to_screens(
                int(self._traffic_overlay_pos[0]), int(self._traffic_overlay_pos[1])
            )
            self.traffic_overlay.move(tx, ty)
        if self.traffic_overlay_on:
            net.start_monitor(list(self.selected_paths), self.protocol)
            self.traffic_overlay.show()

        self._refresh_status_ui()

        self._register_hotkeys()
        threading.Thread(target=self._poll_hotkey_loop, daemon=True).start()

        self._queue_timer = QTimer(self)
        self._queue_timer.setInterval(30)
        self._queue_timer.timeout.connect(self._drain_ui_queue)
        self._queue_timer.start()

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(TIMER_TICK_MS)
        self._tick_timer.timeout.connect(self._on_ui_tick)
        self._tick_timer.start()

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

    def _on_ui_tick(self):
        self._topmost_tick = getattr(self, "_topmost_tick", 0) + 1
        if self._topmost_tick >= 2:
            self._topmost_tick = 0
            if hasattr(self, "overlay"):
                _raise_overlay_topmost(self.overlay)
            if hasattr(self, "traffic_overlay"):
                _raise_overlay_topmost(self.traffic_overlay)
        if self.max_active_on and self._active_since is not None:
            if time.monotonic() - self._active_since >= self._parsed_max_active_s():
                self._active_since = None
                self._reset_all_modes()
        if self._net_active or any(c["running"] for c in self._cycle_state.values()):
            self._refresh_status_ui()
        if self.traffic_overlay_on and hasattr(self, "traffic_overlay"):
            op, ip, osz, isz = net.consume_monitor_tick()
            self.traffic_overlay.push_sample(op, ip, osz, isz)

    # ---------------- Saved settings ----------------
    @staticmethod
    def _valid_hk(hk) -> dict | None:
        if (
            isinstance(hk, dict)
            and hk.get("type") in ("keyboard", "mouse")
            and hk.get("value")
            and not (hk.get("type") == "mouse" and hk.get("value") == "left")
        ):
            return {
                k: hk[k] for k in ("type", "value", "vk", "scan_code") if k in hk
            }
        return None

    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return

        if isinstance(data.get("hotkeys"), dict):
            for m in MODES:
                entry = data["hotkeys"].get(m)
                if isinstance(entry, dict) and any(d in entry for d in DIRS):
                    for d in DIRS:
                        self.hotkeys[m][d] = self._valid_hk(entry.get(d))
                else:
                    # Migrate flat per-mode hotkey onto "both"
                    self.hotkeys[m] = {
                        "both": self._valid_hk(entry),
                        "out": None,
                        "in": None,
                    }
        elif "hotkey" in data:
            legacy_mode = data.get("mode")
            if legacy_mode not in MODES:
                legacy_mode = "toggle"
            for m in MODES:
                self.hotkeys[m] = {d: None for d in DIRS}
                self.overlays[m] = m == legacy_mode
            self.hotkeys[legacy_mode]["both"] = self._valid_hk(data.get("hotkey"))

        if isinstance(data.get("overlays"), dict):
            for m in MODES:
                if m in data["overlays"]:
                    self.overlays[m] = bool(data["overlays"][m])

        if isinstance(data.get("buffer_packets"), bool):
            self.buffer_packets = data["buffer_packets"]

        if isinstance(data.get("max_active_on"), bool):
            self.max_active_on = data["max_active_on"]
        if "max_active_s" in data:
            self._max_active_str = str(data["max_active_s"])

        if data.get("protocol") in ("all", "udp", "tcp"):
            self.protocol = data["protocol"]

        if isinstance(data.get("overlay_scale"), (int, float)):
            self.overlay_scale = max(
                0.7, min(2.0, round(float(data["overlay_scale"]), 2))
            )

        if isinstance(data.get("overlay_locked"), bool):
            self.overlay_locked = data["overlay_locked"]

        if isinstance(data.get("overlay_second_mon"), bool):
            self.overlay_second_mon = data["overlay_second_mon"]

        if isinstance(data.get("traffic_overlay"), bool):
            self.traffic_overlay_on = data["traffic_overlay"]

        ovl_fsz = data.get("overlay_free_size")
        if (
            isinstance(ovl_fsz, list)
            and len(ovl_fsz) == 2
            and all(isinstance(v, (int, float)) for v in ovl_fsz)
        ):
            self._overlay_free_size = [int(ovl_fsz[0]), int(ovl_fsz[1])]

        tr_fsz = data.get("traffic_free_size")
        if (
            isinstance(tr_fsz, list)
            and len(tr_fsz) == 2
            and all(isinstance(v, (int, float)) for v in tr_fsz)
        ):
            self._traffic_free_size = [int(tr_fsz[0]), int(tr_fsz[1])]

        ovl_pos = data.get("overlay_pos")
        if (
            isinstance(ovl_pos, list)
            and len(ovl_pos) == 2
            and all(isinstance(v, (int, float)) for v in ovl_pos)
        ):
            self._overlay_pos = [int(ovl_pos[0]), int(ovl_pos[1])]

        tr_pos = data.get("traffic_overlay_pos")
        if (
            isinstance(tr_pos, list)
            and len(tr_pos) == 2
            and all(isinstance(v, (int, float)) for v in tr_pos)
        ):
            self._traffic_overlay_pos = [int(tr_pos[0]), int(tr_pos[1])]

        win_geo = data.get("window_geometry")
        if (
            isinstance(win_geo, list)
            and len(win_geo) == 4
            and all(isinstance(v, (int, float)) for v in win_geo)
        ):
            self._window_geometry = [int(v) for v in win_geo]

        saved_apps = data.get("saved_apps")
        if isinstance(saved_apps, list):
            seen = set()
            for p in saved_apps:
                if isinstance(p, str) and p.strip():
                    np = os.path.normpath(p)
                    if np not in seen:
                        seen.add(np)
                        self.saved_apps.append(np)
                        self._app_map[np] = os.path.basename(np)
                        self.selected_paths.add(np)

        sel_paths = data.get("selected_paths")
        if isinstance(sel_paths, list):
            for p in sel_paths:
                if isinstance(p, str) and p.strip():
                    np = os.path.normpath(p)
                    self._app_map.setdefault(np, os.path.basename(np))
                    self.selected_paths.add(np)

        if "duration_s" in data:
            self._duration_str = str(data["duration_s"])
        if "cycle_on_ms" in data:
            self._cycle_on_str = str(data["cycle_on_ms"])
        if "cycle_off_ms" in data:
            self._cycle_off_str = str(data["cycle_off_ms"])
        if "delay_ms" in data:
            self._delay_ms_str = str(data["delay_ms"])
        if "loss_pct" in data:
            self._loss_pct_str = str(data["loss_pct"])

    def _save_config(self):
        ovl_pos = (
            [self.overlay.x(), self.overlay.y()]
            if hasattr(self, "overlay")
            else self._overlay_pos
        )
        ovl_fsz = (
            [self.overlay.width(), self.overlay.height()]
            if (hasattr(self, "overlay") and self.overlay_second_mon)
            else self._overlay_free_size
        )
        tr_pos = (
            [self.traffic_overlay.x(), self.traffic_overlay.y()]
            if hasattr(self, "traffic_overlay")
            else self._traffic_overlay_pos
        )
        tr_fsz = (
            [self.traffic_overlay.width(), self.traffic_overlay.height()]
            if (hasattr(self, "traffic_overlay") and self.overlay_second_mon)
            else self._traffic_free_size
        )
        win_geo = (
            [self.x(), self.y(), self.width(), self.height()]
            if self.isVisible()
            else self._window_geometry
        )
        data = {
            "hotkeys": self.hotkeys,
            "overlays": self.overlays,
            "overlay_scale": self.overlay_scale,
            "overlay_locked": self.overlay_locked,
            "overlay_second_mon": self.overlay_second_mon,
            "overlay_pos": ovl_pos,
            "overlay_free_size": ovl_fsz,
            "traffic_overlay": self.traffic_overlay_on,
            "traffic_overlay_pos": tr_pos,
            "traffic_free_size": tr_fsz,
            "window_geometry": win_geo,
            "buffer_packets": self.buffer_packets,
            "max_active_on": self.max_active_on,
            "max_active_s": self._max_active_str,
            "protocol": self.protocol,
            "selected_paths": sorted(self.selected_paths),
            "saved_apps": list(self.saved_apps),
            "duration_s": self._duration_str,
            "cycle_on_ms": self._cycle_on_str,
            "cycle_off_ms": self._cycle_off_str,
            "delay_ms": self._delay_ms_str,
            "loss_pct": self._loss_pct_str,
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

        self.title_bar = TitleBar(self)
        root_layout.addWidget(self.title_bar)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(14, 12, 14, 6)
        body_layout.setSpacing(10)
        root_layout.addWidget(body, 1)

        # ---- Top Section: Dense Process List ----
        proc_toolbar = QHBoxLayout()
        proc_toolbar.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter processes...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedHeight(26)
        self.search_input.textChanged.connect(self._render_app_list)
        proc_toolbar.addWidget(self.search_input, 1)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("FlatBtn")
        refresh_btn.setFixedHeight(26)
        refresh_btn.setCursor(Qt.PointingHandCursor)
        refresh_btn.clicked.connect(self._refresh_app_list)
        proc_toolbar.addWidget(refresh_btn)

        browse_btn = QPushButton("Browse")
        browse_btn.setObjectName("FlatBtn")
        browse_btn.setFixedHeight(26)
        browse_btn.setCursor(Qt.PointingHandCursor)
        browse_btn.clicked.connect(self._browse_app)
        proc_toolbar.addWidget(browse_btn)

        body_layout.addLayout(proc_toolbar)

        self.app_list = _ProcessList()
        self.app_list.setObjectName("ProcTable")
        self.app_list.setUniformItemSizes(True)
        self.app_list.setSpacing(0)
        self.app_list.setMinimumHeight(175)
        self.app_list.itemChanged.connect(self._on_item_changed)
        body_layout.addWidget(self.app_list, 1)

        sel_row = QHBoxLayout()
        sel_row.setContentsMargins(2, 0, 2, 0)
        sel_row.setSpacing(6)
        self.target_summary = QLabel("0 selected")
        self.target_summary.setObjectName("SelectionInfo")
        self.target_summary.setProperty("has_sel", False)
        sel_row.addWidget(self.target_summary, 1)

        if not net.is_admin():
            adm_lbl = QLabel("● Not Admin")
            adm_lbl.setStyleSheet("color: #ef4444; font-size: 11px;")
            sel_row.addWidget(adm_lbl)

        self.save_apps_btn = QPushButton("Save")
        self.save_apps_btn.setObjectName("FlatBtn")
        self.save_apps_btn.setFixedHeight(22)
        self.save_apps_btn.setCursor(Qt.PointingHandCursor)
        self.save_apps_btn.setToolTip("Save selected apps for future sessions")
        self.save_apps_btn.clicked.connect(self._save_selected_apps)
        sel_row.addWidget(self.save_apps_btn)

        self.del_apps_btn = QPushButton("Clear")
        self.del_apps_btn.setObjectName("FlatBtn")
        self.del_apps_btn.setFixedHeight(22)
        self.del_apps_btn.setCursor(Qt.PointingHandCursor)
        self.del_apps_btn.setToolTip("Clear selection and delete saved apps")
        self.del_apps_btn.clicked.connect(self._clear_saved_apps)
        sel_row.addWidget(self.del_apps_btn)

        body_layout.addLayout(sel_row)

        div1 = QFrame()
        div1.setObjectName("Divider")
        body_layout.addWidget(div1)

        # ---- Separated Strip 1: Network Controls (Protocol / Buffer / Max) ----
        net_strip = QFrame()
        net_strip.setObjectName("StripBox")
        ctrl_row1 = QHBoxLayout(net_strip)
        ctrl_row1.setContentsMargins(10, 6, 10, 6)
        ctrl_row1.setSpacing(6)

        proto_lbl = QLabel("Protocol")
        proto_lbl.setObjectName("ModeName")
        ctrl_row1.addWidget(proto_lbl)
        self._proto_btns: dict[str, QPushButton] = {}
        for val, text in (("all", "All"), ("udp", "UDP"), ("tcp", "TCP")):
            b = QPushButton(text)
            b.setObjectName("SegBtn")
            b.setCheckable(True)
            b.setFixedHeight(22)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c, v=val: self._set_protocol(v))
            ctrl_row1.addWidget(b)
            self._proto_btns[val] = b

        ctrl_row1.addStretch(1)

        buf_grp = QFrame()
        buf_grp.setObjectName("ControlGroup")
        buf_gl = QHBoxLayout(buf_grp)
        buf_gl.setContentsMargins(7, 2, 4, 2)
        buf_gl.setSpacing(6)
        buf_lbl = QLabel("Buffer")
        buf_lbl.setObjectName("ModeName")
        buf_gl.addWidget(buf_lbl)
        self.buf_btn = QPushButton()
        self.buf_btn.setObjectName("SwitchBtn")
        self.buf_btn.setCheckable(True)
        self.buf_btn.setCursor(Qt.PointingHandCursor)
        self.buf_btn.setFixedWidth(44)
        self.buf_btn.setFixedHeight(20)
        self.buf_btn.setToolTip("Packet Buffer: queue packets & burst on release")
        self.buf_btn.clicked.connect(self._on_buffer_toggled)
        buf_gl.addWidget(self.buf_btn)
        ctrl_row1.addWidget(buf_grp)

        max_grp = QFrame()
        max_grp.setObjectName("ControlGroup")
        max_gl = QHBoxLayout(max_grp)
        max_gl.setContentsMargins(7, 2, 4, 2)
        max_gl.setSpacing(5)
        max_lbl = QLabel("Max")
        max_lbl.setObjectName("ModeName")
        max_gl.addWidget(max_lbl)

        self.max_active_input = QLineEdit(self._max_active_str)
        self.max_active_input.setObjectName("NumInput")
        self.max_active_input.setFixedSize(40, 20)
        self.max_active_input.setToolTip("Auto-disable all active modes after X seconds")
        self.max_active_input.textChanged.connect(self._on_timing_changed)
        self.max_active_input.editingFinished.connect(self._on_timing_committed)
        max_gl.addWidget(self.max_active_input)

        max_unit = QLabel("s")
        max_unit.setObjectName("Muted")
        max_gl.addWidget(max_unit)

        self.max_active_btn = QPushButton()
        self.max_active_btn.setObjectName("SwitchBtn")
        self.max_active_btn.setCheckable(True)
        self.max_active_btn.setCursor(Qt.PointingHandCursor)
        self.max_active_btn.setFixedWidth(44)
        self.max_active_btn.setFixedHeight(20)
        self.max_active_btn.setToolTip("Enable/disable max active duration auto-off")
        self.max_active_btn.clicked.connect(self._on_max_active_toggled)
        max_gl.addWidget(self.max_active_btn)
        ctrl_row1.addWidget(max_grp)

        body_layout.addWidget(net_strip)

        # ---- Separated Strip 2: Overlay Controls ----
        ovl_strip = QFrame()
        ovl_strip.setObjectName("StripBox")
        ovl_row = QHBoxLayout(ovl_strip)
        ovl_row.setContentsMargins(10, 6, 10, 6)
        ovl_row.setSpacing(6)

        ovl_lbl = QLabel("Overlay")
        ovl_lbl.setObjectName("ModeName")
        ovl_row.addWidget(ovl_lbl)

        ovl_row.addStretch(1)

        dec_btn = QPushButton("−")
        dec_btn.setObjectName("FlatBtn")
        dec_btn.setFixedSize(24, 22)
        dec_btn.setCursor(Qt.PointingHandCursor)
        dec_btn.clicked.connect(lambda: self._step_overlay_scale(-0.1))
        ovl_row.addWidget(dec_btn)

        self.ovl_scale_lbl = QLabel()
        self.ovl_scale_lbl.setAlignment(Qt.AlignCenter)
        self.ovl_scale_lbl.setFixedWidth(40)
        self.ovl_scale_lbl.setStyleSheet(
            'font-family: "Consolas", "Cascadia Mono", monospace; font-size: 11px; color: #d4d4d4;'
        )
        ovl_row.addWidget(self.ovl_scale_lbl)

        inc_btn = QPushButton("+")
        inc_btn.setObjectName("FlatBtn")
        inc_btn.setFixedSize(24, 22)
        inc_btn.setCursor(Qt.PointingHandCursor)
        inc_btn.clicked.connect(lambda: self._step_overlay_scale(0.1))
        ovl_row.addWidget(inc_btn)

        ovl_row.addSpacing(4)
        self.ovl_lock_btn = QPushButton()
        self.ovl_lock_btn.setObjectName("SwitchBtn")
        self.ovl_lock_btn.setCheckable(True)
        self.ovl_lock_btn.setFixedSize(62, 22)
        self.ovl_lock_btn.setCursor(Qt.PointingHandCursor)
        self.ovl_lock_btn.setToolTip("Lock overlay (click-through in games)")
        self.ovl_lock_btn.clicked.connect(self._on_overlay_lock_toggled)
        ovl_row.addWidget(self.ovl_lock_btn)

        self.second_mon_btn = QPushButton()
        self.second_mon_btn.setObjectName("SwitchBtn")
        self.second_mon_btn.setCheckable(True)
        self.second_mon_btn.setFixedSize(68, 22)
        self.second_mon_btn.setCursor(Qt.PointingHandCursor)
        self.second_mon_btn.setToolTip(
            "2nd Monitor mode: unlock free drag-resize on overlays and move to 2nd screen"
        )
        self.second_mon_btn.clicked.connect(self._on_second_mon_toggled)
        ovl_row.addWidget(self.second_mon_btn)

        self.graphs_btn = QPushButton()
        self.graphs_btn.setObjectName("SwitchBtn")
        self.graphs_btn.setCheckable(True)
        self.graphs_btn.setFixedSize(72, 22)
        self.graphs_btn.setCursor(Qt.PointingHandCursor)
        self.graphs_btn.setToolTip("Toggle live OUT/IN packets & byte-size graphs overlay")
        self.graphs_btn.clicked.connect(self._on_traffic_overlay_toggled)
        ovl_row.addWidget(self.graphs_btn)

        body_layout.addWidget(ovl_strip)

        div2 = QFrame()
        div2.setObjectName("Divider")
        body_layout.addWidget(div2)

        # ---- Bottom Section: All 6 Modes with BOTH / OUT / IN Hotkeys ----
        hdr_grid = QGridLayout()
        hdr_grid.setContentsMargins(10, 0, 8, 0)
        hdr_grid.setHorizontalSpacing(6)

        h_mode = QLabel("MODE")
        h_mode.setObjectName("ColHeader")
        h_mode.setFixedWidth(68)
        hdr_grid.addWidget(h_mode, 0, 0)

        h_cfg = QLabel("PARAMETERS")
        h_cfg.setObjectName("ColHeader")
        hdr_grid.addWidget(h_cfg, 0, 1)

        h_ovl = QLabel("OVL")
        h_ovl.setObjectName("ColHeader")
        h_ovl.setFixedWidth(44)
        h_ovl.setAlignment(Qt.AlignCenter)
        hdr_grid.addWidget(h_ovl, 0, 2)

        for idx, title in enumerate(("BOTH", "OUT", "IN"), start=3):
            h = QLabel(title)
            h.setObjectName("ColHeader")
            h.setFixedWidth(68)
            h.setAlignment(Qt.AlignCenter)
            hdr_grid.addWidget(h, 0, idx)

        hdr_grid.setColumnStretch(1, 1)
        body_layout.addLayout(hdr_grid)

        self._mode_ui: dict[str, dict] = {}
        modes_col = QVBoxLayout()
        modes_col.setSpacing(5)

        for m in MODES:
            row_frame = QFrame()
            row_frame.setObjectName("ModeRow")
            row_frame.setProperty("active", False)
            row_frame.setFixedHeight(36)

            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(10, 0, 8, 0)
            rl.setSpacing(6)

            name_wrap = QWidget()
            name_wrap.setFixedWidth(68)
            nl = QHBoxLayout(name_wrap)
            nl.setContentsMargins(0, 0, 0, 0)
            nl.setSpacing(6)
            dot = QLabel()
            dot.setFixedSize(6, 6)
            dot.setStyleSheet("background-color: #2c2c2c; border-radius: 3px;")
            nl.addWidget(dot)
            nm = QLabel(MODE_LABELS[m])
            nm.setObjectName("ModeName")
            nl.addWidget(nm)
            nl.addStretch(1)
            rl.addWidget(name_wrap)

            param_wrap = QWidget()
            pl = QHBoxLayout(param_wrap)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(4)

            if m == "hold":
                lbl = QLabel("While held")
                lbl.setObjectName("Muted")
                pl.addWidget(lbl)
            elif m == "toggle":
                lbl = QLabel("Flip state")
                lbl.setObjectName("Muted")
                pl.addWidget(lbl)
            elif m == "timed":
                self.duration_input = QLineEdit(self._duration_str)
                self.duration_input.setObjectName("NumInput")
                self.duration_input.setFixedSize(52, 22)
                self.duration_input.textChanged.connect(self._on_timing_changed)
                self.duration_input.editingFinished.connect(self._on_timing_committed)
                pl.addWidget(self.duration_input)
                u = QLabel("s")
                u.setObjectName("Muted")
                pl.addWidget(u)
            elif m == "cycle":
                self.cycle_on_input = QLineEdit(self._cycle_on_str)
                self.cycle_on_input.setObjectName("NumInput")
                self.cycle_on_input.setFixedSize(50, 22)
                self.cycle_on_input.textChanged.connect(self._on_timing_changed)
                self.cycle_on_input.editingFinished.connect(self._on_timing_committed)
                pl.addWidget(self.cycle_on_input)
                sep = QLabel("/")
                sep.setObjectName("Muted")
                pl.addWidget(sep)
                self.cycle_off_input = QLineEdit(self._cycle_off_str)
                self.cycle_off_input.setObjectName("NumInput")
                self.cycle_off_input.setFixedSize(50, 22)
                self.cycle_off_input.textChanged.connect(self._on_timing_changed)
                self.cycle_off_input.editingFinished.connect(self._on_timing_committed)
                pl.addWidget(self.cycle_off_input)
                u_ms = QLabel("ms")
                u_ms.setObjectName("Muted")
                pl.addWidget(u_ms)
            elif m == "delay":
                self.delay_input = QLineEdit(self._delay_ms_str)
                self.delay_input.setObjectName("NumInput")
                self.delay_input.setFixedSize(54, 22)
                self.delay_input.textChanged.connect(self._on_timing_changed)
                self.delay_input.editingFinished.connect(self._on_timing_committed)
                pl.addWidget(self.delay_input)
                u = QLabel("ms")
                u.setObjectName("Muted")
                pl.addWidget(u)
            elif m == "loss":
                self.loss_input = QLineEdit(self._loss_pct_str)
                self.loss_input.setObjectName("NumInput")
                self.loss_input.setFixedSize(54, 22)
                self.loss_input.textChanged.connect(self._on_timing_changed)
                self.loss_input.editingFinished.connect(self._on_timing_committed)
                pl.addWidget(self.loss_input)
                u = QLabel("%")
                u.setObjectName("Muted")
                pl.addWidget(u)

            pl.addStretch(1)
            rl.addWidget(param_wrap, 1)

            ovl_btn = QPushButton("ON" if self.overlays[m] else "OFF")
            ovl_btn.setObjectName("OvlBtn")
            ovl_btn.setCheckable(True)
            ovl_btn.setChecked(self.overlays[m])
            ovl_btn.setCursor(Qt.PointingHandCursor)
            ovl_btn.setFixedSize(44, 24)
            ovl_btn.setToolTip(f"Show/hide {MODE_LABELS[m]} on overlay")
            ovl_btn.clicked.connect(
                lambda checked, mode=m: self._on_overlay_toggled(mode, checked)
            )
            rl.addWidget(ovl_btn)

            hk_btns: dict[str, _BindButton] = {}
            for d in DIRS:
                btn = _BindButton(
                    on_bind=lambda mode=m, dir_=d: self._capture_hotkey_for(mode, dir_),
                    on_clear=lambda mode=m, dir_=d: self._clear_hotkey_for(mode, dir_),
                )
                btn.setToolTip(
                    f"{MODE_LABELS[m]} ({d.upper()}) · Left-click: bind · Right-click or Esc: clear"
                )
                rl.addWidget(btn)
                hk_btns[d] = btn

            modes_col.addWidget(row_frame)
            self._mode_ui[m] = {
                "frame": row_frame,
                "dot": dot,
                "ovl_btn": ovl_btn,
                "hk_btns": hk_btns,
            }

        body_layout.addLayout(modes_col)

        foot_row = QHBoxLayout()
        foot_row.setContentsMargins(14, 0, 2, 2)
        foot_hint = QLabel(
            "Click BOTH / OUT / IN slot to bind · Right-click or Esc to unbind"
        )
        foot_hint.setStyleSheet("color: #484848; font-size: 10.5px;")
        foot_row.addWidget(foot_hint)
        foot_row.addStretch(1)
        grip = QSizeGrip(self)
        grip.setFixedSize(12, 12)
        foot_row.addWidget(grip)
        root_layout.addLayout(foot_row)

        self._sync_buffer_ui()
        self._sync_max_active_ui()
        self._sync_proto_ui()
        self._sync_overlay_scale_ui()
        self._sync_overlay_lock_ui()
        self._sync_second_mon_ui()
        self._sync_graphs_ui()
        self._sync_hotkey_buttons()
        self._root.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress:
            focused = QApplication.focusWidget()
            if isinstance(focused, QLineEdit):
                focused.clearFocus()
        return super().eventFilter(obj, event)

    def _sync_proto_ui(self):
        for v, btn in self._proto_btns.items():
            btn.setChecked(v == self.protocol)

    def _set_protocol(self, val: str):
        if val not in ("all", "udp", "tcp"):
            return
        self.protocol = val
        self._sync_proto_ui()
        if self.traffic_overlay_on:
            net.update_monitor_targets(list(self.selected_paths), self.protocol)
        self._save_config()
        self._reconcile_network()

    def _sync_buffer_ui(self):
        self.buf_btn.setChecked(self.buffer_packets)
        self.buf_btn.setText("ON" if self.buffer_packets else "OFF")

    def _sync_max_active_ui(self):
        self.max_active_btn.setChecked(self.max_active_on)
        self.max_active_btn.setText("ON" if self.max_active_on else "OFF")

    def _on_max_active_toggled(self, checked: bool):
        self.max_active_on = bool(checked)
        self._sync_max_active_ui()
        if self.max_active_on and (
            self._net_active or any(c["running"] for c in self._cycle_state.values())
        ):
            self._active_since = time.monotonic()
        self._save_config()

    def _sync_overlay_scale_ui(self):
        self.ovl_scale_lbl.setText(f"{round(self.overlay_scale * 100)}%")

    def _step_overlay_scale(self, delta: float):
        new_scale = max(0.7, min(2.0, round(self.overlay_scale + delta, 1)))
        if new_scale == self.overlay_scale:
            return
        self.overlay_scale = new_scale
        self._sync_overlay_scale_ui()
        if hasattr(self, "overlay"):
            self.overlay.set_scale(self.overlay_scale)
        if hasattr(self, "traffic_overlay"):
            self.traffic_overlay.set_scale(self.overlay_scale)
        self._save_config()

    def _sync_overlay_lock_ui(self):
        self.ovl_lock_btn.setChecked(self.overlay_locked)
        self.ovl_lock_btn.setText("LOCKED" if self.overlay_locked else "LOCK")

    def _on_overlay_lock_toggled(self, checked: bool):
        self.overlay_locked = bool(checked)
        self._sync_overlay_lock_ui()
        if hasattr(self, "overlay"):
            self.overlay.set_click_through(self.overlay_locked)
        if hasattr(self, "traffic_overlay"):
            self.traffic_overlay.set_click_through(self.overlay_locked)
        self._save_config()

    def _sync_second_mon_ui(self):
        self.second_mon_btn.setChecked(self.overlay_second_mon)
        self.second_mon_btn.setText("2ND MON" if not self.overlay_second_mon else "2ND ON")

    def _on_second_mon_toggled(self, checked: bool):
        self.overlay_second_mon = bool(checked)
        self._sync_second_mon_ui()
        if hasattr(self, "overlay"):
            self.overlay.set_free_resize(
                self.overlay_second_mon, self._overlay_free_size
            )
        if hasattr(self, "traffic_overlay"):
            self.traffic_overlay.set_free_resize(
                self.overlay_second_mon, self._traffic_free_size
            )
        if self.overlay_second_mon:
            screens = QApplication.screens()
            if len(screens) > 1:
                primary = QApplication.primaryScreen()
                sec = next((s for s in screens if s != primary), screens[1])
                sg = sec.availableGeometry()
                pg = primary.availableGeometry()
                if hasattr(self, "overlay") and pg.contains(self.overlay.pos()):
                    self.overlay.move(sg.left() + 40, sg.top() + 40)
                if hasattr(self, "traffic_overlay") and pg.contains(
                    self.traffic_overlay.pos()
                ):
                    self.traffic_overlay.move(sg.left() + 40, sg.top() + 210)
        self._save_config()

    def _sync_graphs_ui(self):
        self.graphs_btn.setChecked(self.traffic_overlay_on)
        self.graphs_btn.setText("GRAPHS" if not self.traffic_overlay_on else "GRAPHS ON")

    def _on_traffic_overlay_toggled(self, checked: bool):
        self.traffic_overlay_on = bool(checked)
        self._sync_graphs_ui()
        if self.traffic_overlay_on:
            net.start_monitor(list(self.selected_paths), self.protocol)
            if hasattr(self, "traffic_overlay"):
                self.traffic_overlay.show()
        else:
            net.stop_monitor()
            if hasattr(self, "traffic_overlay"):
                self.traffic_overlay.hide()
        self._save_config()

    def _sync_hotkey_buttons(self):
        for m in MODES:
            for d in DIRS:
                btn = self._mode_ui[m]["hk_btns"][d]
                if self.capturing_slot == (m, d):
                    btn.setText("...")
                    btn.setProperty("capturing", True)
                    btn.setProperty("unbound", False)
                else:
                    hk = self.hotkeys[m][d]
                    btn.setText(_hotkey_text(hk))
                    btn.setProperty("capturing", False)
                    btn.setProperty("unbound", hk is None)
                _repolish(btn)

    def _on_overlay_toggled(self, mode: str, checked: bool):
        self.overlays[mode] = bool(checked)
        btn = self._mode_ui[mode]["ovl_btn"]
        btn.setChecked(self.overlays[mode])
        btn.setText("ON" if self.overlays[mode] else "OFF")
        self._save_config()
        self._refresh_status_ui()

    def _on_buffer_toggled(self, checked: bool):
        self._reset_all_modes()
        self.buffer_packets = bool(checked)
        self._sync_buffer_ui()
        self._save_config()
        self._refresh_status_ui()

    def _on_timing_changed(self):
        self._duration_str = self.duration_input.text()
        self._cycle_on_str = self.cycle_on_input.text()
        self._cycle_off_str = self.cycle_off_input.text()
        self._delay_ms_str = self.delay_input.text()
        self._loss_pct_str = self.loss_input.text()
        self._max_active_str = self.max_active_input.text()

    def _on_timing_committed(self):
        self._on_timing_changed()
        self._save_config()
        if any(self._slot_active[(m, d)] for m in ("delay", "loss") for d in DIRS):
            self._reconcile_network()

    # ---------------- Process list & Saved Targets ----------------
    def _save_selected_apps(self):
        self.saved_apps = sorted(self.selected_paths)
        self._save_config()
        self._render_app_list()

    def _clear_saved_apps(self):
        self.saved_apps.clear()
        self.selected_paths.clear()
        if self.traffic_overlay_on:
            net.update_monitor_targets([], self.protocol)
        self._save_config()
        self._render_app_list()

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

        saved_set = set(self.saved_apps)
        items = sorted(
            self._app_map.items(),
            key=lambda kv: (
                0 if kv[0] in saved_set else (1 if kv[0] in self.selected_paths else 2),
                kv[1].lower(),
            ),
        )
        if query:
            items = [(path, name) for path, name in items if query in name.lower()]

        if not items:
            empty = QListWidgetItem(
                "No matching processes" if query else "No running processes"
            )
            empty.setFlags(Qt.NoItemFlags)
            empty.setSizeHint(QSize(0, 20))
            empty.setForeground(QColor("#555555"))
            self.app_list.addItem(empty)
        else:
            for path, name in items:
                label = f"{name}  ★" if path in saved_set else name
                item = QListWidgetItem(label)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setSizeHint(QSize(0, 20))
                checked = path in self.selected_paths
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                if checked:
                    item.setForeground(QColor("#f5f5f5"))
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
        checked = item.checkState() == Qt.Checked
        if checked:
            self.selected_paths.add(path)
            item.setForeground(QColor("#f5f5f5"))
        else:
            self.selected_paths.discard(path)
            item.setForeground(QColor("#bcbcbc"))
        self._update_target_summary()
        if self.traffic_overlay_on:
            net.update_monitor_targets(list(self.selected_paths), self.protocol)
        self._save_config()

    def _browse_app(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select target executable",
            "",
            "Executable files (*.exe);;All files (*.*)",
        )
        if not path:
            return
        path = os.path.normpath(path)
        self._app_map[path] = os.path.basename(path)
        self.selected_paths.add(path)
        if self.traffic_overlay_on:
            net.update_monitor_targets(list(self.selected_paths), self.protocol)
        self._save_config()
        self._render_app_list()

    def _update_target_summary(self):
        if self.selected_paths:
            names = sorted(
                self._app_map.get(p, os.path.basename(p)) for p in self.selected_paths
            )
            full = f"{len(names)} selected · " + ", ".join(names)
            elided = self.target_summary.fontMetrics().elidedText(
                full, Qt.ElideRight, max(200, self.width() - 240)
            )
            self.target_summary.setText(elided)
            self.target_summary.setToolTip(full)
            self.target_summary.setProperty("has_sel", True)
        else:
            self.target_summary.setText("0 selected")
            self.target_summary.setToolTip("")
            self.target_summary.setProperty("has_sel", False)
        _repolish(self.target_summary)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "target_summary"):
            self._update_target_summary()

    # ---------------- Per-(Mode, Direction) Hotkey Engine ----------------
    def _clear_hotkey_for(self, mode: str, dir_: str):
        if self.capturing_slot is not None:
            self.capturing_slot = None
        if mode == "hold" and self._slot_active[("hold", dir_)]:
            self._set_slot_active("hold", dir_, False)
        self.hotkeys[mode][dir_] = None
        self._register_hotkeys()
        self._save_config()
        self._sync_hotkey_buttons()

    def _capture_hotkey_for(self, mode: str, dir_: str):
        slot = (mode, dir_)
        if self.capturing_slot == slot:
            return
        self.capturing_slot = slot
        self._sync_hotkey_buttons()

        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            mouse.unhook_all()
        except Exception:
            pass
        with self._press_lock:
            self._bindings.clear()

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

        def finish(new_hotkey: dict | None):
            with done_lock:
                if self.capturing_slot != slot:
                    return
                self.capturing_slot = None

            if new_hotkey is not None:
                for om in MODES:
                    for od in DIRS:
                        if (om, od) != slot and _same_hotkey(
                            self.hotkeys[om][od], new_hotkey
                        ):
                            self.hotkeys[om][od] = None
                self.hotkeys[mode][dir_] = new_hotkey
            else:
                self.hotkeys[mode][dir_] = None

            cleanup()
            self._register_hotkeys()
            self._save_config()
            self._ui_queue.put(self._sync_hotkey_buttons)

        def on_key(event):
            if self.capturing_slot != slot:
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
            if name.lower() in ("esc", "escape") or vk == 0x1B:
                finish(None)
                return
            hk = {"type": "keyboard", "value": name}
            if vk:
                hk["vk"] = int(vk)
            if sc > 0:
                hk["scan_code"] = int(sc)
            finish(hk)

        def on_mouse(event):
            if self.capturing_slot != slot:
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
            while self.capturing_slot == slot and not self._stop_poller:
                for vk in list(initially_down):
                    if not (user32.GetAsyncKeyState(vk) & 0x8000):
                        initially_down.discard(vk)
                for vk in all_vks:
                    if vk in initially_down:
                        continue
                    if user32.GetAsyncKeyState(vk) & 0x8000:
                        if vk == 0x1B:
                            finish(None)
                        elif vk in VK_TO_MOUSE:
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

    def _register_hotkeys(self):
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            mouse.unhook_all()
        except Exception:
            pass

        user32 = ctypes.windll.user32
        new_bindings: dict[tuple[str, str], dict] = {}
        has_kb = False
        has_mouse = False

        for m in MODES:
            for d in DIRS:
                hk = self.hotkeys[m][d]
                if not hk:
                    continue
                htype = hk.get("type")
                val = hk.get("value")
                if htype == "mouse" and val not in MOUSE_NAMES:
                    continue
                if htype == "keyboard":
                    norm, vks, scans = _resolve_keyboard_hotkey(hk)
                    has_kb = True
                else:
                    norm = str(val)
                    vk = MOUSE_VKS.get(val)
                    vks = (vk,) if vk else ()
                    scans = frozenset()
                    has_mouse = True

                currently_down = any(
                    user32.GetAsyncKeyState(v) & 0x8000 for v in vks
                )
                new_bindings[(m, d)] = {
                    "type": htype,
                    "norm": norm,
                    "vks": vks,
                    "scans": scans,
                    "held": False,
                    "last_press": 0.0,
                    "ignore_until_release": bool(currently_down),
                }

        with self._press_lock:
            self._bindings = new_bindings
            self._bind_gen += 1

        if has_kb:
            try:
                keyboard.hook(self._on_key_event)
            except Exception:
                pass
        if has_mouse:
            try:
                mouse.hook(self._on_mouse_event)
            except Exception:
                pass

    @staticmethod
    def _matches_kb_binding(b: dict, event) -> bool:
        sc = getattr(event, "scan_code", 0) or 0
        if sc > 0 and sc in b["scans"]:
            return True
        if sc < 0 and (-sc) in b["vks"]:
            return True
        name = getattr(event, "name", None)
        if name:
            low = "i" if name == "İ" else name.lower()
            if low == b["norm"]:
                return True
        return False

    def _on_key_event(self, event):
        if self.capturing_slot is not None:
            return
        matched = []
        with self._press_lock:
            for slot, b in self._bindings.items():
                if b["type"] == "keyboard" and self._matches_kb_binding(b, event):
                    matched.append(slot)
        for mode, dir_ in matched:
            if event.event_type == keyboard.KEY_DOWN:
                self._on_slot_press(mode, dir_)
            elif event.event_type == keyboard.KEY_UP:
                self._on_slot_release(mode, dir_)

    def _on_mouse_event(self, event):
        if self.capturing_slot is not None:
            return
        if not isinstance(event, mouse.ButtonEvent):
            return
        matched = []
        with self._press_lock:
            for slot, b in self._bindings.items():
                if b["type"] == "mouse" and b["norm"] == event.button:
                    matched.append(slot)
        for mode, dir_ in matched:
            if event.event_type == mouse.DOWN:
                self._on_slot_press(mode, dir_)
            elif event.event_type == mouse.UP:
                self._on_slot_release(mode, dir_)

    def _poll_hotkey_loop(self):
        user32 = ctypes.windll.user32
        was_down: dict[tuple[str, str], bool] = {}
        last_gen = -1

        while not self._stop_poller:
            try:
                if self.capturing_slot is not None:
                    was_down.clear()
                    time.sleep(0.015)
                    continue

                with self._press_lock:
                    gen = self._bind_gen
                    snap = {slot: b["vks"] for slot, b in self._bindings.items()}

                if gen != last_gen:
                    last_gen = gen
                    was_down = {
                        slot: bool(vks)
                        and any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks)
                        for slot, vks in snap.items()
                    }
                else:
                    for slot, vks in snap.items():
                        if not vks:
                            continue
                        is_down = any(
                            user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks
                        )
                        prev = was_down.get(slot, False)
                        if is_down and not prev:
                            was_down[slot] = True
                            self._on_slot_press(slot[0], slot[1])
                        elif not is_down and prev:
                            was_down[slot] = False
                            self._on_slot_release(slot[0], slot[1])
                        elif not is_down:
                            with self._press_lock:
                                b = self._bindings.get(slot)
                                if b and b["ignore_until_release"]:
                                    b["ignore_until_release"] = False
            except Exception:
                pass
            time.sleep(0.01)

    def _on_slot_press(self, mode: str, dir_: str):
        slot = (mode, dir_)
        with self._press_lock:
            b = self._bindings.get(slot)
            if not b or b["ignore_until_release"] or b["held"]:
                return
            now = time.monotonic()
            if now - b["last_press"] < MIN_PRESS_INTERVAL:
                return
            b["last_press"] = now
            b["held"] = True

        if not self.selected_paths:
            self._ui_queue.put(self._warn_no_app)
            return

        if mode == "hold":
            self._set_slot_active("hold", dir_, True)
        elif mode == "toggle":
            self._set_slot_active("toggle", dir_, not self._slot_active[slot])
        elif mode == "timed":
            self._trigger_timed(dir_)
        elif mode == "cycle":
            self._toggle_cycle(dir_)
        elif mode in ("delay", "loss"):
            self._set_slot_active(mode, dir_, not self._slot_active[slot])

    def _on_slot_release(self, mode: str, dir_: str):
        slot = (mode, dir_)
        with self._press_lock:
            b = self._bindings.get(slot)
            if not b:
                return
            if b["ignore_until_release"]:
                b["ignore_until_release"] = False
                return
            if not b["held"]:
                return
            b["held"] = False

        if mode == "hold":
            self._set_slot_active("hold", dir_, False)

    # ---------------- Simultaneous Mode & Per-Direction Network Engine ----------------
    def _set_slot_active(self, mode: str, dir_: str, active: bool):
        was_any = any(self._slot_active[(mode, d)] for d in DIRS)
        self._slot_active[(mode, dir_)] = active
        if active and not was_any:
            self._mode_start_time[mode] = time.monotonic()
        self._reconcile_network()

    def _trigger_timed(self, dir_: str):
        if self._slot_active[("timed", dir_)]:
            self._timed_gen[dir_] += 1
            self._set_slot_active("timed", dir_, False)
            return

        try:
            dur = max(0.1, float(self._duration_str.replace(",", ".")))
        except ValueError:
            dur = 5.0

        self._timed_gen[dir_] += 1
        my_gen = self._timed_gen[dir_]
        self._set_slot_active("timed", dir_, True)

        def _wait_and_end():
            time.sleep(dur)
            if self._timed_gen[dir_] == my_gen and self._slot_active[("timed", dir_)]:
                self._set_slot_active("timed", dir_, False)

        threading.Thread(target=_wait_and_end, daemon=True).start()

    def _toggle_cycle(self, dir_: str):
        cs = self._cycle_state[dir_]
        if cs["running"]:
            cs["running"] = False
            cs["cut"] = False
            cs["stop"].set()
            self._reconcile_network()
            return

        try:
            on_ms = max(1, int(float(self._cycle_on_str.replace(",", "."))))
        except ValueError:
            on_ms = 3000
        try:
            off_ms = max(1, int(float(self._cycle_off_str.replace(",", "."))))
        except ValueError:
            off_ms = 2000

        cs["stop"].clear()
        cs["running"] = True
        self._mode_start_time["cycle"] = time.monotonic()
        threading.Thread(
            target=self._cycle_loop,
            args=(dir_, on_ms / 1000.0, off_ms / 1000.0),
            daemon=True,
        ).start()

    def _cycle_loop(self, dir_: str, on_s: float, off_s: float):
        cs = self._cycle_state[dir_]
        ev = cs["stop"]
        while not ev.is_set():
            cs["cut"] = True
            self._mode_start_time["cycle"] = time.monotonic()
            self._reconcile_network()
            if ev.wait(on_s):
                break
            cs["cut"] = False
            self._mode_start_time["cycle"] = time.monotonic()
            self._reconcile_network()
            if ev.wait(off_s):
                break
        cs["cut"] = False
        cs["running"] = False
        self._reconcile_network()

    def _reset_all_modes(self):
        for d in DIRS:
            self._timed_gen[d] += 1
            cs = self._cycle_state[d]
            cs["running"] = False
            cs["cut"] = False
            cs["stop"].set()
        for key in self._slot_active:
            self._slot_active[key] = False
        self._reconcile_network()

    def _parsed_delay_val(self) -> int:
        try:
            return max(0, int(float(self._delay_ms_str.replace(",", "."))))
        except ValueError:
            return 150

    def _parsed_loss_val(self) -> float:
        try:
            return max(0.0, min(100.0, float(self._loss_pct_str.replace(",", "."))))
        except ValueError:
            return 25.0

    def _parsed_max_active_s(self) -> float:
        try:
            return max(0.2, float(self._max_active_str.replace(",", ".")))
        except ValueError:
            return 12.0

    def _compute_dir_specs(self) -> tuple[dict, dict]:
        def _cut_for(side: str) -> bool:
            return (
                self._slot_active[("hold", "both")]
                or self._slot_active[("hold", side)]
                or self._slot_active[("toggle", "both")]
                or self._slot_active[("toggle", side)]
                or self._slot_active[("timed", "both")]
                or self._slot_active[("timed", side)]
                or (self._cycle_state["both"]["running"] and self._cycle_state["both"]["cut"])
                or (self._cycle_state[side]["running"] and self._cycle_state[side]["cut"])
            )

        d_val = self._parsed_delay_val()
        l_val = self._parsed_loss_val()

        out_spec = {
            "cut": _cut_for("out"),
            "buffer": self.buffer_packets,
            "delay_ms": d_val
            if (self._slot_active[("delay", "both")] or self._slot_active[("delay", "out")])
            else 0,
            "loss_pct": l_val
            if (self._slot_active[("loss", "both")] or self._slot_active[("loss", "out")])
            else 0.0,
        }
        in_spec = {
            "cut": _cut_for("in"),
            "buffer": self.buffer_packets,
            "delay_ms": d_val
            if (self._slot_active[("delay", "both")] or self._slot_active[("delay", "in")])
            else 0,
            "loss_pct": l_val
            if (self._slot_active[("loss", "both")] or self._slot_active[("loss", "in")])
            else 0.0,
        }
        return out_spec, in_spec

    def _reconcile_network(self):
        out_spec, in_spec = self._compute_dir_specs()
        want_any = any(
            s["cut"] or s["delay_ms"] > 0 or s["loss_pct"] > 0.0
            for s in (out_spec, in_spec)
        )

        with self._net_lock:
            if want_any and not self.selected_paths:
                for key in self._slot_active:
                    self._slot_active[key] = False
                for cs in self._cycle_state.values():
                    cs["running"] = False
                    cs["cut"] = False
                    cs["stop"].set()
                self._net_active = False
                self._ui_queue.put(self._warn_no_app)
                self._ui_queue.put(self._refresh_status_ui)
                return

            if want_any:
                try:
                    net.apply_state(
                        list(self.selected_paths),
                        out_spec=out_spec,
                        in_spec=in_spec,
                        protocol=self.protocol,
                    )
                    self._net_active = True
                    if self._active_since is None:
                        self._active_since = time.monotonic()
                except Exception as exc:
                    for key in self._slot_active:
                        self._slot_active[key] = False
                    for cs in self._cycle_state.values():
                        cs["running"] = False
                        cs["cut"] = False
                        cs["stop"].set()
                    self._net_active = False
                    self._active_since = None
                    msg = str(exc)
                    self._ui_queue.put(
                        lambda m=msg: QMessageBox.critical(
                            self, "Network Engine Error", m
                        )
                    )
            else:
                self._net_active = False
                if not any(c["running"] for c in self._cycle_state.values()):
                    self._active_since = None
                try:
                    net.restore_apps()
                except Exception:
                    pass

        self._ui_queue.put(self._refresh_status_ui)

    def _warn_no_app(self):
        QMessageBox.warning(
            self,
            "No Target Selected",
            "Select at least one target process before triggering a mode.",
        )

    def _mode_row_info(self) -> dict[str, tuple[str, str, str]]:
        """Returns mode -> (state_prop, state_text, dot_color) for UI & Overlay."""
        info: dict[str, tuple[str, str, str]] = {}
        d_val = self._parsed_delay_val()
        l_val = self._parsed_loss_val()

        for m in MODES:
            if m == "cycle":
                out_c = self._cycle_state["both"]["cut"] or self._cycle_state["out"]["cut"]
                in_c = self._cycle_state["both"]["cut"] or self._cycle_state["in"]["cut"]
                any_run = any(c["running"] for c in self._cycle_state.values())
                if not any_run:
                    info[m] = ("off", "OFF", "#22c55e")
                elif out_c or in_c:
                    pref = "" if (out_c and in_c) else ("OUT " if out_c else "IN ")
                    dkey = "both" if (out_c and in_c) else ("out" if out_c else "in")
                    if self.buffer_packets:
                        info[m] = (
                            "buffer",
                            f"{pref}BUF {net.buffered_count(dkey)}p",
                            "#f59e0b",
                        )
                    else:
                        info[m] = ("cut", f"{pref}CUT", "#ef4444")
                else:
                    info[m] = ("wait", "WAIT", "#888888")
                continue

            out_on = self._slot_active[(m, "both")] or self._slot_active[(m, "out")]
            in_on = self._slot_active[(m, "both")] or self._slot_active[(m, "in")]
            if not out_on and not in_on:
                info[m] = ("off", "OFF", "#22c55e")
                continue

            pref = "" if (out_on and in_on) else ("OUT " if out_on else "IN ")
            dkey = "both" if (out_on and in_on) else ("out" if out_on else "in")
            if m == "delay":
                info[m] = ("delay", f"{pref}{d_val}ms", "#38bdf8")
            elif m == "loss":
                info[m] = ("loss", f"{pref}{l_val:g}%", "#f97316")
            elif self.buffer_packets:
                info[m] = (
                    "buffer",
                    f"{pref}BUF {net.buffered_count(dkey)}p",
                    "#f59e0b",
                )
            else:
                info[m] = ("cut", f"{pref}CUT", "#ef4444")

        return info

    def _refresh_status_ui(self):
        out_spec, in_spec = self._compute_dir_specs()
        self.title_bar.set_status(out_spec, in_spec)
        row_info = self._mode_row_info()

        for m in MODES:
            st_prop, _st_txt, dot_col = row_info[m]
            ui = self._mode_ui[m]
            is_active = st_prop != "off"
            col = dot_col if is_active else "#2c2c2c"
            ui["dot"].setStyleSheet(f"background-color: {col}; border-radius: 3px;")
            if ui["frame"].property("active") != is_active:
                ui["frame"].setProperty("active", is_active)
                _repolish(ui["frame"])

        if hasattr(self, "overlay"):
            self.overlay.sync(self.overlays, row_info, self._mode_start_time)

    def closeEvent(self, event):
        self.on_close()
        event.accept()

    def on_close(self):
        if self._closed:
            return
        self._closed = True
        self._stop_poller = True
        self._reset_all_modes()
        self._queue_timer.stop()
        self._tick_timer.stop()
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
        try:
            self.traffic_overlay.close()
        except Exception:
            pass


def main():
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NetCutter.App")
    except Exception:
        pass
    qt_app = QApplication(sys.argv)
    qt_app.setStyleSheet(APP_QSS)
    qt_app.setFont(QFont("Segoe UI", 9))

    ico_path = _resource_path("netcutter.ico")
    icon = QIcon(ico_path) if os.path.isfile(ico_path) else QIcon()
    if not icon.isNull():
        qt_app.setWindowIcon(icon)

    win = App()
    if not icon.isNull():
        win.setWindowIcon(icon)
    win.show()
    sys.exit(qt_app.exec())


if __name__ == "__main__":
    main()
