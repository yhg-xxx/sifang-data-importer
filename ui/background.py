"""背景图管理器 — 只给 MainWindow（首页）铺一张用户配置的背景图

架构：
- theme.py 只管全局纯净主题（所有窗口都有完整 QSS）
- BackgroundManager 只管 MainWindow：
  1. 先把 theme.py 的 QSS_TEMPLATE（完整选择器）用 current_theme() 替换颜色，
     设到 MainWindow.setStyleSheet() 上——因为 Qt 的 QSS 级联规则：
     父控件有 setStyleSheet() 后，子控件不再 fallback 到全局 app.setStyleSheet()
     所以 MainWindow 必须自备一份完整样式（所有可能用到的选择器都要有）
  2. 如果背景图启用，叠加一层 rgba 半透明覆盖（transparent MainWindow + 半透明卡片）
- eventFilter 只画背景图+蒙层（cover 模式、主题蒙层色）

调用入口：
    apply_theme(app, mode)  # theme.py 设全局纯净 QSS + 纯色主题
    bg = BackgroundManager.instance()
    bg.attach(app)
    bg.load_from_settings(settings)  # 内部给 MainWindow 设局部 stylesheet

    # MainWindow.__init__ 末尾：
    BackgroundManager.instance().set_target_window(self)
"""

from PySide6.QtCore import Qt, QEvent, QRectF, QObject
from PySide6.QtGui import QPainter, QBrush, QColor, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from app import local_db
from ui.theme import QSS_TEMPLATE, current_theme


# ── 背景图启用时的额外覆盖 ──
# 叠在 theme.py QSS_TEMPLATE 替换完颜色之后
# 只有这几条需要额外 rgba，其他选择器都用 theme.py 的默认值
# 注意：Python .format() 会把非占位符的单 { } 当 KeyError，所以全部双写 {{ }}
_BG_OVERRIDE_EXTRA = """

/* ── 背景图启用：顶层 transparent + 卡片 90% 半透明 ── */
QMainWindow {{ background-color: transparent; }}
QFrame#card {{ background-color: rgba({RC},{GC},{BC},230); }}
QTextBrowser {{ background-color: rgba({RC},{GC},{BC},230); }}
QGroupBox {{ background-color: rgba({RC},{GC},{BC},230); }}
"""


class BackgroundManager(QObject):
    """单例：背景图 + 蒙层绘制（限定单目标窗口 MainWindow）。"""

    _instance = None

    @classmethod
    def instance(cls) -> "BackgroundManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        self._attached = False
        self._target_window: QWidget | None = None

        self._image_path = ""
        self._overlay_strength = 40
        self._pixmap: QPixmap | None = None
        self._scale_cache: dict[int, tuple[int, int, QPixmap]] = {}

    # ── attach / target_window ──

    def attach(self, app: QApplication) -> None:
        if self._attached:
            return
        app.installEventFilter(self)
        self._attached = True

    def set_target_window(self, window: QWidget | None) -> None:
        """MainWindow 构造时 self-register；关闭时传 None 清理。"""
        if self._target_window is window:
            return

        # 旧目标：清掉我们追加的局部 stylesheet（恢复 Qt 默认）
        if self._target_window is not None:
            try:
                self._target_window.setAttribute(Qt.WA_NoSystemBackground, False)
                self._target_window.setStyleSheet("")
                self._target_window.update()
            except RuntimeError:
                pass

        self._target_window = window
        if self._target_window is not None:
            self._apply_to_target()
            self._target_window.update()

        self._scale_cache.clear()

    # ── 设置加载 / 切换 ──

    def load_from_settings(self, settings: dict) -> None:
        self.set_background(
            image_path=settings.get("bg_image_path", ""),
            overlay_strength=settings.get("bg_overlay_strength", 40),
        )

    def set_background(self, image_path: str, overlay_strength: int | None = None) -> None:
        self._image_path = image_path or ""
        if overlay_strength is not None:
            self._overlay_strength = max(0, min(80, int(overlay_strength)))
        self._reload_image()
        self._apply_to_target()

    def set_overlay_strength(self, strength: int) -> None:
        self._overlay_strength = max(0, min(80, int(strength)))
        self.refresh_target()

    def clear_background(self) -> None:
        self._image_path = ""
        self._pixmap = None
        self._scale_cache.clear()
        self._apply_to_target()

    def on_theme_changed(self) -> None:
        """主题切换后刷新局部 stylesheet + 重绘蒙层颜色。"""
        self._apply_to_target()

    def _apply_to_target(self) -> None:
        """给 target_window 设完整局部 stylesheet（theme.py QSS 全量 + 可选 BG 覆盖）。

        Qt QSS 级联规则：父控件设 setStyleSheet() 后，子控件不再 fallback 到全局
        app.setStyleSheet()。所以 MainWindow 必须自备一份完整样式。
        """
        if self._target_window is None:
            return

        enabled = self.is_loaded_and_valid
        self._target_window.setAttribute(Qt.WA_NoSystemBackground, enabled)

        # 1) 基础：theme.py 的完整 QSS_TEMPLATE，用当前主题颜色替换占位符
        palette = current_theme()
        qss = QSS_TEMPLATE
        for key, value in palette.items():
            qss = qss.replace(f"${key}", value)

        # 2) 如果背景图启用，叠加 rgba 半透明覆盖
        if enabled:
            card = palette.get("CARD_BG", "#FFFFFF")
            r, g, b = int(card[1:3], 16), int(card[3:5], 16), int(card[5:7], 16)
            qss += _BG_OVERRIDE_EXTRA.format(RC=r, GC=g, BC=b)

        self._target_window.setStyleSheet(qss)
        self._scale_cache.clear()

    # ── 查询 ──

    @property
    def image_path(self) -> str:
        return self._image_path

    @property
    def overlay_strength(self) -> int:
        return self._overlay_strength

    @property
    def is_loaded_and_valid(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    # ── 重绘 ──

    def refresh_target(self) -> None:
        if self._target_window is None:
            return
        self._scale_cache.pop(id(self._target_window), None)
        if self._target_window.isVisible():
            self._target_window.update()

    # ── 内部：图片加载 ──

    def _reload_image(self) -> None:
        self._scale_cache.clear()
        if not self._image_path:
            self._pixmap = None
            return
        abs_path = local_db.resolve_bg_path(self._image_path)
        if not abs_path:
            self._pixmap = None
            return
        self._pixmap = QPixmap(abs_path)
        if self._pixmap.isNull():
            self._pixmap = None

    # ── eventFilter ──

    def eventFilter(self, obj, event):
        if obj is not self._target_window or not self._attached:
            return False

        if event.type() == QEvent.Show:
            self._target_window.setAttribute(
                Qt.WA_NoSystemBackground, self.is_loaded_and_valid
            )

        if event.type() == QEvent.Resize:
            self._scale_cache.pop(id(obj), None)
            if self.is_loaded_and_valid:
                obj.update()
            return False

        if event.type() == QEvent.Paint and self.is_loaded_and_valid:
            self._paint_background(obj)
            return False

        return False

    # ── 核心：绘制 ──

    def _paint_background(self, window: QWidget) -> None:
        if self._pixmap is None or self._pixmap.isNull():
            return

        rect = window.rect()
        target_w, target_h = rect.width(), rect.height()
        if target_w <= 0 or target_h <= 0:
            return

        cached = self._scale_cache.get(id(window))
        if cached and cached[0] == target_w and cached[1] == target_h:
            scaled = cached[2]
        else:
            scaled = self._scale_to_cover(self._pixmap, target_w, target_h)
            self._scale_cache[id(window)] = (target_w, target_h, scaled)

        painter = QPainter(window)
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
        painter.drawPixmap(
            (target_w - scaled.width()) // 2,
            (target_h - scaled.height()) // 2,
            scaled,
        )

        # 蒙层：亮主题白蒙、暗主题黑蒙
        if self._overlay_strength > 0:
            from ui.theme import current_palette_name
            is_dark = current_palette_name() == "dark"
            r, g, b = (0, 0, 0) if is_dark else (255, 255, 255)
            alpha = int(self._overlay_strength * 2.55)  # 0~80 → 0~204
            painter.fillRect(QRectF(rect), QBrush(QColor(r, g, b, alpha)))

        painter.end()

    @staticmethod
    def _scale_to_cover(pixmap: QPixmap, target_w: int, target_h: int) -> QPixmap:
        from PySide6.QtCore import Qt as _Qt
        src_w, src_h = pixmap.width(), pixmap.height()
        if src_w == 0 or src_h == 0:
            return pixmap
        scale = max(target_w / src_w, target_h / src_h)
        new_w = max(1, int(src_w * scale))
        new_h = max(1, int(src_h * scale))
        return pixmap.scaled(new_w, new_h, _Qt.IgnoreAspectRatio, _Qt.SmoothTransformation)
