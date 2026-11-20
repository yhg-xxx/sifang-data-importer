"""全局设置对话框 — 导入参数 + 主题外观

- 并行线程数 / 批次大小：导入时自动读取，下次导入生效
- 主题：亮色 / 暗色 / 跟随系统，选择后立即预览（QApplication.setStyleSheet 全局刷新）
"""

from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QGroupBox,
    QSpinBox,
    QRadioButton,
    QButtonGroup,
    QPushButton,
    QLabel,
    QApplication,
)

from app import local_db
from ui.theme import apply_theme, resolve_palette_name


DEFAULTS = {
    "parallel_workers": 4,
    "batch_size": 5000,
    "theme_mode": "system",
}


class SettingsDialog(QDialog):
    """模态设置对话框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumSize(460, 400)
        self.setModal(True)

        # 加载当前设置（只读副本；保存才写回）
        s = local_db.get_app_settings()
        self._workers = s["parallel_workers"]
        self._batch = s["batch_size"]
        self._theme = s["theme_mode"]

        self._setup_ui()

    # ── UI ──

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(18)

        layout.addWidget(self._build_import_group())
        layout.addWidget(self._build_appearance_group())
        layout.addStretch()
        layout.addLayout(self._build_button_row())

    def _build_import_group(self) -> QGroupBox:
        box = QGroupBox("导入")
        v = QVBoxLayout(box)
        v.setSpacing(14)

        # ── 并行线程数 ──
        workers_row = QHBoxLayout()
        workers_row.addWidget(QLabel("并行线程数："))
        self._workers_spin = QSpinBox()
        self._workers_spin.setRange(2, 16)
        self._workers_spin.setValue(self._workers)
        self._workers_spin.setToolTip(
            "同时写入多张表的 worker 线程数；建议 4~8。"
            "开太多会打爆数据库连接数或磁盘 I/O。"
        )
        workers_row.addWidget(self._workers_spin)
        workers_row.addStretch()
        v.addLayout(workers_row)

        # ── 批次大小 ──
        batch_row = QHBoxLayout()
        batch_row.addWidget(QLabel("批次大小："))
        self._batch_spin = QSpinBox()
        self._batch_spin.setRange(1000, 50000)
        self._batch_spin.setSingleStep(1000)
        self._batch_spin.setValue(self._batch)
        self._batch_spin.setToolTip(
            "每次批量写入 SQL Server 的行数；改大可能快但占更多内存，"
            "改小更稳但慢。默认 5000。"
        )
        batch_row.addWidget(self._batch_spin)
        batch_row.addStretch()
        v.addLayout(batch_row)

        v.addWidget(QLabel("（以上设置在下次导入时自动生效）"))

        return box

    def _build_appearance_group(self) -> QGroupBox:
        box = QGroupBox("外观")
        v = QVBoxLayout(box)
        v.setSpacing(10)

        radio_row = QHBoxLayout()

        self._rb_system = QRadioButton("跟随系统")
        self._rb_light = QRadioButton("亮色")
        self._rb_dark = QRadioButton("暗色")

        self._bg = QButtonGroup(self)
        self._bg.addButton(self._rb_system, 0)
        self._bg.addButton(self._rb_light, 1)
        self._bg.addButton(self._rb_dark, 2)

        if self._theme == "system":
            self._rb_system.setChecked(True)
        elif self._theme == "dark":
            self._rb_dark.setChecked(True)
        else:
            self._rb_light.setChecked(True)

        radio_row.addWidget(self._rb_system)
        radio_row.addWidget(self._rb_light)
        radio_row.addWidget(self._rb_dark)
        radio_row.addStretch()
        v.addLayout(radio_row)

        self._system_hint = QLabel()
        self._refresh_system_hint()
        v.addWidget(self._system_hint)

        self._bg.buttonClicked.connect(self._on_theme_preview)

        return box

    def _build_button_row(self) -> QHBoxLayout:
        row = QHBoxLayout()

        reset_btn = QPushButton("恢复默认")
        reset_btn.clicked.connect(self._on_reset)
        row.addWidget(reset_btn)

        row.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self._revert_and_reject)
        row.addWidget(cancel_btn)

        save_btn = QPushButton("保存")
        save_btn.setProperty("class", "primary")
        save_btn.clicked.connect(self._on_save)
        row.addWidget(save_btn)

        return row

    # ── 交互 ──

    def _refresh_system_hint(self):
        """system 模式下显示当前 Windows 检测到的主题。"""
        if self._rb_system.isChecked():
            actual = resolve_palette_name("system")
            label = "暗色" if actual == "dark" else "亮色"
            self._system_hint.setText(f"（当前 Windows 主题：{label}；切换系统主题时应用会自动跟随）")
            self._system_hint.show()
        else:
            self._system_hint.hide()

    def _on_theme_preview(self, btn: QRadioButton):
        """主题选择立即预览（实时调用 apply_theme 全局刷新）。"""
        self._refresh_system_hint()

        mode = "system" if btn is self._rb_system else (
            "dark" if btn is self._rb_dark else "light"
        )
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, mode)

    def _on_reset(self):
        """恢复默认：先预览主题，再恢复 spinbox 值。"""
        self._workers_spin.setValue(DEFAULTS["parallel_workers"])
        self._batch_spin.setValue(DEFAULTS["batch_size"])
        # 主题改完立即预览
        self._rb_system.setChecked(True)
        self._on_theme_preview(self._rb_system)

    def _on_save(self):
        settings = local_db.get_app_settings()  # 先读当前，确定之前是什么主题
        old_theme = settings["theme_mode"]

        new_workers = self._workers_spin.value()
        new_batch = self._batch_spin.value()
        if self._rb_system.isChecked():
            new_theme = "system"
        elif self._rb_dark.isChecked():
            new_theme = "dark"
        else:
            new_theme = "light"

        try:
            local_db.save_app_settings(
                parallel_workers=new_workers,
                batch_size=new_batch,
                theme_mode=new_theme,
            )
        except Exception:
            pass

        # 主题如果和之前不同，apply_theme 已经在预览阶段调过了；
        # 保存本身只是持久化，不需要再 apply 一次。

        self.accept()

    def _revert_and_reject(self):
        """取消：把主题恢复到保存前的状态。"""
        # 读保存前的 theme_mode（磁盘上的值）
        try:
            saved = local_db.get_app_settings()
            app = QApplication.instance()
            if app is not None:
                apply_theme(app, saved["theme_mode"])
        except Exception:
            pass
        self.reject()
