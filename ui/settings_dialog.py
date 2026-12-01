"""全局设置对话框 — 导入参数 + 主题外观 + 背景图

- 并行线程数 / 批次大小：下次导入生效
- 主题：胶囊 RadioButton 三选一，立即预览（apply_theme 全局刷新 + BackgroundManager 更新 MainWindow 局部 stylesheet）
- 背景图：选图 → 复制到应用目录 → 立即在首页预览；蒙层强度 QSlider 实时调
  （与主题同模式：取消回退、恢复默认一并清空）
"""

import os

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QGroupBox,
    QSpinBox,
    QRadioButton,
    QSlider,
    QButtonGroup,
    QPushButton,
    QLabel,
    QFileDialog,
    QApplication,
    QMessageBox,
)

from app import local_db
from ui.background import BackgroundManager
from ui.theme import apply_theme, resolve_palette_name


DEFAULTS = {
    "parallel_workers": 4,
    "batch_size": 5000,
    "theme_mode": "system",
    "bg_image_path": "",
    "bg_overlay_strength": 40,
}

_THUMB_SIZE = QSize(88, 56)


class SettingsDialog(QDialog):
    """模态设置对话框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumSize(480, 540)
        self.setModal(True)

        s = local_db.get_app_settings()
        self._workers = s["parallel_workers"]
        self._batch = s["batch_size"]
        self._theme = s["theme_mode"]
        self._bg_path = s["bg_image_path"]
        self._bg_strength = s["bg_overlay_strength"]

        self._snapshot_bg_path = self._bg_path
        self._snapshot_bg_strength = self._bg_strength

        self._setup_ui()

    # ── UI 组装 ──

    def _setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setSpacing(16)

        outer.addWidget(self._build_import_group())
        outer.addWidget(self._build_appearance_group())
        outer.addStretch()
        outer.addLayout(self._build_button_row())

    # ── 导入分组 ──

    def _build_import_group(self) -> QGroupBox:
        box = QGroupBox("导入参数")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignRight)
        form.setSpacing(10)
        form.setContentsMargins(14, 10, 14, 14)

        self._workers_spin = QSpinBox()
        self._workers_spin.setRange(2, 16)
        self._workers_spin.setValue(self._workers)
        self._workers_spin.setToolTip(
            "同时写入多张表的 worker 线程数；建议 4~8。"
            "开太多会打爆数据库连接数或磁盘 I/O。"
        )
        form.addRow("并行线程数：", self._workers_spin)

        self._batch_spin = QSpinBox()
        self._batch_spin.setRange(1000, 50000)
        self._batch_spin.setSingleStep(1000)
        self._batch_spin.setValue(self._batch)
        self._batch_spin.setToolTip(
            "每次批量写入 SQL Server 的行数；改大可能快但占更多内存。"
        )
        form.addRow("批次大小：", self._batch_spin)

        hint = QLabel("（以上设置在下次导入时自动生效）")
        hint.setProperty("secondary", True)
        hint.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        form.addRow("", hint)

        return box

    # ── 外观分组（主题 + 背景图） ──

    def _build_appearance_group(self) -> QGroupBox:
        box = QGroupBox("外观")
        v = QVBoxLayout(box)
        v.setSpacing(14)
        v.setContentsMargins(14, 10, 14, 14)

        # ── 主题三选一（胶囊 RadioButton） ──
        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)

        self._rb_system = QRadioButton("跟随系统")
        self._rb_light = QRadioButton("亮色")
        self._rb_dark = QRadioButton("暗色")
        for rb in (self._rb_system, self._rb_light, self._rb_dark):
            rb.setObjectName("capsule")

        self._theme_bg = QButtonGroup(self)
        self._theme_bg.addButton(self._rb_system, 0)
        self._theme_bg.addButton(self._rb_light, 1)
        self._theme_bg.addButton(self._rb_dark, 2)

        if self._theme == "system":
            self._rb_system.setChecked(True)
        elif self._theme == "dark":
            self._rb_dark.setChecked(True)
        else:
            self._rb_light.setChecked(True)

        theme_row.addWidget(self._rb_system)
        theme_row.addWidget(self._rb_light)
        theme_row.addWidget(self._rb_dark)
        theme_row.addStretch()
        v.addLayout(theme_row)

        self._system_hint = QLabel()
        self._system_hint.setProperty("secondary", True)
        self._refresh_system_hint()
        v.addWidget(self._system_hint)

        self._theme_bg.buttonClicked.connect(self._on_theme_preview)

        # ── 分隔线 ──
        sep = QLabel()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: #E4E8EF;")
        v.addWidget(sep)

        # ── 背景图区 ──
        v.addWidget(self._bg_label("背景图（仅首页）"))

        bg_row = QHBoxLayout()
        bg_row.setSpacing(12)

        # 缩略图占位
        self._thumb_label = QLabel()
        self._thumb_label.setFixedSize(_THUMB_SIZE)
        self._thumb_label.setAlignment(Qt.AlignCenter)
        self._thumb_label.setStyleSheet(
            "QLabel { border: 1px dashed #B0B8C4; border-radius: 8px; "
            "background: #F9FAFB; color: #9CA3AF; font-size: 12px; }"
        )
        bg_row.addWidget(self._thumb_label)

        mid_col = QVBoxLayout()
        mid_col.setSpacing(6)
        self._bg_name_label = QLabel()
        self._bg_name_label.setWordWrap(True)
        self._bg_name_label.setStyleSheet("color: #6B7480; font-size: 12px;")
        mid_col.addWidget(self._bg_name_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._choose_btn = QPushButton("选择图片")
        self._choose_btn.setCursor(Qt.PointingHandCursor)
        self._choose_btn.clicked.connect(self._on_choose_bg)
        self._remove_btn = QPushButton("移除")
        self._remove_btn.setCursor(Qt.PointingHandCursor)
        self._remove_btn.clicked.connect(self._on_remove_bg)
        btn_row.addWidget(self._choose_btn)
        btn_row.addWidget(self._remove_btn)
        btn_row.addStretch()
        mid_col.addLayout(btn_row)

        self._bg_invalid_label = QLabel()
        self._bg_invalid_label.setStyleSheet("color: #DC2626; font-size: 12px;")
        self._bg_invalid_label.hide()
        mid_col.addWidget(self._bg_invalid_label)

        bg_row.addLayout(mid_col, 1)
        v.addLayout(bg_row)

        # ── 蒙层强度 ──
        strength_row = QHBoxLayout()
        strength_row.setSpacing(12)
        strength_row.addWidget(self._bg_label("蒙层强度"))

        self._strength_slider = QSlider(Qt.Horizontal)
        self._strength_slider.setRange(0, 80)
        self._strength_slider.setValue(self._bg_strength)
        self._strength_slider.setToolTip(
            "背景图上叠加的半透明蒙层强度。数值越大，背景越暗/越亮、图片越淡，子控件越清晰。"
        )
        self._strength_slider.setTickPosition(QSlider.NoTicks)
        self._strength_slider.valueChanged.connect(self._on_bg_strength_preview)
        strength_row.addWidget(self._strength_slider, 1)

        self._strength_value_label = QLabel(f"{self._bg_strength}%")
        self._strength_value_label.setFixedWidth(32)
        self._strength_value_label.setStyleSheet("color: #1F2733; font-weight: 600;")
        strength_row.addWidget(self._strength_value_label)

        v.addLayout(strength_row)

        self._refresh_bg_thumbnail()

        return box

    @staticmethod
    def _bg_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #1F2733; font-weight: 600;")
        return lbl

    def _build_button_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        reset_btn = QPushButton("恢复默认")
        reset_btn.setCursor(Qt.PointingHandCursor)
        reset_btn.clicked.connect(self._on_reset)
        row.addWidget(reset_btn)

        row.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setMinimumWidth(88)
        cancel_btn.clicked.connect(self._revert_and_reject)
        row.addWidget(cancel_btn)

        save_btn = QPushButton("保存")
        save_btn.setProperty("class", "primary")
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.setMinimumWidth(108)
        save_btn.clicked.connect(self._on_save)
        row.addWidget(save_btn)

        return row

    # ── 主题交互 ──

    def _refresh_system_hint(self):
        if self._rb_system.isChecked():
            actual = resolve_palette_name("system")
            label = "暗色" if actual == "dark" else "亮色"
            self._system_hint.setText(
                f"（当前 Windows 主题：{label}；切换系统主题时应用会自动跟随）"
            )
            self._system_hint.show()
        else:
            self._system_hint.hide()

    def _on_theme_preview(self, btn: QRadioButton):
        self._refresh_system_hint()
        mode = ("system" if btn is self._rb_system
                else ("dark" if btn is self._rb_dark else "light"))
        apply_theme(QApplication.instance(), mode)

    # ── 背景交互 ──

    def _refresh_bg_thumbnail(self):
        """根据 self._bg_path 刷新缩略图/文件名/按钮状态。"""
        bg = BackgroundManager.instance()
        has_path = bool(self._bg_path)

        if not has_path or not bg.is_loaded_and_valid:
            self._thumb_label.clear()
            self._thumb_label.setText("未设置")
            self._bg_name_label.setText("（默认：纯色背景）")
            self._remove_btn.setEnabled(False)
            self._bg_invalid_label.hide()
            return

        abs_path = local_db.resolve_bg_path(self._bg_path)
        if not abs_path:
            self._thumb_label.clear()
            self._thumb_label.setText("已丢失")
            self._bg_name_label.setText(os.path.basename(self._bg_path))
            self._remove_btn.setEnabled(True)
            self._bg_invalid_label.setText("背景图文件已失效，请重新选择")
            self._bg_invalid_label.show()
            return

        pix = QPixmap(abs_path)
        self._thumb_label.setPixmap(
            pix.scaled(_THUMB_SIZE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )
        self._bg_name_label.setText(os.path.basename(abs_path))
        self._remove_btn.setEnabled(True)
        self._bg_invalid_label.hide()

    def _on_choose_bg(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择背景图", os.path.expanduser("~"),
            "图片文件 (*.jpg *.jpeg *.png *.webp *.bmp)",
        )
        if not path:
            return

        try:
            rel_path = local_db.save_background_image(path)
        except (FileNotFoundError, ValueError, OSError) as e:
            QMessageBox.warning(self, "图片选择失败", str(e))
            return

        self._bg_path = rel_path
        bg = BackgroundManager.instance()
        bg.set_background(rel_path, self._bg_strength)
        self._refresh_bg_thumbnail()

    def _on_remove_bg(self):
        self._bg_path = ""
        BackgroundManager.instance().clear_background()
        self._refresh_bg_thumbnail()

    def _on_bg_strength_preview(self, value: int):
        self._bg_strength = value
        self._strength_value_label.setText(f"{value}%")
        BackgroundManager.instance().set_overlay_strength(value)

    # ── 按钮回调 ──

    def _on_reset(self):
        self._workers_spin.setValue(DEFAULTS["parallel_workers"])
        self._batch_spin.setValue(DEFAULTS["batch_size"])
        self._rb_system.setChecked(True)
        self._on_theme_preview(self._rb_system)

        self._bg_path = ""
        self._bg_strength = DEFAULTS["bg_overlay_strength"]
        self._strength_slider.blockSignals(True)
        self._strength_slider.setValue(self._bg_strength)
        self._strength_slider.blockSignals(False)
        self._strength_value_label.setText(f"{self._bg_strength}%")
        BackgroundManager.instance().clear_background()
        self._refresh_bg_thumbnail()

    def _on_save(self):
        old_path = self._snapshot_bg_path
        new_path = self._bg_path
        if old_path and not new_path:
            local_db.delete_background_image(old_path)

        local_db.save_app_settings(
            parallel_workers=self._workers_spin.value(),
            batch_size=self._batch_spin.value(),
            theme_mode=("system" if self._rb_system.isChecked()
                        else ("dark" if self._rb_dark.isChecked() else "light")),
            bg_image_path=self._bg_path,
            bg_overlay_strength=self._bg_strength,
        )
        self.accept()

    def _revert_and_reject(self):
        # 主题：恢复到打开对话框时磁盘上的 theme_mode
        try:
            saved = local_db.get_app_settings()
            apply_theme(QApplication.instance(), saved["theme_mode"])
        except Exception:
            pass

        # 背景：恢复快照 + 回滚可能新增的磁盘文件
        self._rollback_bg_disk_and_state()
        self.reject()

    def _rollback_bg_disk_and_state(self):
        new_only = self._bg_path and not self._snapshot_bg_path
        if new_only:
            local_db.delete_background_image(self._bg_path)
        if self._snapshot_bg_path and self._bg_path != self._snapshot_bg_path:
            if self._bg_path:
                local_db.delete_background_image(self._bg_path)

        bg = BackgroundManager.instance()
        if self._snapshot_bg_path:
            bg.set_background(self._snapshot_bg_path, self._snapshot_bg_strength)
        else:
            bg.clear_background()
            bg.set_overlay_strength(self._snapshot_bg_strength)
