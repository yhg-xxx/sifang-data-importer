"""主窗口"""

import time

from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QFrame,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLabel,
    QApplication,
    QCheckBox,
    QTableWidget,
    QTableWidgetItem,
    QAbstractItemView,
    QHeaderView,
    QFileDialog,
    QMessageBox,
    QLineEdit,
)
from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence

from app import excel_reader, local_db
from app.constants import ERROR_CONTACT
from ui.import_dialog import ImportDialog
from ui.validate_dialog import ValidateDialog
from ui.dedup_settings_dialog import DedupSettingsDialog
from ui.dedup_dialog import DedupDialog
from ui.connection_dialog import ConnectionDialog
from ui.sheet_directory_dialog import SheetDirectoryDialog
from ui.column_mapping_dialog import ColumnMappingDialog
from ui.toast import toast
from ui.confirm_dialog import ConfirmDialog
from ui.background import BackgroundManager
from ui.theme import current_theme


class SheetReaderWorker(QThread):
    """后台线程：读取 Excel 全部 sheet 名称。"""
    result_ready = Signal(list)   # 不遮蔽 QThread.finished（线程退出收尾要用）
    error = Signal(str)

    def __init__(self, filepath: str, parent=None):
        super().__init__(parent)
        self._filepath = filepath

    def run(self):
        try:
            sheets = excel_reader.read_sheets(self._filepath)
            self.result_ready.emit(sheets)
        except Exception as e:
            self.error.emit(str(e))


class MainWindow(QMainWindow):
    """用户成功连接数据库后显示的主窗口。"""

    connection_switch_requested = Signal(object)   # 携带 (conn, db_info, schema, name)
    hidden_to_tray = Signal()   # 关窗被改为隐藏到托盘时发出（托盘据此气泡提示）

    def __init__(self, conn, db_info: str, schema: str = "dbo", connection_name: str = "", parent=None):
        super().__init__(parent)
        self._conn = conn
        self._db_info = db_info
        self._schema = schema
        self._connection_name = connection_name
        # 本次会话实际使用的连接参数快照：导入 worker 用它建连，
        # 不依赖 local.db 的 is_last_used 记录（双开实例时可能被另一实例改写）
        self._db_params = local_db.get_last_connection() or {}
        self._excel_path = ""
        self._sheets = []
        self._reader_worker = None
        self._load_timer = None
        self._load_start_time = 0.0
        self._loading_file_name = ""
        self._updating_header = False  # 防止表头 checkbox 更新递归
        self._anchor_row = -1  # Shift 范围勾选的锚点行
        self._filter_keyword = ""       # 当前生效的筛选关键词（小写，空 = 无筛选）
        self._filter_unchecked = set()  # 因筛选被取消勾选的行（增量取消清单，可回退）
        self._minimize_to_tray = False  # 托盘可用时由 main.py 置 True：关窗改为隐藏到托盘
        self._force_close = False       # 切换连接 / 托盘退出时置 True：绕过隐藏逻辑真正关窗
        self._help_dlg = None  # 使用说明窗口（非模态，复用同一实例）
        self._dir_dlg = None  # Sheet名-表映射窗口（非模态，复用同一实例）
        self._mapping_dlg = None  # 列映射窗口（非模态，复用同一实例）

        self.setWindowTitle("四方信息源入库")
        self.setMinimumSize(900, 620)

        self._setup_ui()
        self._setup_status_bar()

        # 注册为背景图的唯一目标窗口；BackgroundManager 会在 closeEvent accept 前清理
        BackgroundManager.instance().set_target_window(self)

    def _setup_ui(self):
        # ── 菜单栏 ──
        menu_bar = self.menuBar()

        switch_conn_action = QAction("连接管理", self)
        switch_conn_action.setShortcut(QKeySequence("Ctrl+Shift+C"))
        switch_conn_action.triggered.connect(self._switch_connection)
        menu_bar.addAction(switch_conn_action)

        dir_action = QAction("Sheet名-表映射", self)
        dir_action.setShortcut(QKeySequence("Ctrl+N"))
        dir_action.triggered.connect(self._open_sheet_directory)
        menu_bar.addAction(dir_action)

        mapping_action = QAction("列映射", self)
        mapping_action.triggered.connect(self._open_column_mapping)
        menu_bar.addAction(mapping_action)

        settings_action = QAction("设置", self)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self._open_settings)
        menu_bar.addAction(settings_action)

        about_action = QAction("使用说明", self)
        about_action.triggered.connect(self._show_about)
        menu_bar.addAction(about_action)

        check_update_action = QAction("检查更新", self)
        check_update_action.triggered.connect(self._check_update)
        menu_bar.addAction(check_update_action)

        # ── 读取计时器 ──
        self._load_timer = QTimer(self)
        self._load_timer.setInterval(1000)
        self._load_timer.timeout.connect(self._update_load_timer_label)

        # ── 中央控件 ──
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # ── 文件选择区 ──
        file_layout = QHBoxLayout()
        self._file_label = QLabel("未选择文件")
        self._file_label.setWordWrap(True)
        self._file_label.setProperty("secondary", True)
        file_layout.addWidget(self._file_label, 1)

        # 搜索框（紧靠「选择文件」左侧）：按 Sheet 名称即时过滤下方表格
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("搜索 Sheet 名称...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setFixedWidth(220)
        self._search_edit.setToolTip("输入关键词即时过滤（Ctrl+F 聚焦，Esc 清空）")
        self._search_edit.textChanged.connect(self._apply_filter)
        self._search_edit.installEventFilter(self)   # 接管 Esc：清空而非关窗
        file_layout.addWidget(self._search_edit)
        file_layout.addSpacing(10)

        self._select_btn = QPushButton("选择文件")
        self._select_btn.clicked.connect(self._select_file)
        file_layout.addWidget(self._select_btn)

        self._clear_btn = QPushButton("清除文件")
        self._clear_btn.setVisible(False)
        self._clear_btn.clicked.connect(self._clear_file)
        file_layout.addWidget(self._clear_btn)
        layout.addLayout(file_layout)

        # ── Sheet 概览（白色卡片：表格 + 全选行） ──
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(12, 8, 12, 8)
        card_layout.setSpacing(6)

        self._sheet_table = QTableWidget()
        self._sheet_table.setObjectName("innerTable")
        self._sheet_table.setColumnCount(4)
        self._sheet_table.setHorizontalHeaderLabels([
            "", "序号", "Sheet名称", "最后导入时间",
        ])
        self._sheet_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._sheet_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._sheet_table.setAlternatingRowColors(True)
        self._sheet_table.setShowGrid(False)
        self._sheet_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self._sheet_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._sheet_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._sheet_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._sheet_table.verticalHeader().setVisible(False)
        self._sheet_table.verticalHeader().setDefaultSectionSize(38)

        # 列0固定宽度（给 checkbox 留足够空间）
        self._sheet_table.setColumnWidth(0, 50)

        # Ctrl+F 聚焦搜索框（搜索框本体在文件选择行，「选择文件」左侧）
        find_action = QAction("搜索 Sheet", self)
        find_action.setShortcut(QKeySequence.Find)
        find_action.triggered.connect(self._focus_search)
        self.addAction(find_action)

        card_layout.addWidget(self._sheet_table, 1)

        # 全选行（卡片底部：全选 checkbox + 已选计数）
        header_cb_layout = QHBoxLayout()
        self._header_cb = QCheckBox("全选")
        self._header_cb.setTristate(True)   # 部分可见行选中时显示半勾（区分于全不勾）
        self._header_cb.setChecked(True)
        self._header_cb.stateChanged.connect(self._on_header_checkbox_clicked)
        header_cb_layout.addWidget(self._header_cb)

        self._count_label = QLabel("")
        self._count_label.setProperty("secondary", True)
        header_cb_layout.addWidget(self._count_label)
        header_cb_layout.addStretch()
        card_layout.addLayout(header_cb_layout)

        layout.addWidget(card, 1)

        # ── 按钮区 ──
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self._dedup_btn = QPushButton("开始去重")
        self._dedup_btn.setEnabled(False)
        self._dedup_btn.setMinimumWidth(120)
        self._dedup_btn.setMinimumHeight(36)
        self._dedup_btn.clicked.connect(self._start_dedup)
        btn_layout.addWidget(self._dedup_btn)

        btn_layout.addSpacing(16)

        self._validate_btn = QPushButton("验证数据")
        self._validate_btn.setEnabled(False)
        self._validate_btn.setMinimumWidth(120)
        self._validate_btn.setMinimumHeight(36)
        self._validate_btn.clicked.connect(self._start_validate)
        btn_layout.addWidget(self._validate_btn)

        btn_layout.addSpacing(16)

        self._import_btn = QPushButton("开始导入")
        self._import_btn.setProperty("class", "primary")
        self._import_btn.setEnabled(False)
        self._import_btn.setMinimumWidth(120)
        self._import_btn.setMinimumHeight(36)
        self._import_btn.clicked.connect(self._start_import)
        btn_layout.addWidget(self._import_btn)

        btn_layout.addStretch()
        layout.addLayout(btn_layout)

    def _setup_status_bar(self):
        # 左侧普通控件而非 showMessage 临时消息（两者都会被菜单悬停触发的
        # StatusTip 临时消息顶掉），配合 eventFilter 拦截 StatusTip 事件即始终显示
        if self._connection_name:
            text = f"当前连接: {self._connection_name}  |  {self._db_info}"
        else:
            text = f"已连接: {self._db_info}"
        label = QLabel(text)
        label.setProperty("secondary", True)
        self.statusBar().addWidget(label)
        self.statusBar().installEventFilter(self)

    def eventFilter(self, obj, event):
        """吞掉状态栏的 StatusTip 事件（菜单悬停触发），防止顶掉左侧连接信息；
        另接管搜索框的 Esc：清空关键词而不关窗口、不冒泡。
        """
        if obj is self.statusBar() and event.type() == QEvent.Type.StatusTip:
            return True
        if (obj is getattr(self, "_search_edit", None)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self._search_edit.clear()   # 触发 textChanged -> _apply_filter 还原
            return True
        return super().eventFilter(obj, event)

    def closeEvent(self, event):
        """文件读取中拦截关窗：运行中的读取线程随窗口析构会直接崩溃。

        托盘可用时，点 ✕ 每次弹窗询问：直接退出（默认）或最小化到托盘；
        Esc 关掉询问框则取消本次关窗。切换连接 / 托盘退出走 _force_close，不询问。
        """
        if self._reader_worker is not None:
            toast.warning(self, "正在读取文件，请等待读取完成后再关闭")
            event.ignore()
            return
        if self._minimize_to_tray and not self._force_close:
            box = QMessageBox(self)
            box.setWindowTitle("关闭程序")
            box.setIcon(QMessageBox.Icon.Question)
            box.setText("要直接退出程序，还是最小化到系统托盘继续运行？")
            btn_exit = box.addButton("直接退出", QMessageBox.ButtonRole.YesRole)
            btn_tray = box.addButton("最小化到托盘", QMessageBox.ButtonRole.NoRole)
            btn_cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_exit)    # 默认：直接退出
            # 不显式指定时，Esc/点弹窗 ✕ 会自动触发默认按钮（=直接退出），
            # 必须指定取消按钮兜底，让 ✕/Esc 的语义是“取消关窗”
            box.setEscapeButton(btn_cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_exit:
                BackgroundManager.instance().set_target_window(None)
                event.accept()
                return
            if clicked is btn_tray:
                event.ignore()
                self.hide()
                self.hidden_to_tray.emit()
                return
            event.ignore()   # 取消（按钮 / Esc / 点弹窗 ✕）：窗口保持打开
            return

        # 非托盘模式 / _force_close=True：直接关窗
        BackgroundManager.instance().set_target_window(None)
        super().closeEvent(event)

    def _switch_connection(self):
        """切换连接：先弹连接对话框，**连接成功才**关旧连接与旧窗口。

        「延后销毁」而非「先关后弹」，是为了让取消成为真正的无操作——旧连接与
        旧窗口都还在，用户原样回到切换前的状态（旧实现先 close 连接与窗口，
        取消时无处可退，main.py 的同一个 return 会把整个程序关掉）。

        另注意必须先 exec() 拿到结果再关窗口：对话框是主窗口的子窗口，
        父窗口一关它跟着析构，结果就读不到了。
        """
        if self._reader_worker is not None:
            toast.warning(self, "正在读取文件，请等待读取完成后再切换连接")
            return

        dialog = ConnectionDialog(self, mode="switch")
        if dialog.exec() != ConnectionDialog.DialogCode.Accepted:
            return   # 取消：旧连接与旧窗口原样保留

        conn = dialog.connection
        if conn is None:
            return   # 防御：Accepted 但未拿到连接，按取消处理

        schema = dialog.schema
        conn_name = dialog.connection_name
        cfg = local_db.get_last_connection()
        db_info = (
            f"{cfg['server']}/{cfg['database']} (schema: {schema})" if cfg else ""
        )

        # 新连接已建立、已写入 local_db，现在才销毁旧的一切
        try:
            if self._conn:
                self._conn.close()
        except Exception:
            pass

        self.connection_switch_requested.emit((conn, db_info, schema, conn_name))
        self._force_close = True   # 切换连接需真正关窗，不能隐藏到托盘
        self.close()

    def _select_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择数据文件",
            "",
            "Excel 文件 (*.xlsx)",
        )
        if not path:
            return

        self._load_file(path)

    def _load_file(self, path: str):
        """载入指定 Excel：设路径并后台读取 Sheet（选择文件与去重完成后自动切换共用）。"""
        self._excel_path = path
        file_name = path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        self._set_loading_state(file_name)

        # 后台线程读取 Excel，避免 UI 冻结；线程退出后清理引用并 deleteLater
        worker = SheetReaderWorker(path)
        worker.result_ready.connect(self._on_sheets_loaded)
        worker.error.connect(self._on_sheets_error)
        worker.finished.connect(self._on_reader_finished)
        self._reader_worker = worker
        worker.start()

    def _on_reader_finished(self):
        """读取线程真正退出：清理引用（线程存活期间据此拦截切连接/关窗）。"""
        worker = self._reader_worker
        self._reader_worker = None
        if worker is not None:
            worker.deleteLater()

    def _set_loading_state(self, file_name: str):
        """进入加载状态：禁用选择按钮、显示进度提示。"""
        self._select_btn.setEnabled(False)
        self._clear_btn.setVisible(False)
        self._import_btn.setEnabled(False)
        self._validate_btn.setEnabled(False)
        self._dedup_btn.setEnabled(False)
        self._file_label.setText(f"正在读取: {file_name} ...")
        self._sheet_table.setRowCount(0)
        self._reset_filter()

        self._loading_file_name = file_name
        self._load_start_time = time.time()
        self._load_timer.start()

    def _on_sheets_loaded(self, sheets: list):
        """后台读取完成，更新界面。"""
        elapsed = int(time.time() - self._load_start_time)
        self._load_timer.stop()
        self._sheets = sheets
        self._update_sheet_info()
        self._import_btn.setEnabled(True)
        self._validate_btn.setEnabled(True)
        self._dedup_btn.setEnabled(True)
        self._select_btn.setEnabled(True)
        self._clear_btn.setVisible(True)

        file_name = self._excel_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        self._file_label.setText(f"已选择: {file_name}（读取用时 {elapsed}s）")
        toast.success(self, f"读取完成：共 {len(sheets)} 个 Sheet")

        # 检测上次导入失败的 Sheet，提示一键只勾选它们补录
        self._offer_failed_reimport()

    def _on_sheets_error(self, error_msg: str):
        """后台读取失败，恢复界面。"""
        self._load_timer.stop()
        QMessageBox.critical(self, "读取失败", f"无法读取文件：{error_msg}")
        self._sheets = []
        self._excel_path = ""
        self._import_btn.setEnabled(False)
        self._validate_btn.setEnabled(False)
        self._dedup_btn.setEnabled(False)
        self._select_btn.setEnabled(True)
        self._clear_btn.setVisible(False)
        self._file_label.setText("未选择文件")
        self._sheet_table.setRowCount(0)
        self._reset_filter()

    def _clear_file(self):
        """清除当前选择的 Excel 文件，恢复初始状态。"""
        if self._load_timer is not None:
            self._load_timer.stop()
        self._excel_path = ""
        self._sheets = []
        self._sheet_table.setRowCount(0)
        self._reset_filter()
        self._import_btn.setEnabled(False)
        self._validate_btn.setEnabled(False)
        self._dedup_btn.setEnabled(False)
        self._clear_btn.setVisible(False)
        self._file_label.setText("未选择文件")

    def _update_load_timer_label(self):
        """每秒更新加载中的已用时间。"""
        elapsed = int(time.time() - self._load_start_time)
        self._file_label.setText(f"正在读取: {self._loading_file_name} ... (已用时 {elapsed}s)")

    def _update_sheet_info(self):
        # 表格即将整体重建：先清空搜索框与取消清单，避免旧关键词过滤掉新行
        self._reset_filter()

        # 从 SQLite 获取 sheet→最后导入时间/导入状态 的映射
        mappings = local_db.get_sheet_names()
        time_map = {m["sheet_name"]: m["last_import_time"] for m in mappings}
        failed_set = {
            m["sheet_name"] for m in mappings if m.get("last_import_status") == "failed"
        }

        self._anchor_row = -1  # 表格重建后重置 Shift 锚点
        self._sheet_table.setRowCount(len(self._sheets))
        for i, sheet in enumerate(self._sheets):
            name = sheet["sheet_name"]

            # 勾选框（列0）— QCheckBox 包裹在居中容器中
            cb = QCheckBox()
            cb.setChecked(True)
            cb.setProperty("row", i)
            cb.stateChanged.connect(self._on_row_check_changed)
            cb.clicked.connect(self._on_row_check_clicked)
            wrapper = QWidget()
            wrapper_layout = QHBoxLayout(wrapper)
            wrapper_layout.setContentsMargins(0, 0, 0, 0)
            wrapper_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wrapper_layout.addWidget(cb)
            self._sheet_table.setCellWidget(i, 0, wrapper)

            # 序号（列1）
            idx_item = QTableWidgetItem(str(i + 1))
            idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._sheet_table.setItem(i, 1, idx_item)

            # Sheet名称（列2）— 上次导入失败的 Sheet 标红提示待补录
            name_item = QTableWidgetItem(name)
            if name in failed_set:
                name_item.setForeground(QBrush(QColor(current_theme()['DANGER'])))
                name_item.setToolTip("上次导入失败：待业务修正后补录")
            self._sheet_table.setItem(i, 2, name_item)

            # 最后导入时间（列3）
            last_time = time_map.get(name, "")
            time_item = QTableWidgetItem(last_time if last_time else "—")
            time_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._sheet_table.setItem(i, 3, time_item)

        # 初始化表头 checkbox 为全选状态
        self._update_header_check_state()

    def _get_checkbox(self, row: int) -> QCheckBox | None:
        """从指定行的列0 cellWidget 中提取 QCheckBox。"""
        w = self._sheet_table.cellWidget(row, 0)
        if isinstance(w, QCheckBox):
            return w
        # 包裹在居中容器中时，从 layout 中取第一个子 widget
        if isinstance(w, QWidget):
            layout = w.layout()
            if layout and layout.count() > 0:
                item = layout.itemAt(0)
                if item and isinstance(item.widget(), QCheckBox):
                    return item.widget()
        return None

    def _focus_search(self):
        """Ctrl+F：聚焦搜索框并全选，便于直接覆盖上一次关键词。"""
        self._search_edit.setFocus()
        self._search_edit.selectAll()

    def _apply_filter(self, text: str):
        """按关键词过滤行，并维持「隐藏即未勾选」不变式。

        规则（增量取消清单）：隐藏一个仍勾着的行 -> 取消勾选并记入清单；
        重新可见 -> 若在清单中则勾回并出清单；清空关键词 -> 清单里的行全部勾回。
        这样「输入即收窄选区」全程可回退（清空关键词即还原），且系统只回退
        自己造成的取消——用户手动点过的行在 _on_row_check_clicked 里已出清单。
        """
        keyword = text.strip().lower()
        self._filter_keyword = keyword

        self._updating_header = True   # 批量改勾选期间抑制表头逐行重算
        for row in range(self._sheet_table.rowCount()):
            name_item = self._sheet_table.item(row, 2)
            name = name_item.text().lower() if name_item else ""
            visible = (not keyword) or (keyword in name)
            self._sheet_table.setRowHidden(row, not visible)

            cb = self._get_checkbox(row)
            if cb is None:
                continue
            if not visible:
                if cb.isChecked():
                    cb.setChecked(False)
                    self._filter_unchecked.add(row)
            elif row in self._filter_unchecked:
                cb.setChecked(True)
                self._filter_unchecked.discard(row)
        self._updating_header = False

        self._anchor_row = -1   # 锚点行可能已被隐藏，跨隐藏行的区间勾选会误伤
        self._update_header_check_state()

    def _reset_filter(self):
        """清空搜索框与取消清单，并取消所有行的隐藏（含把清单里的行勾回）。

        表格重建（换文件 / 清除文件）时必须调用：否则新文件的 Sheet 列表会被上一个
        文件的关键词静默过滤掉一批，看起来像「文件读出来少了」。
        """
        for row in self._filter_unchecked:
            cb = self._get_checkbox(row)
            if cb:
                cb.setChecked(True)
        self._filter_unchecked.clear()

        self._filter_keyword = ""
        self._search_edit.blockSignals(True)   # 避免 clear() 反过来触发一次过滤
        self._search_edit.clear()
        self._search_edit.blockSignals(False)

        for row in range(self._sheet_table.rowCount()):
            self._sheet_table.setRowHidden(row, False)
        self._update_header_check_state()

    def _visible_rows(self) -> list[int]:
        """当前未被筛选隐藏的行号。

        过滤只改显隐、不重排：行索引 ≡ self._sheets 索引 ≡ checkbox 的 row 属性，
        因此 _get_selected_sheets / Shift 区间勾选 / _refresh_import_states 都不受影响。
        """
        return [
            row for row in range(self._sheet_table.rowCount())
            if not self._sheet_table.isRowHidden(row)
        ]

    def _is_row_checked(self, row: int) -> bool:
        cb = self._get_checkbox(row)
        return bool(cb and cb.isChecked())

    def _update_header_check_state(self):
        """根据**可见行**的 checkbox 状态更新表头 checkbox（三态）与计数标签。

        只统计可见行：筛选生效时隐藏行的勾选恒为取消（见 _apply_filter），
        若把隐藏行也算进来，表头会在「部分可见行选中」时错误地显示为已全选。
        """
        if self._updating_header:
            return
        self._updating_header = True

        total = self._sheet_table.rowCount()
        visible = self._visible_rows()
        checked_count = sum(1 for row in range(total) if self._is_row_checked(row))
        checked_visible = sum(1 for row in visible if self._is_row_checked(row))

        if visible and checked_visible == len(visible):
            self._header_cb.setCheckState(Qt.CheckState.Checked)
        elif checked_visible == 0:
            self._header_cb.setCheckState(Qt.CheckState.Unchecked)
        else:
            self._header_cb.setCheckState(Qt.CheckState.PartiallyChecked)

        text = f"已选 {checked_count}/{total}"
        if self._filter_keyword:
            text += " · 无匹配 Sheet" if not visible else f" · 显示 {len(visible)}"
        self._count_label.setText(text)

        self._updating_header = False

    def _on_row_check_changed(self):
        """任一行 checkbox 状态变化时，刷新表头 checkbox。"""
        self._update_header_check_state()

    def _on_row_check_clicked(self, checked: bool):
        """用户点击行首勾选框时触发。

        按住 Shift 点击时，将「上次点击的锚点行 → 当前行」整段设为同一勾选状态。
        """
        cb = self.sender()
        if cb is None:
            return
        row_prop = cb.property("row")
        if row_prop is None:
            return
        row = int(row_prop)
        if row < 0:
            return

        shift_held = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        if shift_held and self._anchor_row != -1 and row != self._anchor_row:
            self._set_range_checked(self._anchor_row, row, checked)

        # 用户显式操作过该行：移出取消清单，系统不再自动勾回（清单只装「筛选造成」的取消）
        self._filter_unchecked.discard(row)

        self._anchor_row = row

    def _set_range_checked(self, start: int, end: int, checked: bool):
        """将 start..end 行的勾选状态统一设为 checked（Shift 范围勾选）。

        跳过被筛选隐藏的行：它们已是未勾选状态，若一并勾上会与「隐藏即未勾选」
        的不变式冲突，且用户看不见被殃及的行。
        """
        lo, hi = min(start, end), max(start, end)
        self._updating_header = True
        for row in range(lo, hi + 1):
            if self._sheet_table.isRowHidden(row):
                continue
            cb = self._get_checkbox(row)
            if cb and cb.isChecked() != checked:
                cb.setChecked(checked)
        self._updating_header = False
        self._update_header_check_state()

    def _on_header_checkbox_clicked(self):
        """全选 checkbox 被点击：只作用于**可见行**（反向切换）。

        目标状态取「可见行是否已全勾」的相反数，而不是取 checkbox 自身状态的相反数：
        三态下 Qt 会把 PartiallyChecked 循环成 Checked，按自身状态取反会得到相反结果。
        改完立即重算显示状态，覆盖掉 Qt 那次循环的痕迹。
        """
        if self._updating_header:
            return

        self._anchor_row = -1  # 全选操作后重置 Shift 锚点
        visible = self._visible_rows()
        all_checked = bool(visible) and all(self._is_row_checked(r) for r in visible)
        target = not all_checked

        self._updating_header = True
        for row in visible:
            cb = self._get_checkbox(row)
            if cb:
                cb.setChecked(target)
        self._updating_header = False
        self._update_header_check_state()

    def _refresh_import_states(self):
        """导入完成后刷新最后导入时间列与失败红标。"""
        if not self._sheets:
            return
        mappings = local_db.get_sheet_names()
        time_map = {m["sheet_name"]: m["last_import_time"] for m in mappings}
        failed_set = {
            m["sheet_name"] for m in mappings if m.get("last_import_status") == "failed"
        }
        for i, sheet in enumerate(self._sheets):
            name = sheet["sheet_name"]
            last_time = time_map.get(name, "")
            time_item = QTableWidgetItem(last_time if last_time else "—")
            time_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._sheet_table.setItem(i, 3, time_item)

            name_item = self._sheet_table.item(i, 2)
            if name_item:
                if name in failed_set:
                    name_item.setForeground(QBrush(QColor(current_theme()['DANGER'])))
                    name_item.setToolTip("上次导入失败：待业务修正后补录")
                else:
                    name_item.setForeground(QBrush(QColor(current_theme()['TEXT'])))
                    name_item.setToolTip("")

    def _open_sheet_directory(self):
        """打开「Sheet名-表映射」窗口（非模态，可边看边操作）。"""
        if self._dir_dlg is None:
            self._dir_dlg = SheetDirectoryDialog(self)
        self._dir_dlg.reload_data()  # 每次打开刷新（上次打开期间可能有导入更新了时间列）
        self._dir_dlg.show()
        self._dir_dlg.raise_()
        self._dir_dlg.activateWindow()

    def _open_column_mapping(self):
        """打开「列映射」窗口（非模态，可边看边操作）。"""
        if self._mapping_dlg is None:
            self._mapping_dlg = ColumnMappingDialog(self)
        self._mapping_dlg.reload_data()
        self._mapping_dlg.show()
        self._mapping_dlg.raise_()
        self._mapping_dlg.activateWindow()

    def _open_settings(self):
        """打开「设置」对话框（模态）。"""
        from ui.settings_dialog import SettingsDialog
        dlg = SettingsDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def _show_about(self):
        """打开「使用说明」帮助窗口（非模态，可边看边操作）。"""
        if self._help_dlg is None:
            from ui.help_dialog import HelpDialog
            self._help_dlg = HelpDialog(self)
        self._help_dlg.show()
        self._help_dlg.raise_()
        self._help_dlg.activateWindow()

    def _check_update(self):
        """菜单「检查更新」：手动触发更新检查与下载流程。"""
        from ui.update_dialog import manual_check_update
        manual_check_update(self)

    def _get_selected_sheets(self) -> list[dict]:
        """收集勾选的 sheet，通过 SQLite 映射查找对应表名。

        返回:
            [{"sheet_name": str, "table_name": str}, ...]
        """
        # 获取 SQLite 映射
        mappings = local_db.get_sheet_names()
        sheet_to_table = {m["sheet_name"]: m["table_name"] for m in mappings}

        selected = []
        missing_mapping = []

        for row in range(self._sheet_table.rowCount()):
            cb = self._get_checkbox(row)
            if cb and cb.isChecked():
                name_item = self._sheet_table.item(row, 2)
                sheet_name = name_item.text() if name_item else ""

                table_name = sheet_to_table.get(sheet_name)
                if table_name:
                    selected.append({
                        "sheet_name": sheet_name,
                        "table_name": table_name,
                    })
                else:
                    missing_mapping.append(sheet_name)

        if missing_mapping:
            names = "、".join(missing_mapping)
            QMessageBox.warning(
                self, "映射缺失",
                f"以下 Sheet 在本地数据库中找不到对应的表映射，请检查：\n{names}\n\n{ERROR_CONTACT}"
            )
            return []

        # 多个 Sheet 映射到同一张表时，后导入的会清掉先导入的（逐表先 DELETE），
        # 必须提前拦截，否则用户看到「全部成功」实际只剩最后一张的数据
        table_to_sheets = {}
        for item in selected:
            table_to_sheets.setdefault(item["table_name"], []).append(item["sheet_name"])
        conflicts = {t: ss for t, ss in table_to_sheets.items() if len(ss) > 1}
        if conflicts:
            lines = "\n".join(
                f"  表 {t} ← {'、'.join(ss)}" for t, ss in conflicts.items()
            )
            QMessageBox.warning(
                self, "表映射冲突",
                "以下多个 Sheet 映射到了同一张数据库表，同时导入会导致"
                "先导入的数据被后导入的覆盖：\n"
                f"{lines}\n"
                "请在菜单「Sheet名-表映射」中修正后重试。"
            )
            return []

        return selected

    def _start_import(self):
        if not self._conn or not self._excel_path:
            return

        if not self._any_sheet_checked():
            toast.warning(self, "请先勾选至少一个 Sheet 后再导入")
            return

        selected = self._get_selected_sheets()
        if not selected:
            return

        # 确认对话框：只选了部分表时加粗警示——未勾选的表不会被清空，
        # 而是保持数据库中原有数据不变（搜索筛选会把隐藏行取消勾选，这是
        # 「敲错一个关键词就静默漏导」的最后一道防线）
        skipped = len(self._sheets) - len(selected)
        warning = ""
        if skipped > 0:
            warning = (
                f"本次只导入 {len(selected)}/{len(self._sheets)} 张表："
                f"其余 {skipped} 张表不会被清空，将保持数据库中原有数据不变。"
            )
        confirm = ConfirmDialog("导入", selected, self._excel_path, self, warning=warning)
        confirm_result = confirm.exec()
        parallel_enabled = False
        if confirm_result == ConfirmDialog.DialogCode.Accepted:
            parallel_enabled = confirm.settings()["parallel_enabled"]
        confirm.deleteLater()
        if confirm_result != ConfirmDialog.DialogCode.Accepted:
            return

        dialog = ImportDialog(
            self._excel_path, self._schema, selected, self._db_params,
            parallel_enabled=parallel_enabled,
            parent=self,
        )
        dialog.exec()
        dialog.deleteLater()
        self._refresh_import_states()

    def _start_validate(self):
        if not self._excel_path:
            return

        if not self._any_sheet_checked():
            toast.warning(self, "请先勾选至少一个 Sheet 后再验证")
            return

        selected = self._get_selected_sheets()
        if not selected:
            return

        # 确认对话框
        confirm = ConfirmDialog("验证", selected, self._excel_path, self)
        confirm_result = confirm.exec()
        confirm.deleteLater()
        if confirm_result != ConfirmDialog.DialogCode.Accepted:
            return

        dialog = ValidateDialog(self._excel_path, selected, self)
        dialog.exec()
        dialog.deleteLater()

    def _get_selected_sheet_names(self) -> list[str]:
        """收集勾选的 sheet 名称（去重只按名称处理，不涉及表映射）。"""
        names = []
        for row in range(self._sheet_table.rowCount()):
            cb = self._get_checkbox(row)
            if cb and cb.isChecked():
                name_item = self._sheet_table.item(row, 2)
                if name_item:
                    names.append(name_item.text())
        return names

    def _start_dedup(self):
        if not self._excel_path:
            return

        if not self._any_sheet_checked():
            toast.warning(self, "请先勾选至少一个 Sheet 后再去重")
            return

        selected_names = self._get_selected_sheet_names()
        if not selected_names:
            return

        # 去重设置对话框（模式 + 判重列），摘要信息兼作去重前确认
        settings = DedupSettingsDialog(self._excel_path, len(selected_names), self)
        settings_result = settings.exec()
        if settings_result != DedupSettingsDialog.DialogCode.Accepted:
            settings.deleteLater()
            return
        options = settings.options() or {}
        settings.deleteLater()

        dialog = DedupDialog(
            self._excel_path, selected_names,
            options.get("mode", "sheet"), options.get("audit_col_index", 4), self,
        )
        dialog.exec()
        dialog.deleteLater()

        # 去重成功且未取消：自动切换到去重后文件，可直接点「开始导入」
        result = dialog.dedup_result
        if (result and result.get("success") and not result.get("cancelled")
                and result.get("output_path")):
            toast.success(
                self, f"去重完成：删除 {result.get('total_deleted', 0)} 行，已切换到去重后文件"
            )
            self._load_file(result["output_path"])

    def _offer_failed_reimport(self):
        """文件加载后检测上次导入失败的 Sheet，提示一键只勾选它们补录。

        失败状态按表名持久化在本地 SQLite，跨文件有效：
        业务修正后的定稿文件（文件名每周变化）加载时同样能提示。
        """
        failed_names = set(local_db.get_failed_sheet_names())
        if not failed_names or self._sheet_table.rowCount() == 0:
            return

        # 下面会按行显式改勾选状态：先清空搜索框，否则失败 Sheet 若被筛选隐藏，
        # 用户看不见究竟被抓走了哪些行的勾选
        self._reset_filter()

        hit_rows = []
        for row in range(self._sheet_table.rowCount()):
            name_item = self._sheet_table.item(row, 2)
            if name_item and name_item.text() in failed_names:
                hit_rows.append(row)
        if not hit_rows:
            return

        preview = "、".join(
            self._sheet_table.item(r, 2).text() for r in hit_rows[:8]
        )
        if len(hit_rows) > 8:
            preview += f" 等 {len(hit_rows)} 个"

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("一键补录")
        box.setText(
            f"检测到 {len(hit_rows)} 个 Sheet 上次导入失败：\n{preview}\n\n"
            "是否只勾选这些 Sheet 进行补录？"
        )
        only_btn = box.addButton("只勾选失败 Sheet", QMessageBox.ButtonRole.YesRole)
        box.addButton("保持全选", QMessageBox.ButtonRole.NoRole)
        box.exec()
        box.deleteLater()
        if box.clickedButton() is not only_btn:
            return

        for row in range(self._sheet_table.rowCount()):
            cb = self._get_checkbox(row)
            if cb:
                cb.setChecked(row in hit_rows)
        toast.success(
            self, f"已只勾选 {len(hit_rows)} 个失败 Sheet，可直接「开始导入」补录"
        )

    def _any_sheet_checked(self) -> bool:
        """是否有任一 Sheet 被勾选。"""
        for row in range(self._sheet_table.rowCount()):
            cb = self._get_checkbox(row)
            if cb and cb.isChecked():
                return True
        return False
