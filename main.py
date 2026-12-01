"""四方信息源入库 - 应用入口"""

import sys
import threading
import traceback

from PySide6.QtWidgets import QApplication, QMessageBox, QWidget, QVBoxLayout, QLabel
from PySide6.QtCore import QThread, Signal, QEventLoop, QTimer

from ui.connection_dialog import ConnectionDialog
from ui.main_window import MainWindow
from ui.background import BackgroundManager
from ui.theme import apply_theme, ThemeWatcher
from ui.tray import TrayController

from app import database as db_module
from app import local_db, logger
from app.constants import ERROR_CONTACT


def _global_excepthook(exc_type, exc_value, exc_tb):
    """全局未捕获异常处理：主线程弹统一错误提示，工作线程只落日志。

    QMessageBox 只能在 GUI 线程创建；工作线程的异常若经此处弹窗，
    属跨线程操作控件（未定义行为，可能崩溃）。
    """
    detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    if threading.current_thread() is threading.main_thread():
        QMessageBox.critical(
            None,
            "程序错误",
            f"{exc_value}\n\n{ERROR_CONTACT}",
        )
    # PyInstaller windowed 模式下 sys.stderr 可能为 None
    if sys.stderr is not None:
        print(detail, file=sys.stderr)
    try:
        logger.log_uncaught(detail)
    except Exception:
        pass


def _try_auto_connect_sync(last_cfg: dict | None) -> tuple | None:
    """用给定配置尝试自动连接上次使用的数据库（在后台线程中调用）。

    返回 (conn, schema, connection_name, db_info) 元组，失败返回 None。
    """
    if not last_cfg:
        return None
    try:
        conn = db_module.connect(
            last_cfg["server"],
            last_cfg["database"],
            last_cfg["username"],
            last_cfg["password"],
        )
        db_info = f"{last_cfg['server']}/{last_cfg['database']} (schema: {last_cfg['schema']})"
        return (conn, last_cfg["schema"], last_cfg["name"], db_info)
    except Exception:
        return None


class AutoConnectThread(QThread):
    """后台线程：尝试自动连接，避免启动阶段阻塞 GUI 线程。"""
    result_ready = Signal(object)

    def __init__(self, last_cfg, parent=None):
        super().__init__(parent)
        self._last_cfg = last_cfg

    def run(self):
        self.result_ready.emit(_try_auto_connect_sync(self._last_cfg))


def _try_auto_connect_async(app: QApplication) -> tuple | None:
    """在独立线程中尝试自动连接，期间显示「正在连接…」遮罩，避免无窗口冻结。"""
    last_cfg = local_db.get_last_connection()
    if not last_cfg:
        return None

    overlay = QWidget()
    overlay.setWindowTitle("四方信息源入库")
    overlay_layout = QVBoxLayout(overlay)
    overlay_layout.addWidget(QLabel("正在自动连接上次使用的数据库…"))
    overlay.setFixedSize(340, 90)
    overlay.show()
    app.processEvents()

    worker = AutoConnectThread(last_cfg)
    loop = QEventLoop()
    result_box = {}

    def _on_result(r):
        result_box["result"] = r
        loop.quit()

    worker.result_ready.connect(_on_result)
    worker.start()
    loop.exec()        # 运行真实事件循环，遮罩可正常重绘
    worker.wait()

    overlay.close()
    return result_box.get("result")


def _schedule_silent_check(window):
    """主窗口显示后延迟触发静默更新检查；任何异常都不能影响主流程。"""
    try:
        from ui.update_dialog import start_silent_check
        start_silent_check(window)
    except Exception:
        pass


def _set_app_user_model_id():
    """给进程设置显式 AppUserModelID。

    不设置时 Windows 按 python.exe / PyInstaller 引导器的归属分组任务栏按钮，
    图标和名称都落在解释器默认值上；设置后任务栏按本程序自己的图标显示。
    """
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "sifang.info-import"
            )
        except Exception:
            pass


def main():
    sys.excepthook = _global_excepthook
    _set_app_user_model_id()

    app = QApplication(sys.argv)
    app.setApplicationName("四方信息源入库")

    # ── 初始化本地 SQLite ──
    try:
        local_db.init_db()
    except Exception as e:
        QMessageBox.critical(
            None, "初始化失败",
            f"本地数据库初始化失败：{e}\n\n{ERROR_CONTACT}",
        )
        return

    # 清理废弃 key（历史遗留的 parallel_enabled 等）
    try:
        local_db.clean_deprecated_keys()
    except Exception:
        pass

    # 自动更新收尾：先写启动成功标记（接力脚本据此确认新版本真的起来了），
    # 再清理上一次更新残留的 .bak 与暂存文件
    try:
        from app import updater
        updater.mark_launch_success()
        updater.cleanup_stale_backup()
        updater.cleanup_staging()
    except Exception:
        pass

    # ── 应用主题（读设置 + 启动系统主题 watcher） ──
    app_settings = local_db.get_app_settings()

    # theme.py 内部 apply_theme 已经解耦：只管全局纯净 QSS；
    # 背景图由 BackgroundManager 单独给 MainWindow 追加局部 stylesheet
    apply_theme(app, app_settings["theme_mode"])

    # 背景图管理器：attach 到 app（接管事件过滤），加载存储的背景
    bg_mgr = BackgroundManager.instance()
    bg_mgr.attach(app)
    bg_mgr.load_from_settings(app_settings)

    theme_watcher = None
    if app_settings["theme_mode"] == "system":
        theme_watcher = ThemeWatcher()
        # apply_theme 解耦了 background_enabled：theme.py 内部会自动通知
        # BackgroundManager.on_theme_changed() 更新 MainWindow 局部 stylesheet
        theme_watcher.theme_changed.connect(
            lambda _: apply_theme(app, "system")
        )
        theme_watcher.start()

    # ── 系统托盘：不可用时退化为原有行为——关窗即退出 ──
    tray = TrayController()
    tray_available = TrayController.is_available()
    if tray_available:
        app.setWindowIcon(tray.icon)   # 顺带给窗口/任务栏同一图标

    switch_result = {"payload": None}   # 主窗口切换连接成功时递来的新连接参数

    def run_main_window(conn, db_info, schema, conn_name):
        window = MainWindow(conn, db_info, schema, connection_name=conn_name)
        window._minimize_to_tray = tray_available
        window.setWindowIcon(tray.icon)   # 显式设到窗口，确保任务栏/标题栏生效

        def _on_switch(payload):
            """主窗口切换连接成功：新连接已由窗口建立并递来，下一轮直接复用。"""
            switch_result["payload"] = payload

        window.connection_switch_requested.connect(_on_switch)

        def _restore_window():
            window.showNormal()
            window.raise_()
            window.activateWindow()

        def _quit_from_tray():
            modal = app.activeModalWidget()
            # 只拦真正的任务对话框（导入/去重/验证，以及正在测试连接的连接对话框）。
            # 连接对话框空闲时不是任务，放行退出——拦下它再谎报「有任务正在进行」
            # 属误导；blocks_quit 由对话框自己声明，未知模态窗口按 True 保守处理。
            if modal is not None and getattr(modal, "blocks_quit", True):
                modal.raise_()
                modal.activateWindow()
                tray.notify_busy()
                return
            if window._reader_worker is not None:
                # 正在后台读文件：恢复窗口后走 closeEvent 的既有拦截提示
                _restore_window()
                window.close()
                return
            tray.hide()   # 先撤图标再退出，避免退出后托盘残留
            window._force_close = True
            window.close()
            app.quit()

        window.hidden_to_tray.connect(tray.notify_hidden_to_tray)
        tray.show_requested.connect(_restore_window)
        tray.quit_requested.connect(_quit_from_tray)

        if tray_available:
            tray.show()
        window.show()

        # 主窗口显示 2 秒后静默检查更新，避开启动阶段的连接/渲染高峰
        if not silent_check_done["value"]:
            silent_check_done["value"] = True
            QTimer.singleShot(2000, lambda: _schedule_silent_check(window))

        app.exec()

        # 解除托盘与旧窗口的绑定：处理闭包引用着旧 window，
        # 不解开会拖住已关闭的窗口（下次 show_requested 会唤出僵尸窗口）
        tray.show_requested.disconnect(_restore_window)
        tray.quit_requested.disconnect(_quit_from_tray)
        window.hidden_to_tray.disconnect(tray.notify_hidden_to_tray)
        # 此处不 tray.hide()：切换连接时下一轮还要 show，一隐一显会让托盘图标闪一下。
        # 真正的撤图标放在循环退出处（唯一真的不再需要托盘的时刻）。
        window.close()

    # 静默更新检查每进程只跑一次（切换连接会重入 run_main_window）
    silent_check_done = {"value": False}

    while True:
        payload = switch_result["payload"]
        if payload is not None:
            # 切换连接成功：新连接已由主窗口建立（旧连接也已由它关闭），
            # 直接复用，不再自动连接、也不再弹连接对话框
            switch_result["payload"] = None
            conn, db_info, schema, conn_name = payload
        else:
            conn = None
            schema = "dbo"
            conn_name = ""
            db_info = ""

            auto_result = _try_auto_connect_async(app)
            if auto_result:
                conn, schema, conn_name, db_info = auto_result

            if conn is None:
                dialog = ConnectionDialog(mode="startup")
                if dialog.exec() != ConnectionDialog.DialogCode.Accepted:
                    # 启动路径无处可退，取消即退出（按钮文案为「退出」）
                    return

                conn = dialog.connection
                schema = dialog.schema
                conn_name = dialog.connection_name
                if conn is None:
                    return
                db_info = ""
                cfg = local_db.get_last_connection()
                if cfg:
                    db_info = f"{cfg['server']}/{cfg['database']} (schema: {schema})"

        run_main_window(conn, db_info, schema, conn_name)

        if switch_result["payload"] is None:
            break   # 正常关窗（含点 ✕ / 托盘退出）：结束程序

    # 停掉系统主题 watcher（如果启动了）
    if theme_watcher is not None:
        theme_watcher.stop()
        theme_watcher.wait(2000)

    tray.hide()   # 先撤图标再退出，避免退出后托盘残留


if __name__ == "__main__":
    main()
