# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 - 四方信息源入库"""

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('sheet_names.txt', '.'),
        ('assets/icon.png', 'assets'),   # 托盘/窗口图标（运行时加载，缺失则兜底画「四」字）
    ],
    hiddenimports=[
        'PySide6',
        'python_calamine',
        'pyodbc',
        'xlsxwriter',
        'PIL',
        'PIL.Image',
        'app',
        'app.config',
        'app.constants',
        'app.database',
        'app.date_utils',
        'app.dedup',
        'app.error_list',
        'app.error_msgs',
        'app.excel_reader',
        'app.importer',
        'app.local_db',
        'app.logger',
        'app.updater',
        'app.utils',
        'app.validator',
        'app.version',
        'app.xlsx_surgery',
        'ui',
        'ui.background',
        'ui.base_task_dialog',
        'ui.column_mapping_dialog',
        'ui.confirm_dialog',
        'ui.connection_dialog',
        'ui.dedup_dialog',
        'ui.dedup_settings_dialog',
        'ui.help_content',
        'ui.help_dialog',
        'ui.import_dialog',
        'ui.main_window',
        'ui.settings_dialog',
        'ui.sheet_directory_dialog',
        'ui.theme',
        'ui.toast',
        'ui.tray',
        'ui.update_dialog',
        'ui.validate_dialog',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='四方信息源入库',
    icon='assets/icon.ico',   # exe 文件图标（圆角处理后的多尺寸 ico）
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # 关闭 UPX 压缩：PyInstaller onefile 把 python313.dll 等用 UPX 加壳后，
    # Windows Defender 会把解压出的 dll 误报为 Trojan:Win32/Zpevdo.B 并删除，
    # 导致启动时报 "Failed to load Python DLL / 找不到指定的模块"。关掉 UPX
    # 可显著降低该误报（exe 体积略增，但消除了更新时的启动失败）。
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
