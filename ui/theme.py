"""全局主题 — 亮色 / 暗色 / 跟随系统 三模式

架构：
- COLOR_PALETTES = {"light": {...}, "dark": {...} 两份色板字典（带所有 QSS 用到的颜色 key）
- QSS_TEMPLATE = 单次编写的 QSS 模板字符串，颜色全部用 {KEY} 占位符
- build_qss(palette_name) → str：用指定色板插值模板，返回完整 QSS
- current_theme() → dict：返回当前实际生效的色板字典（模块级缓存 + 解析 system）
- apply_theme(app, theme_mode)：解析 system → light/dark，设置 QPalette + QSS 到 QApplication，运行时实时生效
- ThemeWatcher(QThread)：后台每 5 秒轮询注册表，system 模式下检测到变化 emit theme_changed 信号

UI 组件使用：
    from ui.theme import current_theme, apply_theme

    # 取颜色（运行时每次都调，主题切换自动生效）
    p = current_theme()
    self.setStyleSheet(f"color: {p['WARNING']}; font-weight: 600;")
"""

import winreg
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QPalette, QColor, QFont

# ── 色板字典 ──
# key 与现有 QSS 硬编码颜色一一对齐，确保平移 QSS 时占位符名字不变

COLOR_PALETTES = {
    "light": {
        "PRIMARY": "#2563EB",
        "PRIMARY_HOVER": "#1D4ED8",
        "PRIMARY_PRESSED": "#1E40AF",
        "PRIMARY_DISABLED": "#A8BEF5",
        "PRIMARY_GREEN": "#16A34A",

        "WINDOW_BG": "#F3F5F9",
        "CARD_BG": "#FFFFFF",
        "BORDER": "#E4E8EF",
        "BORDER_INPUT": "#D4DAE3",

        "TEXT": "#1F2733",
        "TEXT_SECONDARY": "#6B7480",
        "TEXT_MUTED": "#374151",

        "SUCCESS": "#16A34A",
        "WARNING": "#D97706",
        "DANGER": "#DC2626",

        "HOVER_BLUE": "#F5F8FE",
        "HOVER_BLUE_DEEP": "#E8EEFB",
        "SELECT_BLUE": "#DCE7FC",
        "FOCUS_BLUE": "#C9D8FA",

        "DISABLED_BG": "#F3F4F6",
        "DISABLED_BORDER": "#E5E7EB",
        "DISABLED_TEXT": "#9CA3AF",

        "ALT_ROW": "#F7F9FC",
        "GRIDLINE": "#EEF1F6",
        "HEADER_BG": "#F2F5FA",
        "HEADER_TEXT": "#5B6472",
        "HEADER_BORDER_RIGHT": "#E9EDF3",
        "HEADER_BORDER_BOTTOM": "#E4E8EF",

        "LOG_BG": "#FBFCFE",
        "SCROLLBAR_HANDLE": "#C9D2E0",
        "SCROLLBAR_HANDLE_HOVER": "#AEBBCE",

        "LAST_USED_BG": "#E8F1FE",
        "LAST_USED_TEXT": "#1D4ED8",
        "LAST_USED_BORDER": "#C7DAF7",

        "NAV_CHIP_BG": "#FFFFFF",
        "NAV_CHIP_TEXT": "#4B5563",

        "PUSHBUTTON_DEFAULT": "#374151",

        "STATUSBAR_TEXT": "#6B7480",
        "TOAST_BG": "#FFFFFF",
    },
    "dark": {
        "PRIMARY": "#3B82F6",
        "PRIMARY_HOVER": "#2563EB",
        "PRIMARY_PRESSED": "#1D4ED8",
        "PRIMARY_DISABLED": "#1E3A5F",
        "PRIMARY_GREEN": "#22C55E",

        "WINDOW_BG": "#0F1420",
        "CARD_BG": "#1A1F2E",
        "BORDER": "#2D3548",
        "BORDER_INPUT": "#3A4458",

        "TEXT": "#E5E7EB",
        "TEXT_SECONDARY": "#9CA3AF",
        "TEXT_MUTED": "#D1D5DB",

        "SUCCESS": "#22C55E",
        "WARNING": "#F59E0B",
        "DANGER": "#EF4444",

        "HOVER_BLUE": "#1E2940",
        "HOVER_BLUE_DEEP": "#152033",
        "SELECT_BLUE": "#1E3A5F",
        "FOCUS_BLUE": "#3B82F6",

        "DISABLED_BG": "#111520",
        "DISABLED_BORDER": "#1F2433",
        "DISABLED_TEXT": "#4B5563",

        "ALT_ROW": "#151926",
        "GRIDLINE": "#1F2433",
        "HEADER_BG": "#121827",
        "HEADER_TEXT": "#9CA3AF",
        "HEADER_BORDER_RIGHT": "#1F2433",
        "HEADER_BORDER_BOTTOM": "#2D3548",

        "LOG_BG": "#0C111C",
        "SCROLLBAR_HANDLE": "#3A4458",
        "SCROLLBAR_HANDLE_HOVER": "#4B5563",

        "LAST_USED_BG": "#1E2940",
        "LAST_USED_TEXT": "#93C5FD",
        "LAST_USED_BORDER": "#2563EB",

        "NAV_CHIP_BG": "#1A1F2E",
        "NAV_CHIP_TEXT": "#D1D5DB",

        "PUSHBUTTON_DEFAULT": "#E5E7EB",

        "STATUSBAR_TEXT": "#9CA3AF",
        "TOAST_BG": "#1A1F2E",
    },
}

FONT_FAMILY = "Microsoft YaHei UI"
FONT_SIZE = 10  # pt

# ── QSS 模板 ──
# 颜色全部用 $KEY 占位符，build_qss 做 .replace() 替换得到完整 QSS
QSS_TEMPLATE = """
/* ── 基础 ── */
QWidget {color: $TEXT; font-family: "Microsoft YaHei UI","Segoe UI",sans-serif;}
QDialog, QMainWindow {background-color: $WINDOW_BG;}
QMessageBox {background-color: $CARD_BG;}
QLabel {background: transparent;}
QLabel#dialogTitle {font-size: 15px; font-weight: 600;}
QLabel[secondary="true"] {color: $TEXT_SECONDARY;}
QLabel#statusText {font-weight: 600;}

/* ── 卡片容器 ── */
QFrame#card {
    background-color: $CARD_BG;
    border: 1px solid $BORDER;
    border-radius: 10px;
}

/* ── 按钮：默认（次要） ── */
QPushButton {
    background-color: $CARD_BG;
    color: $PUSHBUTTON_DEFAULT;
    border: 1px solid $BORDER_INPUT;
    border-radius: 6px;
    padding: 6px 18px;
    min-height: 20px;
}
QPushButton:hover {background-color: $HOVER_BLUE; border-color: $PRIMARY; color: $PRIMARY_HOVER;}
QPushButton:pressed {background-color: $HOVER_BLUE_DEEP;}
QPushButton:focus {border-color: $PRIMARY;}
QPushButton:disabled {background-color: $DISABLED_BG; border-color: $DISABLED_BORDER; color: $DISABLED_TEXT;}

/* ── 按钮：主按钮（class=primary） ── */
QPushButton[class="primary"] {
    background-color: $PRIMARY;
    border: 1px solid $PRIMARY;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[class="primary"]:hover {background-color: $PRIMARY_HOVER; border-color: $PRIMARY_HOVER; color: #FFFFFF;}
QPushButton[class="primary"]:pressed {background-color: $PRIMARY_PRESSED; border-color: $PRIMARY_PRESSED;}
QPushButton[class="primary"]:focus {border-color: $PRIMARY_PRESSED;}
QPushButton[class="primary"]:disabled {background-color: $PRIMARY_DISABLED; border-color: $PRIMARY_DISABLED; color: #EFF4FE;}

/* ── 复选框 / 单选框 ── */
QCheckBox, QRadioButton {
    spacing: 8px;
    color: $TEXT;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 18px;
    height: 18px;
    background-color: $CARD_BG;
    border: 1px solid $BORDER_INPUT;
    border-radius: 4px;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {
    border-color: $PRIMARY;
}
QCheckBox::indicator:checked {
    background-color: $PRIMARY;
    border-color: $PRIMARY;
}
QCheckBox::indicator:checked:hover {
    background-color: $PRIMARY_HOVER;
    border-color: $PRIMARY_HOVER;
}
QCheckBox::indicator:disabled {
    background-color: $DISABLED_BG;
    border-color: $DISABLED_BORDER;
}
QRadioButton::indicator {
    border-radius: 9px;
}
QRadioButton::indicator:checked {
    background-color: $PRIMARY;
    border: 1px solid $PRIMARY;
}
QRadioButton::indicator:checked:hover {
    background-color: $PRIMARY_HOVER;
    border-color: $PRIMARY_HOVER;
}

/* ── 输入框 ── */
QLineEdit, QSpinBox {
    background-color: $CARD_BG;
    color: $TEXT;
    border: 1px solid $BORDER_INPUT;
    border-radius: 6px;
    padding: 6px 10px;
    selection-background-color: $PRIMARY;
    selection-color: #FFFFFF;
}
QLineEdit:focus, QSpinBox:focus {border-color: $PRIMARY;}
QLineEdit:disabled, QSpinBox:disabled {background-color: $DISABLED_BG; color: $DISABLED_TEXT;}

/* ── 文本域（日志区） ── */
QTextEdit, QPlainTextEdit, QTextBrowser {
    background-color: $LOG_BG;
    border: 1px solid $BORDER;
    border-radius: 8px;
    padding: 8px;
    selection-background-color: $FOCUS_BLUE;
    selection-color: $TEXT;
    color: $TEXT;
}
QTextEdit#logArea {font-family: "Consolas","Microsoft YaHei UI",monospace;}

/* ── 表格 ── */
QTableWidget, QTableView {
    background-color: $CARD_BG;
    alternate-background-color: $ALT_ROW;
    border: 1px solid $BORDER;
    border-radius: 8px;
    gridline-color: $GRIDLINE;
    selection-background-color: $SELECT_BLUE;
    selection-color: $TEXT;
}
QTableWidget::item, QTableView::item {padding: 4px 8px; border: none; color: $TEXT;}
QTableWidget::item:hover, QTableView::item:hover {background-color: $HOVER_BLUE;}
QTableWidget::item:selected, QTableView::item:selected {background-color: $SELECT_BLUE; color: $TEXT;}

/* 卡片内表格（无外框，与卡片融为一体） */
QTableWidget#innerTable {border: none; background: transparent; alternate-background-color: $ALT_ROW;}

/* ── 表头 ── */
QHeaderView {background: $HEADER_BG; border: none;}
QHeaderView::section {
    background: $HEADER_BG;
    color: $HEADER_TEXT;
    font-weight: 600;
    border: none;
    border-right: 1px solid $HEADER_BORDER_RIGHT;
    border-bottom: 1px solid $HEADER_BORDER_BOTTOM;
    padding: 8px 10px;
}
QTableCornerButton::section {background: $HEADER_BG; border: none; border-bottom: 1px solid $BORDER;}

/* ── 进度条 ── */
QProgressBar {
    background-color: $GRIDLINE;
    border: none;
    border-radius: 5px;
    min-height: 14px;
    text-align: center;
    color: $TEXT_MUTED;
    font-weight: 600;
}
QProgressBar::chunk {background-color: $PRIMARY; border-radius: 5px;}

/* ── 滚动条（细长现代风） ── */
QScrollBar:vertical {background: transparent; width: 10px; margin: 2px;}
QScrollBar::handle:vertical {background: $SCROLLBAR_HANDLE; border-radius: 4px; min-height: 30px;}
QScrollBar::handle:vertical:hover {background: $SCROLLBAR_HANDLE_HOVER;}
QScrollBar:horizontal {background: transparent; height: 10px; margin: 2px;}
QScrollBar::handle:horizontal {background: $SCROLLBAR_HANDLE; border-radius: 4px; min-width: 30px;}
QScrollBar::handle:horizontal:hover {background: $SCROLLBAR_HANDLE_HOVER;}
QScrollBar::add-line, QScrollBar::sub-line {width: 0; height: 0;}
QScrollBar::add-page, QScrollBar::sub-page {background: transparent;}

/* ── 菜单栏 / 右键菜单 ── */
QMenuBar {background: transparent; border: none;}
QMenuBar::item {background: transparent; padding: 6px 12px; border-radius: 6px; color: $TEXT_MUTED;}
QMenuBar::item:selected {background: $HOVER_BLUE; color: $PRIMARY_HOVER;}
QMenu {background-color: $CARD_BG; border: 1px solid $BORDER; border-radius: 8px; padding: 6px;}
QMenu::item {padding: 7px 26px 7px 14px; border-radius: 6px; color: $TEXT_MUTED;}
QMenu::item:selected {background: $HOVER_BLUE; color: $PRIMARY_HOVER;}
QMenu::separator {height: 1px; background: $GRIDLINE; margin: 4px 8px;}

/* ── 状态栏 / 提示 ── */
QStatusBar {background: transparent; color: $STATUSBAR_TEXT; border-top: 1px solid $BORDER;}
QStatusBar::item {border: none;}
QToolTip {background-color: $TEXT; color: #FFFFFF; border: none; padding: 5px 8px;}

/* ── 连接管理左列表（QListWidget 行列表） ── */
QListWidget {
    background: transparent;
    border: none;
    outline: none;
    padding: 2px;
}
QListWidget::item {
    border: none;
    border-radius: 8px;
    padding: 0px;
    margin: 2px 0px;
    background: transparent;
    color: $TEXT;
}
QListWidget::item:hover {background: $HOVER_BLUE;}
QListWidget::item:selected {
    background: $SELECT_BLUE;
    color: $TEXT;
}
QListWidget::item:selected:!active {background: $SELECT_BLUE;}

/* 连接行「最近使用」小标签 */
QLabel#lastUsedTag {
    background-color: $LAST_USED_BG;
    color: $LAST_USED_TEXT;
    border: 1px solid $LAST_USED_BORDER;
    border-radius: 9px;
    padding: 1px 8px;
    font-size: 11px;
    font-weight: 600;
}

/* ── 使用说明：目录胶囊按钮 ── */
QPushButton#navChip {
    background-color: $NAV_CHIP_BG;
    border: 1px solid $BORDER;
    border-radius: 14px;
    padding: 5px 16px;
    color: $NAV_CHIP_TEXT;
    font-weight: 600;
}
QPushButton#navChip:hover {background-color: $HOVER_BLUE; border-color: $PRIMARY; color: $PRIMARY_HOVER;}
QPushButton#navChip:pressed {background-color: $HOVER_BLUE_DEEP;}

/* ── 使用说明正文（QTextBrowser 富文本） ── */
QTextBrowser {
    background-color: $CARD_BG;
    border: 1px solid $BORDER;
    border-radius: 10px;
    padding: 10px;
    selection-background-color: $FOCUS_BLUE;
    selection-color: $TEXT;
    color: $TEXT;
}

/* ── 对话框 ── */
QDialog {background-color: $WINDOW_BG; color: $TEXT;}

/* ── GroupBox（设置对话框分组） ── */
QGroupBox {
    background-color: $CARD_BG;
    border: 1px solid $BORDER;
    border-radius: 10px;
    margin-top: 12px;
    padding-top: 16px;
    color: $TEXT;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 8px;
    color: $PRIMARY;
}

/* ── 胶囊 RadioButton（设置对话框主题选择） ── */
QRadioButton#capsule {
    min-height: 32px;
    padding: 6px 20px;
    border-radius: 16px;
    border: 1px solid $BORDER_INPUT;
    background-color: transparent;
    color: $TEXT_SECONDARY;
    font-weight: 500;
}
QRadioButton#capsule:hover {
    border-color: $PRIMARY;
    color: $TEXT;
}
QRadioButton#capsule:checked {
    background-color: $PRIMARY;
    border-color: $PRIMARY;
    color: #FFFFFF;
    font-weight: 600;
}
QRadioButton#capsule:disabled {
    border-color: $DISABLED_BORDER;
    color: $DISABLED_TEXT;
}
QRadioButton#capsule::indicator { width: 0; height: 0; }

/* ── 水平 QSlider（蒙层强度） ── */
QSlider::groove:horizontal {
    height: 4px;
    background: $BORDER_INPUT;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: $PRIMARY;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: $PRIMARY;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    border: 2px solid #FFFFFF;
}
QSlider::handle:horizontal:hover {
    background: $PRIMARY_HOVER;
}
"""

# ── 模块级缓存 ──
_current_palette_name = None  # "light" / "dark"，当前实际生效的色板名


def _detect_system_theme() -> str:
    """读 Windows 注册表 AppsUseLightTheme（HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize）。
    返回 'light' 或 'dark'；读不到时 fallback 'light'（非 Windows 平台也走此路径）。"""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if value else "dark"
    except Exception:
        return "light"


def resolve_palette_name(theme_mode: str) -> str:
    """把 'system' 解析成当前实际的 'light' 或 'dark'；其他值直接返回。"""
    if theme_mode == "system":
        return _detect_system_theme()
    if theme_mode in COLOR_PALETTES:
        return theme_mode
    return "light"


def build_qss(palette_name: str) -> str:
    """用指定色板的 $KEY 占位符替换，返回完整 QSS 字符串。"""
    palette = COLOR_PALETTES.get(palette_name, COLOR_PALETTES["light"])
    result = QSS_TEMPLATE
    for key, value in palette.items():
        result = result.replace(f"${key}", value)
    return result


def current_theme() -> dict:
    """返回当前实际生效的色板字典（进程级缓存 + 模块级变量 _current_palette_name）。"""
    name = _current_palette_name or "light"
    return COLOR_PALETTES.get(name, COLOR_PALETTES["light"])


def current_palette_name() -> str:
    """返回当前实际生效的色板名 'light' / 'dark'（运行时主题解析结果）。"""
    return _current_palette_name or "light"


def apply_theme(app, theme_mode: str = "system") -> None:
    """对 QApplication 应用主题：解析 system → light/dark，设置 QPalette + QSS。

    运行时可重复调用；全局只设纯净主题（卡片完全不透明）。背景图管理器若开启，
    会单独给 MainWindow 追加局部 stylesheet（让顶层 transparent、卡片半透明），
    与此处解耦。主题切换后 BackgroundManager.on_theme_changed() 会被调用。
    """
    global _current_palette_name

    palette_name = resolve_palette_name(theme_mode)
    _current_palette_name = palette_name
    palette = COLOR_PALETTES[palette_name]

    app.setStyle("Fusion")
    app.setFont(QFont(FONT_FAMILY, FONT_SIZE))

    qt_palette = app.palette()
    qt_palette.setColor(QPalette.ColorRole.Highlight, QColor(palette["PRIMARY"]))
    qt_palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    qt_palette.setColor(QPalette.ColorRole.Window, QColor(palette["WINDOW_BG"]))
    qt_palette.setColor(QPalette.ColorRole.WindowText, QColor(palette["TEXT"]))
    qt_palette.setColor(QPalette.ColorRole.Base, QColor(palette["CARD_BG"]))
    qt_palette.setColor(QPalette.ColorRole.Text, QColor(palette["TEXT"]))
    qt_palette.setColor(QPalette.ColorRole.Button, QColor(palette["CARD_BG"]))
    qt_palette.setColor(QPalette.ColorRole.ButtonText, QColor(palette["TEXT_MUTED"]))
    app.setPalette(qt_palette)

    app.setStyleSheet(build_qss(palette_name))

    # 通知背景管理器：主题明暗变了，蒙层颜色和局部卡片 rgba 要刷新
    try:
        from ui.background import BackgroundManager
        BackgroundManager.instance().on_theme_changed()
    except Exception:
        pass


class ThemeWatcher(QThread):
    """后台线程：每 5 秒轮询注册表，检测 Windows 明暗主题切换。

    system 模式下，用户切换系统主题 → 注册表值变化 → theme_changed 信号 →
    主线程重新 apply_theme。非 system 模式下不启动（start 后立即检测一次就停）。
    """
    theme_changed = Signal(str)  # "light" / "dark"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop = False
        self._last = resolve_palette_name("system")

    def stop(self):
        self._stop = True

    def run(self):
        import time
        while not self._stop:
            current = resolve_palette_name("system")
            if current != self._last:
                self._last = current
                self.theme_changed.emit(current)
            time.sleep(5)
