# chatai.py - ChatAI widget for the Windows taskbar (PySide6 + QtWebEngine)
# Run silently with:  pythonw.exe chatai.py
import os
import re
import sys
import time
import ctypes
import winreg
import traceback
from ctypes import wintypes

from PySide6.QtCore import (
    Qt, QUrl, QTimer, QSettings, QSize, QRect, QPoint, QByteArray, QEvent,
    QStandardPaths, QVariantAnimation, QEasingCurve,
)
from PySide6.QtGui import (
    QIcon, QPixmap, QPainter, QAction, QActionGroup, QRegion, QPainterPath,
    QColor, QGuiApplication, QKeySequence, QShortcut,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QPushButton,
    QMenu, QSystemTrayIcon, QLabel, QStackedWidget,
)
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
APP_NAME = "ChatAI"
SHOW_TRAY_ICON = True          # regular tray icon with the same menu
PATCH_UA = True                # strip "QtWebEngine/x.y" from the user agent

SERVICES = {
    "ChatGPT": "https://chatgpt.com/",
    "Claude": "https://claude.ai/new",
    "Gemini": "https://gemini.google.com/app",
    "Z.ai": "https://chat.z.ai/",
    "Arena": "https://arena.ai/",          # fallback: https://lmarena.ai/
}

AUTO_FREE_CHOICES = [(0, "Off"), (5, "After 5 min"), (15, "After 15 min"), (30, "After 30 min")]

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


# ----------------------------------------------------------------------------
# Crash log (useful with pythonw, where there is no console)
# ----------------------------------------------------------------------------
def install_crash_log():
    def hook(t, v, tb):
        try:
            d = os.path.join(os.environ.get("APPDATA", "."), "ChatAI")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "error.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("[%Y-%m-%d %H:%M:%S]\n"))
                traceback.print_exception(t, v, tb, file=f)
        except Exception:
            pass
    sys.excepthook = hook


# ----------------------------------------------------------------------------
# Win32 helpers
# ----------------------------------------------------------------------------
user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
kernel32 = ctypes.windll.kernel32

user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
GW_HWNDPREV = 3

NATIVE_ROUND = sys.getwindowsversion().build >= 22000   # Windows 11


def dwm_set(hwnd, attr, value):
    try:
        v = ctypes.c_int(value)
        dwmapi.DwmSetWindowAttribute(wintypes.HWND(int(hwnd)), attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


def taskbar_is_light():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False


_mutex = None


def already_running():
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, "Local\\ChatAI_SingleInstance")
    return ctypes.get_last_error() == 183 or ctypes.GetLastError() == 183


def taskbar_geometry():
    """Return ((l,t,r,b) of Shell_TrayWnd, (l,t,r,b) of TrayNotifyWnd or None) in physical px."""
    tray = user32.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        return None
    r = wintypes.RECT()
    if not user32.GetWindowRect(tray, ctypes.byref(r)):
        return None
    tray_rect = (r.left, r.top, r.right, r.bottom)
    notify = user32.FindWindowExW(tray, None, "TrayNotifyWnd", None)
    n_rect = None
    if notify:
        nr = wintypes.RECT()
        if user32.GetWindowRect(notify, ctypes.byref(nr)):
            n_rect = (nr.left, nr.top, nr.right, nr.bottom)
    return tray_rect, n_rect


# ----------------------------------------------------------------------------
# Autostart
# ----------------------------------------------------------------------------
def launch_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    return f'"{exe}" "{os.path.abspath(__file__)}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(on):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
    except OSError:
        pass


# ----------------------------------------------------------------------------
# Icon
# ----------------------------------------------------------------------------
# Chat bubble with a sparkle cut out (even-odd fill), transparent background.
ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<path fill="{COLOR}" fill-rule="evenodd" d="
M14 8 H50 A8 8 0 0 1 58 16 V38 A8 8 0 0 1 50 46 H30 L18 57 V46 H14 A8 8 0 0 1 6 38 V16 A8 8 0 0 1 14 8 Z
M32 14 C33.5 22 36 24.5 44 26.5 C36 28.5 33.5 31 32 39 C30.5 31 28 28.5 20 26.5 C28 24.5 30.5 22 32 14 Z"/>
</svg>"""


def base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def make_icon(light):
    for name in ("icon.svg", "icon.png", "icon.ico"):
        p = os.path.join(base_dir(), name)
        if os.path.exists(p):
            return QIcon(p)
    color = "#1a1a1a" if light else "#ffffff"
    svg = QByteArray(ICON_SVG.replace("{COLOR}", color).encode("utf-8"))
    renderer = QSvgRenderer(svg)
    icon = QIcon()
    for s in (16, 20, 24, 32, 40, 48, 64):
        pm = QPixmap(s, s)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p)
        p.end()
        icon.addPixmap(pm)
    return icon


# ----------------------------------------------------------------------------
# Styles
# ----------------------------------------------------------------------------
MENU_QSS = """
QMenu { background:#2b2b2b; color:#eeeeee; border:1px solid #444; padding:4px; }
QMenu::item { padding:6px 22px; border-radius:4px; }
QMenu::item:selected { background:#3d4a6b; }
QMenu::item:disabled { color:#777; }
QMenu::separator { height:1px; background:#444; margin:4px 8px; }
"""

POPUP_QSS = MENU_QSS + """
#root { background:#1e1e1e; }
#header { background:#262626; border-bottom:1px solid #333; }
#placeholder { background:#1e1e1e; }
QLabel { color:#cfcfcf; font-size:13px; }
QPushButton { background:transparent; border:none; border-radius:6px; color:#e6e6e6;
              font-size:15px; padding:4px 8px; }
QPushButton:hover { background:#3a3a3a; }
QPushButton:checked { background:#3d4a6b; }
QPushButton::menu-indicator { image:none; width:0px; }
#close:hover { background:#c0392b; }
#loadbtn { background:#3d4a6b; font-size:13px; padding:8px 18px; }
#loadbtn:hover { background:#4b5b82; }
QComboBox { background:#333; color:#eee; border:1px solid #444; border-radius:6px; padding:3px 10px; }
QComboBox::drop-down { border:none; width:18px; }
QComboBox QAbstractItemView { background:#2b2b2b; color:#eee; border:1px solid #444;
                              selection-background-color:#3d4a6b; outline:0; }
"""


# ----------------------------------------------------------------------------
# Web view (with login-popup support)
# ----------------------------------------------------------------------------
class ChatView(QWebEngineView):
    def __init__(self, profile, parent=None):
        super().__init__(parent)
        self._profile = profile
        self.popups = []
        page = QWebEnginePage(profile, self)
        page.setBackgroundColor(QColor("#1e1e1e"))
        page.settings().setAttribute(QWebEngineSettings.JavascriptCanAccessClipboard, True)
        page.settings().setAttribute(QWebEngineSettings.JavascriptCanOpenWindows, True)
        self.setPage(page)

    def createWindow(self, wtype):
        v = ChatView(self._profile, self.window())
        v.setWindowFlags(Qt.Window)
        v.setWindowTitle("Sign in")
        v.resize(520, 720)
        v.setAttribute(Qt.WA_DeleteOnClose)
        v.page().windowCloseRequested.connect(v.close)
        v.destroyed.connect(lambda *_, v=v: self._drop(v))
        self.popups.append(v)
        v.show()
        return v

    def _drop(self, v):
        self.popups = [p for p in self.popups if p is not v]

    def has_popups(self):
        for p in self.popups:
            try:
                if p.isVisible():
                    return True
            except RuntimeError:
                pass
        return False

    def close_popups(self):
        for p in list(self.popups):
            try:
                p.close()
            except RuntimeError:
                pass
        self.popups = []


# ----------------------------------------------------------------------------
# Resize handle (left / top / top-left)
# ----------------------------------------------------------------------------
class EdgeHandle(QWidget):
    def __init__(self, popup, edges, cursor):
        super().__init__(popup)
        self.popup = popup
        self.edges = edges
        self.setCursor(cursor)
        self._start = None
        self._w0 = self._h0 = 0

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._start = e.globalPosition().toPoint()
            self._w0, self._h0 = self.popup.width(), self.popup.height()

    def mouseMoveEvent(self, e):
        if self._start is None:
            return
        d = e.globalPosition().toPoint() - self._start
        w = self._w0 - d.x() if "l" in self.edges else self._w0
        h = self._h0 - d.y() if "t" in self.edges else self._h0
        self.popup.resize_anchored(w, h)

    def mouseReleaseEvent(self, e):
        if self._start is not None:
            self._start = None
            self.popup.save_size()


# ----------------------------------------------------------------------------
# Header
# ----------------------------------------------------------------------------
class Header(QWidget):
    HEIGHT = 40

    def __init__(self, popup):
        super().__init__(popup)
        self.popup = popup
        self.setObjectName("header")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(self.HEIGHT)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(2)
        lay.addStretch(1)

        self.free_btn = QPushButton("🧹")
        self.free_btn.setToolTip("Free memory")
        self.free_menu = QMenu(self.free_btn)
        self.free_menu.aboutToShow.connect(lambda: popup.populate_free_menu(self.free_menu))
        self.free_btn.setMenu(self.free_menu)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setToolTip("Pin: keep open when clicking outside")
        self.pin_btn.toggled.connect(popup.set_pinned)

        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("close")
        self.close_btn.setToolTip("Close (free memory and hide)")
        self.close_btn.clicked.connect(lambda *_: popup.close_and_free())

        for b in (self.free_btn, self.pin_btn, self.close_btn):
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            lay.addWidget(b)

        # Exactly centered: not part of the layout, positioned manually.
        self.combo = QComboBox(self)
        self.combo.setFixedSize(150, 28)
        self.combo.addItems(list(SERVICES))
        self.combo.raise_()

    def _center_combo(self):
        self.combo.move((self.width() - self.combo.width()) // 2,
                        (self.height() - self.combo.height()) // 2)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._center_combo()

    def showEvent(self, e):
        super().showEvent(e)
        self._center_combo()


# ----------------------------------------------------------------------------
# Main popup window
# ----------------------------------------------------------------------------
class ChatPopup(QWidget):
    MARGIN = 8
    RADIUS = 12
    EDGE = 6
    MIN_W, MIN_H = 320, 400
    ANIMATE = True          # set False to disable slide up / slide down
    ANIM_MS = 220           # slide-up duration
    HIDE_MS = 180           # slide-down duration

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle(APP_NAME)
        self.setObjectName("root")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(POPUP_QSS)

        self.settings = QSettings("ChatAI", "ChatAI")
        self.pinned = self.settings.value("pinned", False, type=bool)
        svc = self.settings.value("service", "ChatGPT")
        self.current = svc if svc in SERVICES else "ChatGPT"
        self.autofree = self.settings.value("autofree", 0, type=int)

        self.views = {}
        self.last_used = {}
        self.manual_freed = set()
        self.last_autohide = 0.0
        self._anchoring = False
        self._animating = False      # a slide (up or down) is running
        self._hiding = False         # the running slide is a slide-down
        self._hide_auto = False      # hide was triggered by click-outside
        self._free_after_hide = False
        self._clip = None
        self._dwm_done = False
        self._quitting = False
        self._slide_down = False

        self._init_profile()
        self._build_ui()

        # slide animation (shared by show and hide)
        self.anim = QVariantAnimation(self)
        self.anim.valueChanged.connect(self.on_anim_step)
        self.anim.finished.connect(self.end_slide)

        self.resize(self.load_size())

        QShortcut(QKeySequence("Esc"), self, activated=lambda: self.slide_hide())

        self.free_timer = QTimer(self)
        self.free_timer.timeout.connect(self.auto_free_tick)
        self.free_timer.start(30_000)

        QGuiApplication.primaryScreen().availableGeometryChanged.connect(self._screen_changed)

    # ---- setup ------------------------------------------------------------
    def _init_profile(self):
        self.profile = QWebEngineProfile("chatai_profile", self)
        base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
        self.profile.setPersistentStoragePath(os.path.join(base, "storage"))
        self.profile.setCachePath(os.path.join(base, "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        if PATCH_UA:
            ua = self.profile.httpUserAgent()
            self.profile.setHttpUserAgent(re.sub(r"\s*QtWebEngine/\S+", "", ua))

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.header = Header(self)
        lay.addWidget(self.header)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        # placeholder page (shown when a service was freed manually)
        self.placeholder = QWidget()
        self.placeholder.setObjectName("placeholder")
        self.placeholder.setAttribute(Qt.WA_StyledBackground, True)
        pl = QVBoxLayout(self.placeholder)
        pl.addStretch(1)
        self.ph_label = QLabel("")
        self.ph_label.setAlignment(Qt.AlignCenter)
        pl.addWidget(self.ph_label)
        self.load_btn = QPushButton("Load")
        self.load_btn.setObjectName("loadbtn")
        self.load_btn.setCursor(Qt.PointingHandCursor)
        self.load_btn.clicked.connect(lambda *_: self.load_current())
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.load_btn)
        row.addStretch(1)
        pl.addLayout(row)
        pl.addStretch(1)
        self.stack.addWidget(self.placeholder)

        # header wiring
        self.header.combo.blockSignals(True)
        self.header.combo.setCurrentText(self.current)
        self.header.combo.blockSignals(False)
        self.header.combo.currentTextChanged.connect(self.switch_service)
        self.header.pin_btn.blockSignals(True)
        self.header.pin_btn.setChecked(self.pinned)
        self.header.pin_btn.blockSignals(False)

        # resize handles
        self.h_left = EdgeHandle(self, "l", Qt.SizeHorCursor)
        self.h_top = EdgeHandle(self, "t", Qt.SizeVerCursor)
        self.h_corner = EdgeHandle(self, "lt", Qt.SizeFDiagCursor)

    # ---- geometry ---------------------------------------------------------
    def work_area(self):
        return QGuiApplication.primaryScreen().availableGeometry()

    def target_pos(self):
        wa = self.work_area()
        return QPoint(wa.right() + 1 - self.width() - self.MARGIN,
                      wa.bottom() + 1 - self.height() - self.MARGIN)

    def offscreen_pos(self):
        """Resting place below the work area (hidden behind the taskbar edge)."""
        return QPoint(self.target_pos().x(), self.work_area().bottom() + 1)

    def anchor_to_corner(self):
        p = self.target_pos()
        if self.pos() != p:
            self._anchoring = True
            self.move(p)
            self._anchoring = False

    def load_size(self):
        v = self.settings.value("size")
        w, h = 420, 640
        if isinstance(v, QSize):
            w, h = v.width(), v.height()
        elif isinstance(v, str):
            try:
                a, b = re.findall(r"\d+", v)[:2]
                w, h = int(a), int(b)
            except Exception:
                pass
        return self._clamp(w, h)

    def _clamp(self, w, h):
        wa = self.work_area()
        w = max(self.MIN_W, min(w, wa.width() - 2 * self.MARGIN))
        h = max(self.MIN_H, min(h, wa.height() - 2 * self.MARGIN))
        return QSize(w, h)

    def save_size(self):
        self.settings.setValue("size", QSize(self.width(), self.height()))

    def resize_anchored(self, w, h):
        if self._animating:
            return
        s = self._clamp(w, h)
        wa = self.work_area()
        x = wa.right() + 1 - s.width() - self.MARGIN
        y = wa.bottom() + 1 - s.height() - self.MARGIN
        self._anchoring = True
        self.setGeometry(x, y, s.width(), s.height())
        self._anchoring = False

    def _screen_changed(self, *_):
        if self.isVisible() and not self._animating:
            self.anchor_to_corner()

    def update_mask(self):
        w, h = self.width(), self.height()
        clipping = self._animating and self._clip is not None and self._clip < h
        if NATIVE_ROUND:
            if clipping:
                self.setMask(QRegion(0, 0, w, max(1, self._clip)))
            else:
                self.clearMask()
            return
        path = QPainterPath()
        path.addRoundedRect(0, 0, w, h, self.RADIUS, self.RADIUS)
        region = QRegion(path.toFillPolygon().toPolygon())
        if clipping:
            region = region.intersected(QRegion(0, 0, w, max(1, self._clip)))
        self.setMask(region)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w, h, E = self.width(), self.height(), self.EDGE
        self.h_left.setGeometry(0, E, E, max(0, h - E))
        self.h_top.setGeometry(E, 0, max(0, w - E), E)
        self.h_corner.setGeometry(0, 0, E, E)
        for hd in (self.h_left, self.h_top, self.h_corner):
            hd.raise_()
        self.update_mask()
        if self.isVisible() and not self._animating:
            self.anchor_to_corner()

    def moveEvent(self, e):
        super().moveEvent(e)
        if self.isVisible() and not self._anchoring and not self._animating:
            QTimer.singleShot(0, self.anchor_to_corner)

    def showEvent(self, e):
        super().showEvent(e)
        if not self._dwm_done:
            self._dwm_done = True
            if NATIVE_ROUND:
                hwnd = int(self.winId())
                dwm_set(hwnd, 33, 2)            # DWMWA_WINDOW_CORNER_PREFERENCE = ROUND
                dwm_set(hwnd, 34, 0x003A3A3A)   # DWMWA_BORDER_COLOR

    # ---- slide animation --------------------------------------------------
    def _move_raw(self, pos):
        self._anchoring = True
        self.move(pos)
        self._anchoring = False

    def _below_taskbar(self):
        """Put this window right under the taskbar in the topmost band."""
        try:
            tray = user32.FindWindowW("Shell_TrayWnd", None)
            if tray:
                user32.SetWindowPos(wintypes.HWND(int(self.winId())), tray, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:
            pass

    def _restore_topmost(self):
        try:
            user32.SetWindowPos(wintypes.HWND(int(self.winId())), HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:
            pass

    def _start_slide(self, start, end, easing, ms):
        self.anim.stop()
        self._slide_down = end.y() > start.y()
        self.anim.setDuration(ms)
        self.anim.setEasingCurve(easing)
        self.anim.setStartValue(start)
        self.anim.setEndValue(end)
        self._animating = True
        self._below_taskbar()          # taskbar draws over us while sliding
        self.on_anim_step(start)
        self.anim.start()

    def on_anim_step(self, pos):
        pos = QPoint(pos)
        visible = self.work_area().bottom() + 1 - pos.y()
        clip = max(1, min(self.height(), visible))
        if self._slide_down:
            # shrink the mask first, then move: never shows anything below the work area
            self._clip = clip
            self.update_mask()
            self._move_raw(pos)
        else:
            # move first, then grow the mask
            self._move_raw(pos)
            self._clip = clip
            self.update_mask()

    def end_slide(self):
        if self._hiding:
            self._real_hide()
            return
        self._animating = False
        self._clip = None
        self.anchor_to_corner()
        self.update_mask()
        self._restore_topmost()

    # ---- open / hide ------------------------------------------------------
    def _activate(self):
        self.raise_()
        self.activateWindow()
        try:
            user32.SetForegroundWindow(int(self.winId()))
        except Exception:
            pass
        w = self.stack.currentWidget()
        if w is not None:
            w.setFocus()

    def open_popup(self):
        if self.isVisible():
            if self._hiding:
                # changed our mind mid slide-down: slide back up from here
                self._hiding = False
                self._free_after_hide = False
                self._hide_auto = False
                self._start_slide(self.pos(), self.target_pos(),
                                  QEasingCurve.OutCubic, self.ANIM_MS)
            self._activate()
            return

        self.show_service(self.current)
        final = self.target_pos()
        if self.ANIMATE:
            start = self.offscreen_pos()
            self._hiding = False
            self._animating = True
            self._clip = 1
            self.update_mask()
            self._anchoring = True
            self.move(start)
            self._anchoring = False
            self.show()
            self._activate()
            self._start_slide(start, final, QEasingCurve.OutCubic, self.ANIM_MS)
        else:
            self._anchoring = True
            self.move(final)
            self._anchoring = False
            self.show()
            self._activate()

    def slide_hide(self, auto=False):
        """Hide with a slide-down. Every normal hide path goes through here."""
        if not self.isVisible() or self._hiding:
            return
        if not self.ANIMATE or self._quitting:
            self._hide_auto = auto
            self._real_hide()
            return
        self._hiding = True
        self._hide_auto = auto
        self._clip = self.height()
        self._start_slide(self.pos(), self.offscreen_pos(), QEasingCurve.InCubic, self.HIDE_MS)

    def _real_hide(self):
        """Actually hide the window (after the slide-down, or immediately)."""
        self.anim.stop()
        self._hiding = False
        self._animating = False
        self._clip = None
        QWidget.hide(self)
        if self._hide_auto:
            self.last_autohide = time.monotonic()
        self._hide_auto = False
        if self._free_after_hide:
            self._free_after_hide = False
            self._free_everything()

    def hideEvent(self, e):
        # also covers hides that bypass slide_hide
        self.anim.stop()
        self._hiding = False
        self._animating = False
        self._clip = None
        self.update_mask()
        super().hideEvent(e)

    def toggle_popup(self):
        if self.isVisible():
            if not self._hiding:
                self.slide_hide()
        elif time.monotonic() - self.last_autohide > 0.35:
            self.open_popup()

    # ---- click outside / focus -------------------------------------------
    def changeEvent(self, e):
        if e.type() == QEvent.ActivationChange and not self.isActiveWindow():
            QTimer.singleShot(60, self.maybe_autohide)
        super().changeEvent(e)

    def maybe_autohide(self):
        if not self.isVisible() or self._hiding or self.pinned or self.isActiveWindow():
            return
        if QApplication.activePopupWidget() or QApplication.activeModalWidget():
            return
        aw = QApplication.activeWindow()
        if aw is not None and aw is not self:      # login popup or own dialog
            return
        v = self.views.get(self.current)
        if v is not None and v.has_popups():
            return
        self.last_autohide = time.monotonic()
        self.slide_hide(auto=True)

    def set_pinned(self, on):
        self.pinned = bool(on)
        self.settings.setValue("pinned", self.pinned)

    # ---- close / quit -----------------------------------------------------
    def _free_everything(self):
        for name in list(self.views):
            self.free_service(name, manual=False, refresh=False)
        self.manual_freed.clear()

    def close_and_free(self):
        """✕ / Alt+F4: slide down, then free every service."""
        if self.isVisible():
            self._free_after_hide = True
            self.slide_hide()
        else:
            self._free_everything()

    def closeEvent(self, e):
        if self._quitting:
            e.accept()
            return
        e.ignore()
        self.close_and_free()

    def quit_app(self):
        self._quitting = True
        self._free_after_hide = False
        self._free_everything()
        self._real_hide()
        QApplication.quit()

    # ---- services / memory ------------------------------------------------
    def switch_service(self, name):
        if name not in SERVICES:
            return
        self.current = name
        self.settings.setValue("service", name)
        self.show_service(name)

    def show_service(self, name):
        if name in self.manual_freed:
            self.ph_label.setText(f"{name} was freed to save memory.")
            self.load_btn.setText(f"Load {name}")
            self.stack.setCurrentWidget(self.placeholder)
            return
        view = self.views.get(name)
        if view is None:
            view = ChatView(self.profile)
            view.setUrl(QUrl(SERVICES[name]))
            self.views[name] = view
            self.stack.addWidget(view)
        self.last_used[name] = time.monotonic()
        self.stack.setCurrentWidget(view)

    def load_current(self):
        self.manual_freed.discard(self.current)
        self.show_service(self.current)

    def free_service(self, name, manual=True, refresh=True):
        view = self.views.pop(name, None)
        if view is not None:
            view.close_popups()
            self.stack.removeWidget(view)
            view.stop()
            view.deleteLater()
            if manual:
                self.manual_freed.add(name)
        if refresh and name == self.current:
            self.show_service(self.current)

    def free_all_and_clear(self):
        for name in list(self.views):
            self.free_service(name, manual=True, refresh=False)
        self.profile.clearHttpCache()
        self.show_service(self.current)

    def set_autofree(self, minutes):
        self.autofree = minutes
        self.settings.setValue("autofree", minutes)

    def auto_free_tick(self):
        now = time.monotonic()
        if self.isVisible() and self.current in self.views:
            self.last_used[self.current] = now
        if self.autofree <= 0:
            return
        limit = self.autofree * 60
        for name in list(self.views):
            if self.isVisible() and name == self.current:
                continue
            if self.views[name].has_popups():
                continue
            if now - self.last_used.get(name, now) > limit:
                self.free_service(name, manual=False)

    def populate_free_menu(self, menu):
        menu.clear()
        for name in SERVICES:
            loaded = name in self.views
            a = menu.addAction(f"Free {name}" + ("" if loaded else "  (not loaded)"))
            a.setEnabled(loaded)
            a.triggered.connect(lambda _=False, n=name: self.free_service(n))
        menu.addSeparator()
        menu.addAction("Free all + clear cache").triggered.connect(
            lambda *_: self.free_all_and_clear())
        menu.addSeparator()
        sub = menu.addMenu("Auto-free idle services")
        group = QActionGroup(sub)
        group.setExclusive(True)
        for mins, label in AUTO_FREE_CHOICES:
            a = sub.addAction(label)
            a.setCheckable(True)
            a.setChecked(mins == self.autofree)
            group.addAction(a)
            a.triggered.connect(lambda _=False, m=mins: self.set_autofree(m))

    # ---- actions used by the menu ----------------------------------------
    def new_chat(self):
        self.manual_freed.discard(self.current)
        self.show_service(self.current)
        v = self.views.get(self.current)
        if v is not None:
            v.setUrl(QUrl(SERVICES[self.current]))
        self.open_popup()

    def reload_current(self):
        v = self.views.get(self.current)
        if v is not None:
            v.reload()


# ----------------------------------------------------------------------------
# Taskbar button (borderless, left of the notification area)
# ----------------------------------------------------------------------------
class TaskbarButton(QWidget):
    W = 32
    ICON = 20

    def __init__(self, icon, light, on_click, menu):
        super().__init__()
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setToolTip(APP_NAME)
        self._icon = icon
        self._light = light
        self._hover = False
        self._down = False
        self._on_click = on_click
        self._menu = menu
        self._geo = None
        self._miss = 0

        self.timer = QTimer(self)                 # layout / position, 1x per second
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

        self.z_timer = QTimer(self)               # z-order guard, cheap
        self.z_timer.timeout.connect(self.keep_on_top)
        self.z_timer.start(150)

        self.tick()

    def set_icon(self, icon, light):
        self._icon = icon
        self._light = light
        self.update()

    def _fail(self):
        """Hide only after several consecutive bad readings (no flicker)."""
        self._miss += 1
        if self._miss >= 3 and self.isVisible():
            self.hide()

    def keep_on_top(self):
        """Raise the button only when the taskbar has covered it."""
        if not self.isVisible():
            return
        try:
            hwnd = wintypes.HWND(int(self.winId()))
            tray = user32.FindWindowW("Shell_TrayWnd", None)
            if not tray:
                return
            h = user32.GetWindow(hwnd, GW_HWNDPREV)
            covered = False
            while h:
                if h == tray:
                    covered = True
                    break
                h = user32.GetWindow(h, GW_HWNDPREV)
            if covered:
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:
            pass

    def tick(self):
        info = taskbar_geometry()          # None while explorer is (re)starting
        if info is None:
            self._fail()
            return
        (tl, tt, tr, tb), notify = info
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio()
        screen_h_phys = screen.geometry().height() * dpr
        if (tr - tl) < (tb - tt) or tt < screen_h_phys / 2:   # only a bottom taskbar
            self._fail()
            return
        self._miss = 0
        if notify and (notify[2] - notify[0]) > 10 and notify[0] > tl + 100:
            right = notify[0]
        else:
            right = tr - int(180 * dpr)
        th = (tb - tt) / dpr
        bh = int(min(th, 40))
        x = int(right / dpr) - self.W - 2
        y = int(tt / dpr + (th - bh) / 2)
        geo = QRect(x, y, self.W, bh)
        if geo != self._geo:
            self._geo = geo
            self.setGeometry(geo)
        if not self.isVisible():
            self.show()
            self.keep_on_top()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._hover or self._down:
            c = QColor(0, 0, 0, 30) if self._light else QColor(255, 255, 255, 32)
            if self._down:
                c.setAlpha(c.alpha() + 20)
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        x = (self.width() - self.ICON) // 2
        y = (self.height() - self.ICON) // 2
        self._icon.paint(p, QRect(x, y, self.ICON, self.ICON))

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self._down = False
        self.update()

    def mousePressEvent(self, e):
        self._down = True
        self.update()

    def mouseReleaseEvent(self, e):
        was_down = self._down
        self._down = False
        self.update()
        if not was_down or not self.rect().contains(e.position().toPoint()):
            return
        if e.button() == Qt.LeftButton:
            self._on_click()
        elif e.button() == Qt.RightButton:
            sz = self._menu.sizeHint()
            g = self.mapToGlobal(QPoint(0, 0))
            self._menu.exec(QPoint(g.x() + self.width() - sz.width(), g.y() - sz.height() - 4))


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main():
    install_crash_log()
    if already_running():
        return

    app = QApplication(sys.argv)
    # Uncomment to store data in %APPDATA%\ChatAI (resets saved logins once):
    # app.setApplicationName("ChatAI")
    app.setQuitOnLastWindowClosed(False)

    settings = QSettings("ChatAI", "ChatAI")
    if not settings.value("autostart_init", False, type=bool):
        set_autostart(True)
        settings.setValue("autostart_init", True)

    light = taskbar_is_light()
    icon = make_icon(light)
    app.setWindowIcon(icon)

    popup = ChatPopup()

    # menu shared by the taskbar button and the tray icon
    menu = QMenu()
    menu.setStyleSheet(MENU_QSS)
    menu.addAction("Open / Hide").triggered.connect(lambda *_: popup.toggle_popup())
    menu.addAction("New chat").triggered.connect(lambda *_: popup.new_chat())
    menu.addAction("Reload").triggered.connect(lambda *_: popup.reload_current())
    menu.addSeparator()
    free_sub = menu.addMenu("Free memory")
    free_sub.aboutToShow.connect(lambda: popup.populate_free_menu(free_sub))
    menu.addSeparator()
    auto_act = QAction("Start with Windows", menu)
    auto_act.setCheckable(True)
    auto_act.setChecked(autostart_enabled())
    auto_act.triggered.connect(lambda on: set_autostart(on))
    menu.addAction(auto_act)
    menu.aboutToShow.connect(lambda: auto_act.setChecked(autostart_enabled()))
    menu.addSeparator()
    menu.addAction("Quit").triggered.connect(lambda *_: popup.quit_app())

    button = TaskbarButton(icon, light, popup.toggle_popup, menu)

    tray = None
    if SHOW_TRAY_ICON and QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(icon)
        tray.setToolTip(APP_NAME)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: popup.toggle_popup() if reason == QSystemTrayIcon.Trigger else None)
        tray.show()

    state = {"light": light}

    def poll_theme():
        l = taskbar_is_light()
        if l != state["light"]:
            state["light"] = l
            ic = make_icon(l)
            app.setWindowIcon(ic)
            button.set_icon(ic, l)
            if tray is not None:
                tray.setIcon(ic)

    theme_timer = QTimer()
    theme_timer.timeout.connect(poll_theme)
    theme_timer.start(3000)

    app.aboutToQuit.connect(lambda: tray.hide() if tray is not None else None)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
