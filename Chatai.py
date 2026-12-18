import sys, os, ctypes, time, winreg
from ctypes import wintypes

from PySide6.QtWidgets import (QApplication, QSystemTrayIcon, QMenu, QWidget,
                               QVBoxLayout, QHBoxLayout, QGridLayout,
                               QToolButton, QComboBox, QStackedWidget,
                               QLabel, QPushButton)
from PySide6.QtGui import (QIcon, QShortcut, QKeySequence, QPainter, QColor,
                           QCursor, QPixmap, QImage, QActionGroup,
                           QPainterPath, QRegion)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtCore import (Qt, QUrl, QSettings, QStandardPaths, QTimer, QSize,
                            QRect, QEvent, QByteArray)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage, QWebEngineSettings

# name shown in the dropdown -> start page. Add more sites here if you like.
SERVICES = {
    "ChatGPT": "https://chatgpt.com/",
    "Claude":  "https://claude.ai/new",
    "Gemini":  "https://gemini.google.com/app",
    "Z.ai":    "https://chat.z.ai/",
    "Arena":   "https://arena.ai/",
}
DEFAULT_SERVICE = "ChatGPT"
APP_NAME = "ChatAI"

# ---------------------------------------------------------------- Win32 setup
user32 = ctypes.windll.user32
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]

dwmapi = ctypes.windll.dwmapi
dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                         ctypes.c_void_p, wintypes.DWORD]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]

# Windows 11 (build 22000+) can round window corners natively, with smooth edges.
# Set to False to always use the manual rounding (custom radius, slightly jagged edges).
NATIVE_ROUND = sys.getwindowsversion().build >= 22000


def dwm_set(hwnd, attr, value):
    v = ctypes.c_int(value)
    dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))


def taskbar_is_light():
    """True if the Windows taskbar uses the light theme."""
    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False


# ------------------------------------------------- single instance + autostart
_mutex = None


def already_running():
    """True if another copy of ChatAI is already running (e.g. autostart + manual launch)."""
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, "Local\\ChatAI_SingleInstance")
    return ctypes.get_last_error() == 183          # ERROR_ALREADY_EXISTS


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launch_command():
    """Command line Windows runs at login (no console window)."""
    if getattr(sys, "frozen", False):              # built with PyInstaller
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
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


# ----------------------------------------------------------------------- icon
# No background tile: just a chat bubble with the sparkle cut out of it,
# so the taskbar shows through. The color follows the taskbar theme.
ICON_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="4 6 56 56">
  <path fill="{color}" fill-rule="evenodd"
    d="M18 14h28a8 8 0 0 1 8 8v16a8 8 0 0 1-8 8H32l-10 9v-9h-4a8 8 0 0 1-8-8V22a8 8 0 0 1 8-8z
       M32 20l2.6 6.4L41 29l-6.4 2.6L32 38l-2.6-6.4L23 29l6.4-2.6z"/>
</svg>
"""


def make_icon(light_taskbar):
    here = os.path.dirname(os.path.abspath(__file__))
    # a custom icon file next to the script wins (use a PNG/SVG with transparency)
    for name in ("icon.svg", "icon.png", "icon.ico"):
        path = os.path.join(here, name)
        if os.path.exists(path):
            return QIcon(path)

    color = "#202020" if light_taskbar else "#ffffff"
    renderer = QSvgRenderer(QByteArray(ICON_SVG.format(color=color).encode()))
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = QImage(size, size, QImage.Format_ARGB32)
        img.fill(0)                                  # fully transparent
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p)
        p.end()
        icon.addPixmap(QPixmap.fromImage(img))
    return icon


# ------------------------------------------------------------------- web view
class ChatView(QWebEngineView):
    """Web view that also handles popups (needed for some login flows)."""
    popups = []

    def __init__(self, profile):
        super().__init__()
        self.setPage(QWebEnginePage(profile, self))

    def createWindow(self, _type):
        v = ChatView(self.page().profile())
        v.setAttribute(Qt.WA_DeleteOnClose)
        v.resize(500, 700)
        v.show()
        ChatView.popups.append(v)
        v.destroyed.connect(
            lambda *_: ChatView.popups.remove(v) if v in ChatView.popups else None)
        return v


# ------------------------------------------------------------ resize handles
class EdgeHandle(QWidget):
    """Thin strip on the left edge, top edge, or top-left corner.
    The window is pinned to the bottom-right, so those are the edges that can move."""
    SIZE = 6

    def __init__(self, popup, left, top):
        super().__init__()
        self.popup, self.left, self.top = popup, left, top
        s = self.SIZE
        if left and top:
            self.setFixedSize(s, s)
            self.setCursor(Qt.SizeFDiagCursor)
        elif left:
            self.setFixedWidth(s)
            self.setCursor(Qt.SizeHorCursor)
        else:
            self.setFixedHeight(s)
            self.setCursor(Qt.SizeVerCursor)

    def mousePressEvent(self, e):
        e.accept()          # needed so we receive the move events

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self.popup.resize_from_edges(e.globalPosition().toPoint(), self.left, self.top)

    def mouseReleaseEvent(self, e):
        self.popup.save_size()


# ------------------------------------------------------------------- header
class Header(QWidget):
    """Header bar that keeps one child (the service selector) exactly centered."""

    def __init__(self):
        super().__init__()
        self.center = None

    def set_center(self, w):
        self.center = w
        w.setParent(self)
        w.raise_()
        self.recenter()

    def recenter(self):
        if self.center:
            self.center.move((self.width() - self.center.width()) // 2,
                             (self.height() - self.center.height()) // 2)

    def resizeEvent(self, e):
        self.recenter()
        super().resizeEvent(e)


# ------------------------------------------------------------- chat window
class ChatPopup(QWidget):
    MARGIN = 8              # gap from the screen's right edge and from the taskbar (0 = flush)
    RADIUS = 12             # corner radius in px (Win10 / manual mode; Win11 native is ~8px)
    MIN_W, MIN_H = 320, 400
    AUTO_FREE_CHOICES = [(0, "Off"), (5, "After 5 minutes"),
                         (15, "After 15 minutes"), (30, "After 30 minutes")]

    def __init__(self):
        super().__init__()
        self.setWindowTitle("ChatAI")
        # frameless = no title bar = cannot be dragged
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("popup")
        self.settings = QSettings("ChatAI", "ChatAI")
        self.last_autohide = 0.0
        self._anchoring = False
        self.auto_minutes = self.settings.value("autofree", 0, type=int)
        self.last_active = {}          # service -> last time it was on screen
        self.manual_freed = set()      # services the user freed by hand

        # one persistent profile shared by all sites -> stay logged in between runs
        base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
        self.profile = QWebEngineProfile("chatai_profile", self)
        self.profile.setPersistentStoragePath(os.path.join(base, "storage"))
        self.profile.setCachePath(os.path.join(base, "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        s = self.profile.settings()
        s.setAttribute(QWebEngineSettings.JavascriptCanAccessClipboard, True)
        s.setAttribute(QWebEngineSettings.JavascriptCanPaste, True)

        # ---- one web view per service, created when first needed ----
        self.stack = QStackedWidget()
        self.views = {}

        # placeholder shown while a service is unloaded
        self.placeholder = QWidget()
        self.placeholder.setObjectName("placeholder")
        pl = QVBoxLayout(self.placeholder)
        pl.setAlignment(Qt.AlignCenter)
        self.ph_label = QLabel()
        self.ph_label.setAlignment(Qt.AlignCenter)
        self.ph_label.setWordWrap(True)
        self.ph_btn = QPushButton()
        self.ph_btn.setCursor(Qt.PointingHandCursor)
        self.ph_btn.clicked.connect(self.load_current)
        pl.addWidget(self.ph_label)
        pl.addSpacing(10)
        pl.addWidget(self.ph_btn, 0, Qt.AlignCenter)
        self.stack.addWidget(self.placeholder)

        self.build_memory_menu()

        # ---- header bar: [ ... service selector ... memory pin close ] ----
        header = Header()
        header.setObjectName("header")
        header.setFixedHeight(34)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 0, 6, 0)

        self.combo = QComboBox()
        self.combo.addItems(list(SERVICES))
        self.combo.setFixedSize(130, 26)
        self.combo.setCursor(Qt.PointingHandCursor)
        self.combo.setToolTip("Switch between services (Ctrl+Tab)")
        header.set_center(self.combo)

        self.mem_btn = QToolButton()
        self.mem_btn.setText("🧹")
        self.mem_btn.setToolTip("Free memory")
        self.mem_btn.setCursor(Qt.PointingHandCursor)
        self.mem_btn.setPopupMode(QToolButton.InstantPopup)
        self.mem_btn.setMenu(self.mem_menu)

        self.pin = QToolButton()
        self.pin.setText("📌")
        self.pin.setCheckable(True)
        self.pin.setCursor(Qt.PointingHandCursor)
        self.pin.setChecked(self.settings.value("pinned", False, type=bool))
        self.pin.toggled.connect(self.on_pin)
        self.on_pin(self.pin.isChecked())

        close = QToolButton()
        close.setText("✕")
        close.setCursor(Qt.PointingHandCursor)
        close.setToolTip("Close: free memory and hide")
        close.clicked.connect(self.close_and_free)

        hl.addStretch()
        hl.addWidget(self.mem_btn)
        hl.addWidget(self.pin)
        hl.addWidget(close)

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(header)
        cl.addWidget(self.stack)

        # ---- grid: resize handles on the left/top edges + content ----
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 1, 1)       # right/bottom: 1px border only
        grid.setSpacing(0)
        grid.addWidget(EdgeHandle(self, True,  True),  0, 0)   # top-left corner
        grid.addWidget(EdgeHandle(self, False, True),  0, 1)   # top edge
        grid.addWidget(EdgeHandle(self, True,  False), 1, 0)   # left edge
        grid.addWidget(content, 1, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(1, 1)

        self.setStyleSheet("""
            #popup  { background:#171717; border:1px solid #3a3a3a; border-radius:RADIUSpx; }
            #header { background:#171717; }
            #placeholder { background:#171717; }
            #placeholder QLabel { color:#bdbdbd; font-size:13px; }
            #placeholder QPushButton { background:#19c37d; color:white; border:none;
                          border-radius:6px; padding:8px 18px; font-weight:600; }
            #placeholder QPushButton:hover { background:#16a86b; }
            QToolButton { background:transparent; color:#cfcfcf; border:none;
                          border-radius:6px; padding:4px 8px; font-size:14px; }
            QToolButton::menu-indicator { image:none; }
            QToolButton:hover   { background:#2f2f2f; }
            QToolButton:checked { background:#19c37d; color:white; }
            QComboBox { background:#262626; color:#e6e6e6; border:1px solid #3a3a3a;
                        border-radius:6px; padding:2px 10px; font-weight:600; }
            QComboBox:hover { border-color:#19c37d; }
            QComboBox QAbstractItemView { background:#202020; color:#e6e6e6;
                        border:1px solid #3a3a3a; outline:0;
                        selection-background-color:#19c37d; selection-color:white; }
            QMenu { background:#202020; color:#e6e6e6; border:1px solid #3a3a3a; padding:4px; }
            QMenu::item { padding:6px 22px; border-radius:4px; }
            QMenu::item:selected { background:#19c37d; color:white; }
            QMenu::item:disabled { color:#777; }
            QMenu::separator { height:1px; background:#3a3a3a; margin:4px 6px; }
        """.replace("RADIUS", str(self.RADIUS)))

        QShortcut(QKeySequence("Esc"), self, self.hide)      # Esc only hides (no freeing)
        QShortcut(QKeySequence("F5"), self, self.reload)
        QShortcut(QKeySequence("Ctrl+Tab"), self, self.next_service)

        # restore last used service
        last = self.settings.value("service", DEFAULT_SERVICE)
        if last not in SERVICES:
            last = DEFAULT_SERVICE
        self.combo.setCurrentText(last)
        self.combo.currentTextChanged.connect(self.on_combo)
        self.show_service(last)
        self.setWindowTitle(f"ChatAI - {last}")

        # periodically free services that have been idle for too long
        self.mem_timer = QTimer(self)
        self.mem_timer.timeout.connect(self.auto_free_tick)
        self.mem_timer.start(30_000)

        self.resize(self.settings.value("size", QSize(430, 650)))

    # ---- rounded corners ----
    def apply_rounding(self):
        if NATIVE_ROUND:
            try:
                hwnd = int(self.winId())
                dwm_set(hwnd, 33, 2)            # DWMWA_WINDOW_CORNER_PREFERENCE = ROUND
                dwm_set(hwnd, 34, 0x003A3A3A)   # DWMWA_BORDER_COLOR (#3a3a3a, BGR)
                return
            except Exception:
                pass                            # fall back to the manual mask
        self.update_mask()

    def update_mask(self):
        path = QPainterPath()
        path.addRoundedRect(self.rect(), self.RADIUS, self.RADIUS)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def showEvent(self, e):
        super().showEvent(e)
        self.apply_rounding()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not NATIVE_ROUND:
            self.update_mask()

    # ---- services ----
    @property
    def service(self):
        return self.combo.currentText()

    @property
    def view(self):
        """Web view of the current service, or None if it is unloaded."""
        return self.views.get(self.service)

    def view_for(self, name):
        if name not in self.views:
            v = ChatView(self.profile)
            v.setUrl(QUrl(SERVICES[name]))
            self.views[name] = v
            self.stack.addWidget(v)
        return self.views[name]

    def show_service(self, name):
        """Show a service: its page if loaded, the placeholder if freed by hand,
        otherwise load it now."""
        if name in self.views:
            self.stack.setCurrentWidget(self.views[name])
        elif name in self.manual_freed:
            self.show_placeholder(name)
        else:
            self.stack.setCurrentWidget(self.view_for(name))
        self.last_active[name] = time.monotonic()

    def show_placeholder(self, name):
        self.ph_label.setText(f"{name} was unloaded to free memory.\n"
                              "Your conversations are safe on the website.")
        self.ph_btn.setText(f"Load {name}")
        self.stack.setCurrentWidget(self.placeholder)

    def load_current(self):
        self.manual_freed.discard(self.service)
        self.show_service(self.service)

    def on_combo(self, name):
        if name not in SERVICES:
            return
        self.settings.setValue("service", name)
        self.manual_freed.discard(name)      # picking it again loads it
        self.show_service(name)
        self.setWindowTitle(f"ChatAI - {name}")

    def next_service(self):
        self.combo.setCurrentIndex((self.combo.currentIndex() + 1) % self.combo.count())

    def reload(self):
        if self.view:
            self.view.reload()
        else:
            self.load_current()

    # ---- memory ----
    def build_memory_menu(self):
        self.mem_menu = QMenu("Free memory", self)
        self.free_actions = {}
        for name in SERVICES:
            a = self.mem_menu.addAction(name)
            a.triggered.connect(lambda _=False, n=name: self.free_service(n, manual=True))
            self.free_actions[name] = a
        self.mem_menu.addAction("Free all + clear cache", self.free_all)
        self.mem_menu.addSeparator()

        sub = self.mem_menu.addMenu("Auto-free idle services")
        group = QActionGroup(self)
        self.auto_actions = {}
        for mins, label in self.AUTO_FREE_CHOICES:
            a = sub.addAction(label)
            a.setCheckable(True)
            group.addAction(a)
            a.triggered.connect(lambda _=False, m=mins: self.set_auto_free(m))
            self.auto_actions[mins] = a
        self.mem_menu.aboutToShow.connect(self.refresh_memory_menu)

    def refresh_memory_menu(self):
        for name, a in self.free_actions.items():
            loaded = name in self.views
            a.setText(f"Free {name}" + ("" if loaded else "  (not loaded)"))
            a.setEnabled(loaded)
        for mins, a in self.auto_actions.items():
            a.setChecked(mins == self.auto_minutes)

    def set_auto_free(self, minutes):
        self.auto_minutes = minutes
        self.settings.setValue("autofree", minutes)

    def free_service(self, name, manual=False):
        """Destroy a service's web view. Chromium then ends its renderer process."""
        v = self.views.pop(name, None)
        if v is None:
            return
        self.stack.removeWidget(v)
        v.stop()
        v.deleteLater()
        if manual:
            self.manual_freed.add(name)
        if name == self.service:
            self.show_placeholder(name)

    def free_all(self):
        for name in list(self.views):
            self.free_service(name, manual=True)
        self.profile.clearHttpCache()

    def close_and_free(self):
        """The X button: close login popups, free every service, then hide.
        Everything reloads automatically the next time the window opens."""
        for p in list(ChatView.popups):
            p.close()
        for name in list(self.views):
            self.free_service(name)          # not 'manual' -> no Load button needed
        self.manual_freed.clear()
        self.hide()

    def auto_free_tick(self):
        now = time.monotonic()
        for name in list(self.views):
            if name == self.service and self.isVisible():
                self.last_active[name] = now          # being used right now
            elif self.auto_minutes and now - self.last_active.get(name, now) > self.auto_minutes * 60:
                self.free_service(name)               # auto: reloads when you come back

    # ---- fixed bottom-right position ----
    def work_area(self):
        return QApplication.primaryScreen().availableGeometry()   # screen minus taskbar

    def anchor_to_corner(self):
        g = self.work_area()
        w = max(self.MIN_W, min(self.width(),  g.width()  - 2 * self.MARGIN))
        h = max(self.MIN_H, min(self.height(), g.height() - 2 * self.MARGIN))
        x = g.right()  + 1 - self.MARGIN - w
        y = g.bottom() + 1 - self.MARGIN - h
        self._anchoring = True
        self.setGeometry(x, y, w, h)
        self._anchoring = False

    def resize_from_edges(self, global_pos, left, top):
        """Width/height are measured from the fixed bottom-right corner."""
        g = self.work_area()
        right  = g.right()  + 1 - self.MARGIN
        bottom = g.bottom() + 1 - self.MARGIN
        w, h = self.width(), self.height()
        if left:
            w = max(self.MIN_W, min(right - global_pos.x(), g.width() - 2 * self.MARGIN))
        if top:
            h = max(self.MIN_H, min(bottom - global_pos.y(), g.height() - 2 * self.MARGIN))
        self._anchoring = True
        self.setGeometry(right - w, bottom - h, w, h)
        self._anchoring = False

    def save_size(self):
        self.settings.setValue("size", self.size())

    def moveEvent(self, e):
        # if anything moves the window (Alt+drag, Win+arrows, ...), put it back
        if self.isVisible() and not self._anchoring:
            QTimer.singleShot(0, self.anchor_to_corner)
        super().moveEvent(e)

    # ---- pin ----
    @property
    def pinned(self):
        return self.pin.isChecked()

    def on_pin(self, checked):
        self.settings.setValue("pinned", checked)
        self.pin.setToolTip("Pinned: stays open" if checked
                            else "Pin: stay open when clicking outside")

    # ---- auto-hide when clicking outside (hides only, never frees) ----
    def changeEvent(self, e):
        if e.type() == QEvent.ActivationChange and not self.isActiveWindow():
            QTimer.singleShot(150, self.maybe_autohide)
        super().changeEvent(e)

    def belongs_to_us(self, w):
        while w is not None:
            if w is self or w in ChatView.popups:
                return True
            w = w.parentWidget()
        return False

    def maybe_autohide(self):
        if self.pinned or not self.isVisible() or self.isActiveWindow():
            return
        if QApplication.activePopupWidget():                 # dropdown, menus etc.
            return
        if any(p.isVisible() for p in ChatView.popups):      # login popup open
            return
        if self.belongs_to_us(QApplication.activeWindow()):  # our own dialog
            return
        self.last_autohide = time.monotonic()
        self.hide()

    # ---- show / hide ----
    def toggle(self):
        if self.isVisible():
            self.hide()
            return
        # clicking the taskbar button while open first triggers auto-hide;
        # don't immediately reopen in that case
        if time.monotonic() - self.last_autohide < 0.35:
            return
        self.open_popup()

    def open_popup(self):
        # bring back a service that was freed by X or auto-free while hidden
        if self.service not in self.views and self.service not in self.manual_freed:
            self.show_service(self.service)
        self.last_active[self.service] = time.monotonic()
        self.anchor_to_corner()
        self.show()
        self.anchor_to_corner()
        self.raise_()
        self.activateWindow()

    def new_chat(self):
        self.manual_freed.discard(self.service)
        self.show_service(self.service)
        self.view.setUrl(QUrl(SERVICES[self.service]))
        if not self.isVisible():
            self.open_popup()

    def hideEvent(self, e):
        self.save_size()
        super().hideEvent(e)

    def closeEvent(self, e):          # e.g. Alt+F4 behaves like the X button
        e.ignore()
        self.close_and_free()


# ---------------------------------------------------------- taskbar button
class TaskbarButton(QWidget):
    WIDTH = 44
    ICON_SIZE = 24

    def __init__(self, popup, icon, menu):
        super().__init__()
        self.popup, self.icon, self.menu = popup, icon, menu
        self.hover = False
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_Hover)
        self.setToolTip("ChatAI")

        # Keeps the button alive across logins and explorer.exe restarts:
        # it appears as soon as the taskbar exists and is re-placed every second.
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.keep_on_top)
        self.timer.start(1000)
        self.keep_on_top()

    def set_icon(self, icon):
        self.icon = icon
        self.update()

    def taskbar_ready(self):
        return bool(user32.FindWindowW("Shell_TrayWnd", None))

    def tray_left(self, screen):
        """Left edge of the notification area, in logical pixels."""
        try:
            task = user32.FindWindowW("Shell_TrayWnd", None)
            tray = user32.FindWindowExW(task, None, "TrayNotifyWnd", None)
            r = wintypes.RECT()
            user32.GetWindowRect(tray, ctypes.byref(r))
            if r.right - r.left > 0:
                return int(r.left / screen.devicePixelRatio())
        except Exception:
            pass
        return screen.geometry().right() - 300   # fallback

    def reposition(self):
        scr = QApplication.primaryScreen()
        full, avail = scr.geometry(), scr.availableGeometry()
        th = full.height() - avail.height()
        if th <= 0:
            th = 48
        x = self.tray_left(scr) - self.WIDTH - 4
        self.setGeometry(QRect(x, full.bottom() + 1 - th, self.WIDTH, th))

    def keep_on_top(self):
        if not self.taskbar_ready():              # still booting, or explorer restarting
            if self.isVisible():
                self.hide()
            return
        self.reposition()
        if not self.isVisible():
            self.show()
        # HWND_TOPMOST = -1; NOMOVE|NOSIZE|NOACTIVATE = 0x13
        user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x0013)

    def enterEvent(self, e):
        self.hover = True
        self.update()

    def leaveEvent(self, e):
        self.hover = False
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        # alpha=1 keeps the area clickable while looking fully transparent
        p.fillRect(self.rect(), QColor(255, 255, 255, 40 if self.hover else 1))
        sz = self.ICON_SIZE
        self.icon.paint(p, (self.width() - sz) // 2, (self.height() - sz) // 2, sz, sz)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.popup.toggle()
        elif e.button() == Qt.RightButton:
            self.menu.exec(QCursor.pos())


# ----------------------------------------------------------------------- main
def main():
    if already_running():
        sys.exit(0)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # first run: turn on "Start with Windows". Later runs: keep the registry
    # path up to date (in case you moved the script), but respect the user's choice.
    st = QSettings("ChatAI", "ChatAI")
    if not st.value("autostart_init", False, type=bool):
        set_autostart(True)
        st.setValue("autostart_init", True)
    elif autostart_enabled():
        set_autostart(True)

    light = taskbar_is_light()
    icon = make_icon(light)
    app.setWindowIcon(icon)

    popup = ChatPopup()
    popup.setWindowIcon(icon)

    menu = QMenu()
    menu.addAction("Open / Hide", popup.toggle)
    menu.addAction("New chat", popup.new_chat)
    menu.addAction("Reload", popup.reload)
    menu.addMenu(popup.mem_menu)              # Free memory submenu
    menu.addSeparator()
    autostart_action = menu.addAction("Start with Windows")
    autostart_action.setCheckable(True)
    autostart_action.toggled.connect(set_autostart)
    menu.aboutToShow.connect(
        lambda: autostart_action.setChecked(autostart_enabled()))
    menu.addSeparator()
    menu.addAction("Quit", app.quit)

    # regular tray icon too (delete these lines if you only want the taskbar button)
    tray = QSystemTrayIcon(icon)
    tray.setToolTip("ChatAI")
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: popup.toggle() if r == QSystemTrayIcon.Trigger else None)
    tray.show()
    app.aboutToQuit.connect(tray.hide)   # don't leave a ghost icon behind

    btn = TaskbarButton(popup, icon, menu)   # keep a reference

    # recolor the icon if the user switches Windows between light and dark
    state = {"light": light}

    def refresh_icon():
        now = taskbar_is_light()
        if now != state["light"]:
            state["light"] = now
            ic = make_icon(now)
            btn.set_icon(ic)
            tray.setIcon(ic)
            app.setWindowIcon(ic)
            popup.setWindowIcon(ic)

    theme_timer = QTimer(app)
    theme_timer.timeout.connect(refresh_icon)
    theme_timer.start(3000)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()