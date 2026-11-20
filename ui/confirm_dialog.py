"""确认对话框 - 显示选中的 sheet 映射"""

from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QTableWidget,
    QTableWidgetItem,
    QPushButton,
    QLabel,
    QAbstractItemView,
    QCheckBox,
)
from PySide6.QtCore import Qt

from ui.theme import current_theme


class ConfirmDialog(QDialog):
    """确认导入/验证的模态对话框，展示 sheet→表名映射。

    导入模式下额外显示「并行导入」checkbox（多线程同时写入不同表）；
    线程数已统一到菜单栏「设置」对话框管理，此处仅决定本次是否启用并行。
    验证模式下并行区隐藏。
    """

    def __init__(self, action_label: str, selected_sheets: list[dict],
                 filepath: str, parent=None, warning: str = ""):
        """
        参数:
            action_label: "导入" 或 "验证"（用于标题和文案）
            selected_sheets: [{"sheet_name": str, "table_name": str}, ...]
            filepath: Excel 文件路径
            warning: 可选的加粗警示文案（如「只导入部分表」的后果说明）
        """
        super().__init__(parent)
        self.setWindowTitle(f"确认{action_label}")
        self.setMinimumSize(480, 340)
        self.setModal(True)

        self._action_label = action_label
        self._selected_sheets = selected_sheets
        self._warning = warning
        self._confirmed = False
        self._is_import = action_label == "导入"

        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        # ── 顶部提示 ──
        self._header_label = QLabel(
            f"即将{self._action_label}以下 {len(self._selected_sheets)} 个 Sheet："
        )
        self._header_label.setObjectName("dialogTitle")
        layout.addWidget(self._header_label)

        # ── 警示行（如「只导部分表」的后果，加粗比正文更醒目） ──
        if self._warning:
            warn_label = QLabel(self._warning)
            warn_label.setWordWrap(True)
            warn_label.setStyleSheet(
                f"color: {current_theme()['WARNING']}; font-weight: 600;"
            )
            layout.addWidget(warn_label)

        # ── 表格（3列） ──
        columns = ["序号", "Sheet名称", "数据库表名"]

        self._table = QTableWidget()
        self._table.setColumnCount(len(columns))
        self._table.setHorizontalHeaderLabels(columns)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(34)

        self._table.setColumnWidth(0, 60)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 180)

        self._table.setRowCount(len(self._selected_sheets))
        for i, item in enumerate(self._selected_sheets):
            idx_item = QTableWidgetItem(str(i + 1))
            idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(i, 0, idx_item)

            self._table.setItem(i, 1, QTableWidgetItem(item["sheet_name"]))
            self._table.setItem(i, 2, QTableWidgetItem(item["table_name"]))

        layout.addWidget(self._table, 1)

        # ── 并行导入 checkbox（仅导入模式显示；默认不勾，每次手动选） ──
        if self._is_import:
            self._parallel_box = QCheckBox(
                "启用并行导入（多线程同时写入不同表，线程数见「设置」）"
            )
            self._parallel_box.setToolTip(
                "每张表独立事务，并行导入会同时向多张表写入；"
                "单张表仍保持串行写入。建议 4~8 线程，改线程数请去菜单「设置」。"
            )
            layout.addWidget(self._parallel_box)

        # ── 按钮 ──
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self._cancel_btn = QPushButton("取消")
        self._cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self._cancel_btn)

        self._confirm_btn = QPushButton("确认")
        self._confirm_btn.setMinimumWidth(80)
        self._confirm_btn.setProperty("class", "primary")
        self._confirm_btn.clicked.connect(self._on_confirm)
        btn_layout.addWidget(self._confirm_btn)
        layout.addLayout(btn_layout)

    def settings(self) -> dict:
        """对外暴露当前配置。

        返回:
            {"parallel_enabled": bool}
        """
        if not self._is_import:
            return {"parallel_enabled": False}
        return {"parallel_enabled": self._parallel_box.isChecked()}

    def _on_confirm(self):
        self._confirmed = True
        self.accept()

    def is_confirmed(self) -> bool:
        return self._confirmed
