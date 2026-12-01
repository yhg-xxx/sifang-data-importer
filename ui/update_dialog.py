"""自动更新 UI 层 - 检查/下载/校验/重启替换的对话框与协调入口。

线程约定与项目其他后台任务一致：
- 自定义结果信号命名为 result_ready（不遮蔽 QThread.finished）
- run() 自带兜底 try/except，任何路径都发射 result_ready（异常对象本身）
- 线程运行期间拦截对话框关闭，避免运行中的 QThread 被析构导致崩溃

对外入口：
- manual_check_update(window)：菜单「检查更新」，全程有明确反馈
- start_silent_check(window)：启动后静默检查，失败只写日志不打扰
"""

from PySide6.QtCore import QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QTextEdit,
    QMessageBox,
)

from app import logger, updater
from app.version import __version__
from ui.toast import toast


# ═══════════════════════════════════════════════════
# 后台线程
# ═══════════════════════════════════════════════════

class CheckUpdateThread(QThread):
    """后台查询最新 Release；成功发 dict，失败发异常对象。"""

    result_ready = Signal(object)

    def run(self):
        try:
            result = updater.check_latest_release()
        except Exception as e:   # 兜底：任何异常都转成结果发射，线程不裸崩
            result = e
        self.result_ready.emit(result)


class DownloadUpdateThread(QThread):
    """后台下载 + SHA256 校验；成功发新 exe 路径(str)，失败发异常对象。"""

    progress = Signal(int, int, str)
    log = Signal(str)
    result_ready = Signal(object)

    def __init__(self, release: dict, parent=None):
        super().__init__(parent)
        self._release = release

    def run(self):
        try:
            def on_progress(done: int, total: int):
                self.progress.emit(done, total, "")

            path = updater.stage_update(
                self._release,
                progress_cb=on_progress,
                log_cb=lambda msg: self.log.emit(msg),
            )
            self.result_ready.emit(path)
        except Exception as e:
            self.result_ready.emit(e)


# ═══════════════════════════════════════════════════
# 任务忙碌判定（与 main.py 托盘退出的拦截口径保持一致）
# ═══════════════════════════════════════════════════

def is_busy(window) -> tuple:
    """返回 (是否忙碌, 原因文案)。忙碌时禁止启动更新替换。"""
    app = QApplication.instance()
    modal = app.activeModalWidget()
    if modal is not None and getattr(modal, "blocks_quit", True):
        return True, "有任务正在进行中，请等待任务完成后再更新。"
    if getattr(window, "_reader_worker", None) is not None:
        return True, "正在后台读取文件，请等待读取完成后再更新。"
    return False, ""


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / 1024 / 1024:.1f} MB"


# ═══════════════════════════════════════════════════
# 检查中对话框
# ═══════════════════════════════════════════════════

class CheckingDialog(QDialog):
    """模态忙碌框：检查更新期间展示不确定进度条，结束后自动关闭。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("检查更新")
        self.setFixedSize(320, 110)
        self.setModal(True)
        self.result_data = None
        self._finished = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(QLabel("正在检查更新，请稍候…"))

        bar = QProgressBar()
        bar.setRange(0, 0)   # 不确定模式
        layout.addWidget(bar)

        self._thread = CheckUpdateThread(self)
        self._thread.result_ready.connect(self._on_result)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.start()

    def _on_result(self, data):
        if self._finished:
            return
        self._finished = True
        self.result_data = data
        self.accept()

    def reject(self):
        # 检查通常几秒内结束，运行中不允许中途关闭，避免线程析构崩溃
        if not self._finished:
            return
        super().reject()

    def closeEvent(self, event):
        if not self._finished:
            event.ignore()
            return
        super().closeEvent(event)


# ═══════════════════════════════════════════════════
# 发现新版本对话框
# ═══════════════════════════════════════════════════

class UpdateAvailableDialog(QDialog):
    """展示新版本号与发布说明，选择立即更新或稍后提醒。"""

    def __init__(self, release: dict, parent=None):
        super().__init__(parent)
        self._release = release
        self.setWindowTitle("发现新版本")
        self.setMinimumSize(520, 400)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        header = QLabel(
            f"发现新版本 v{release['version']}（当前版本 v{__version__}）"
        )
        header.setObjectName("dialogTitle")
        layout.addWidget(header)

        self._notes = QTextBrowser()
        self._notes.setReadOnly(True)
        notes_text = release.get("notes") or "（本次发布未填写更新说明）"
        self._notes.setPlainText(notes_text)
        layout.addWidget(self._notes, 1)

        link = QLabel(
            f'<a href="{release["html_url"]}" style="color:#2563EB;">查看发布页面</a>'
        )
        link.setOpenExternalLinks(True)
        layout.addWidget(link)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        later_btn = QPushButton("稍后提醒")
        later_btn.setAutoDefault(False)
        later_btn.clicked.connect(self.reject)
        btn_layout.addWidget(later_btn)

        update_btn = QPushButton("立即更新")
        update_btn.setMinimumWidth(96)
        update_btn.setProperty("class", "primary")
        update_btn.setAutoDefault(False)
        update_btn.clicked.connect(self._on_update)
        btn_layout.addWidget(update_btn)
        layout.addLayout(btn_layout)

    def _on_update(self):
        # 本对话框自身就是模态框，任务忙碌检查必须在关闭它之后再做，
        # 否则 activeModalWidget 会命中自己，导致永远无法进入下载流程。
        self.accept()


# ═══════════════════════════════════════════════════
# 下载进度对话框
# ═══════════════════════════════════════════════════

class UpdateProgressDialog(QDialog):
    """下载 + 校验进度；成功后询问是否立即退出并完成替换。"""

    def __init__(self, release: dict, parent=None):
        super().__init__(parent)
        self._release = release
        self._worker = None
        self._staged_path = None
        self.setWindowTitle("下载更新")
        self.setMinimumSize(480, 300)
        self.setModal(True)
        self._setup_ui()
        self._start()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        self._status = QLabel(f"正在下载新版本 v{self._release['version']} …")
        layout.addWidget(self._status)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        layout.addWidget(self._bar)

        self._size_label = QLabel("")
        self._size_label.setProperty("secondary", True)
        layout.addWidget(self._size_label)

        self._log = QTextEdit()
        self._log.setObjectName("logArea")
        self._log.setReadOnly(True)
        layout.addWidget(self._log, 1)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self._close_btn = QPushButton("关闭")
        self._close_btn.setEnabled(False)
        self._close_btn.clicked.connect(self.close)
        btn_layout.addWidget(self._close_btn)
        layout.addLayout(btn_layout)

    def _start(self):
        self._worker = DownloadUpdateThread(self._release, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.log.connect(self._on_log)
        self._worker.result_ready.connect(self._on_finished)
        self._worker.finished.connect(self._on_thread_finished)
        self._worker.start()

    def _on_progress(self, done: int, total: int, _msg: str):
        if total > 0:
            self._bar.setValue(int(done / total * 100))
            self._size_label.setText(f"{_format_mb(done)} / {_format_mb(total)}")
        else:
            self._size_label.setText(_format_mb(done))

    def _on_log(self, line: str):
        self._log.append(line)
        self._status.setText(line)

    def _on_thread_finished(self):
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        self._close_btn.setEnabled(True)

    def _on_finished(self, result):
        if isinstance(result, Exception):
            self._bar.setValue(0)
            self._status.setText("更新失败")
            self._on_log(f"失败原因：{result}")
            logger.log_app_event(f"自动更新下载失败：{result}")
            _show_failure_with_escape(self, str(result))
            return

        self._staged_path = result
        self._bar.setValue(100)
        self._status.setText("下载与校验完成")
        self._on_log("安装包已通过 SHA256 完整性校验。")
        logger.log_app_event(
            f"新版本 v{self._release['version']} 下载校验完成，等待用户确认重启"
        )

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("完成更新")
        box.setText("下载完成，需要退出程序并自动替换为新版本。")
        box.setInformativeText("点击「立即重启」后程序将关闭并自动打开新版本。")
        restart_btn = box.addButton("立即重启", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后手动处理", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        if box.clickedButton() is not restart_btn:
            self._on_log("已取消重启，可稍后重新检查更新。")
            return

        try:
            updater.launch_relay(self._staged_path)
        except Exception as e:
            logger.log_app_event(f"启动更新接力脚本失败：{e}")
            _show_failure_with_escape(self, f"无法启动更新程序：{e}")
            return

        logger.log_app_event("更新接力脚本已启动，程序退出等待替换")
        QApplication.instance().quit()

    def reject(self):
        if self._worker is not None:
            toast.warning(self, "正在下载更新，请等待完成")
            return
        super().reject()

    def closeEvent(self, event):
        if self._worker is not None:
            event.ignore()
            return
        super().closeEvent(event)


def _show_failure_with_escape(parent, message: str):
    """更新失败弹窗：附「打开下载页面」手动逃生通道。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("更新失败")
    box.setText(message)
    box.setInformativeText(
        "可以打开下载页面，用浏览器手动下载后替换 exe（本地数据不受影响）。"
    )
    open_btn = box.addButton("打开下载页面", QMessageBox.ButtonRole.AcceptRole)
    box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is open_btn:
        QDesktopServices.openUrl(QUrl(updater.RELEASES_PAGE))


# ═══════════════════════════════════════════════════
# 对外协调入口
# ═══════════════════════════════════════════════════

def manual_check_update(window) -> None:
    """菜单入口：检查 → 按结果分别弹「最新/失败/发现新版」。"""
    dlg = CheckingDialog(window)
    dlg.exec()
    data = dlg.result_data
    dlg.deleteLater()

    if data is None:
        return

    if isinstance(data, Exception):
        logger.log_app_event(f"手动检查更新失败：{data}")
        _show_failure_with_escape(window, str(data))
        return

    if not updater.is_newer(data["version"]):
        QMessageBox.information(
            window, "检查更新", f"当前已是最新版本 v{__version__}。"
        )
        return

    logger.log_app_event(f"检查到新版本 v{data['version']}")
    avail = UpdateAvailableDialog(data, window)
    if avail.exec() != QDialog.DialogCode.Accepted:
        avail.deleteLater()
        return
    avail.deleteLater()

    busy, reason = is_busy(window)
    if busy:
        toast.info(window, reason)
        return

    progress = UpdateProgressDialog(data, window)
    progress.exec()
    progress.deleteLater()


_silent_running = False


def start_silent_check(window) -> None:
    """启动后静默检查：无新版/失败均不打扰，仅发现新版时弹窗。"""
    global _silent_running
    if _silent_running:
        return
    _silent_running = True

    thread = CheckUpdateThread()   # 无 parent：避免随对话框生命周期被析构
    window._silent_update_thread = thread

    def _on_result(data):
        global _silent_running
        _silent_running = False
        try:
            # 主窗口可能已在等待期间关闭
            window.isVisible()
        except RuntimeError:
            return

        if isinstance(data, Exception):
            logger.log_app_event(f"启动静默检查更新失败（不影响使用）：{data}")
            return
        if not updater.is_newer(data["version"]):
            return

        logger.log_app_event(f"静默检查发现新版本 v{data['version']}，提示用户")
        avail = UpdateAvailableDialog(data, window)
        if avail.exec() != QDialog.DialogCode.Accepted:
            avail.deleteLater()
            return
        avail.deleteLater()

        busy, reason = is_busy(window)
        if busy:
            toast.info(window, reason)
            return

        progress = UpdateProgressDialog(data, window)
        progress.exec()
        progress.deleteLater()

    thread.result_ready.connect(_on_result)
    thread.finished.connect(thread.deleteLater)
    thread.start()
