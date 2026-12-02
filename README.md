# 四方信息源入库 · sifang-data-importer

> 把 Excel 中 46 个 Sheet、340 万+ 行数据，可靠地全量导入 SQL Server 的 Windows 桌面工具。

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.11-41CD52?style=flat-square&logo=qt&logoColor=white)](https://doc.qt.io/qtforpython/)
[![python-calamine](https://img.shields.io/badge/python--calamine-0.8.2-0F766E?style=flat-square)](https://pypi.org/project/python-calamine/)
[![pyodbc](https://img.shields.io/badge/pyodbc-5.3-4479A1?style=flat-square)](https://pypi.org/project/pyodbc/)
[![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?style=flat-square&logo=microsoftsqlserver&logoColor=white)](https://www.microsoft.com/sql-server)
[![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D4?style=flat-square&logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Release](https://img.shields.io/github/v/release/yhg-xxx/sifang-data-importer?style=flat-square&label=release&color=2F81F7)](https://github.com/yhg-xxx/sifang-data-importer/releases)

## 为什么做它

每周，业务组会产出一份包含 46 个 Sheet 的 Excel，合计 340 万行以上。每个 Sheet 结构相同、对应 SQL Server 中的一张表，需要全量覆盖入库。

这条流程原先靠人工和一次性脚本完成，问题集中在三处：

- **格式容易丢**：去重时另存为，样式、条件格式、超链接、合并单元格经常被破坏；
- **失败代价高**：某一张表导入失败，整批数据都要重来；
- **错误难定位**：几百万行里找一条脏数据，只能靠肉眼和 Excel 筛选。

这个工具把整条链路收敛成一个桌面应用：**选择文件 → 可选去重 → 校验 → 逐表导入 → 自动生成错误名单 → 修正后只补录失败表**。业务同事不需要懂 SQL，也不需要安装 Python。

## 界面预览

| 主窗口 | 导入结果 |
|---|---|
| ![主窗口](docs/screenshots/main-window.png) | ![导入结果](docs/screenshots/import-result.png) |

| 错误名单 | 去重结果 |
|---|---|
| ![错误名单](docs/screenshots/error-list.png) | ![去重结果](docs/screenshots/dedup-result.png) |

> 截图中的企业名称、负责人姓名与服务器信息均已打码。

## 核心亮点

### 340 万行，全量导入 110–210 秒

- 读取用 `python-calamine`（Rust 解析器）流式分批，不把整张表读进内存；
- 写入用 `pyodbc` 的 `fast_executemany`，默认每批 5000 行、4 个并行 worker；
- 表存在性检查、导入后的实际行数统计都合并成单条批量 SQL，减少网络往返；
- 真实业务日志中，42 张表全量导入耗时 **110–210 秒**。

### 去重不破坏 Excel 的任何格式

去重没有用「读出来再另存为新工作簿」的做法，而是直接对 xlsx 包做 **XML 手术**：

- 输出文件 = 源 zip 逐条目复制，只重写勾选 Sheet 的 worksheet XML；
- 删掉重复行后紧凑重排行号，同时修正 `dimension`、自动筛选、合并单元格、数据验证区域、超链接引用；
- 单元格样式、条件格式、列宽、保护状态原样保留，未勾选的 Sheet 按字节搬运；
- 378 万行全局去重、删除 8.4 万条重复，耗时约 **8 分半**，并输出可对照的重复清单 CSV。

### 失败只影响那一张表

- 每张表独立事务：`BEGIN → DELETE → 批量预检 + INSERT → COMMIT`；
- 某张表失败只回滚该表并继续导入后续表，只有连接级错误才中止整个流程；
- 有失败表时自动生成「汇总 + 明细」双 Sheet 的错误名单，定位到 Sheet、Excel 行号、列名、当前值和问题描述；
- 失败状态按表名持久化，主窗口标红；业务修正后重新选文件，可一键「只勾选上次失败的 Sheet」补录。

## 功能特性

**读取与勾选**

- 用 `zipfile` 直接解析 `xl/workbook.xml` 读取 Sheet 名，不加载任何单元格，选完文件秒级出列表；
- Sheet 概览默认全选，支持 Shift 区间勾选，显示最后导入时间与失败红标；
- 导入前拦截「Sheet 无映射」和「多个 Sheet 映射到同一张表」两类冲突。

**数据去重**

- 支持「按 Sheet 内去重 / 全局去重」两种模式，判重列自选，默认 D 列企业名称；
- 判重键统一去首尾空白并全角转半角；空键、录入时间无法解析的行不参与判重、原样保留；
- 同一企业保留录入时间最早的一行；输出永不覆盖已有文件，中途取消作废整个输出。

**批量导入**

- 支持多套数据库连接，启动时自动尝试上次使用的连接；连接失败才进入管理界面；
- 可指定 Schema，所有 SQL 带 schema 前缀并转义标识符；
- 导入时内建 NOT NULL、日期格式、字段长度预检，批量插入失败自动降级逐行诊断；
- 登录超时 10 秒、查询超时 300 秒，避免目标表被锁时永久阻塞；
- ODBC / SQL Server 原始报错翻译为可读中文。

**错误处理与补录**

- 「汇总」页按负责人统计错误行数与连续行区间，可直接复制进群催办；
- 「明细」页逐行列出错误，支持筛选；
- 另提供可选的离线「验证数据」功能，不写库，用于导入前抽查。

**桌面体验**

- 亮色 / 暗色 / 跟随系统三主题，运行时实时切换；主窗口支持自定义背景图与蒙层强度；
- 系统托盘驻留，任务运行中拒绝退出；顶部非阻塞 Toast 轻提示；
- 导入 / 去重日志超过 1 MB 自动轮转，多实例写入加文件锁；
- PyInstaller 打包为单文件 exe，最终用户无需安装 Python；
- 内置 GitHub Releases 自动更新：SHA256 校验、PowerShell 接力替换、失败自动回滚；推送 tag 后由 GitHub Actions 完成打包发版。

## 技术栈

| 层 | 技术 | 说明 |
|---|---|---|
| 语言 | Python 3.13 | 开发与打包统一版本 |
| 桌面 GUI | PySide6 6.11 | Qt for Python |
| Excel 读取 | python-calamine 0.8.2 | Rust 解析器，流式分批读取 |
| Excel 包解析 | zipfile + ElementTree | 读取 Sheet 名、定位 XML 条目 |
| Excel 写出 | XML 手术 + xlsxwriter 3.2.9 | 去重输出全格式保真；错误名单生成 |
| 远程数据库 | pyodbc 5.3 | SQL Server，自动探测 ODBC Driver 11/13/17/18 |
| 本地存储 | SQLite（标准库） | 连接配置、Sheet 映射、列映射、应用设置 |
| 打包分发 | PyInstaller 6.21 | 单文件 exe |
| 发版 | GitHub Actions | tag 触发 Windows 打包与 Release 发布 |

> Excel 读取链路不使用 openpyxl；数据读取交给 `python-calamine`，Sheet 名与 XML 操作直接走 `zipfile`。

## 性能实测

数据来自真实业务日志，默认 4 个并行 worker、每批 5000 行：

| 场景 | 数据量 | 耗时 |
|---|---|---|
| 读取 Sheet 名 | 46 个 Sheet | 秒级（不加载单元格） |
| 42 张表全量导入 | 340 万+ 行 | 110–210 秒 |
| 全局去重 | 378 万行，删除 8.4 万条 | 约 8 分半 |

## 关键设计取舍

1. **全量覆盖，而不是增量导入**：源数据没有「新增 / 修改」标记字段，全量覆盖是唯一可靠语义；清空统一用 `DELETE` 而非 `TRUNCATE`，兼容没有 TRUNCATE 权限的账号。
2. **逐表独立事务 + 连接探活**：每张表单独提交，表级或数据错误只回滚该表；用 `SELECT 1` 探活判断是否属于连接级故障，避免一张表的问题拖垮整批任务。
3. **去重用 XML 手术，而不是重写工作簿**：另存为必然会丢格式；直接操作 worksheet XML 才能同时做到删行、重排行号与全格式保真。预扫描会校验行号对齐并拒止共享公式，取消时作废整个输出文件。
4. **失败状态按表名持久化，而不是按文件**：业务修正后往往是一个新文件名；状态与文件名解耦，才能跨文件一键补录。
5. **Sheet 名与数据读取分离**：读 Sheet 名只解包 `workbook.xml`，读数据才交给 calamine 流式处理，保证大文件下界面依然秒开。
6. **单文件 exe 自动更新的坑**：运行中的 exe 不能自覆盖，因此由 PowerShell 接力脚本在主进程退出后完成「旧 exe 改名 → 新 exe 归位 → 拉起新版 → 失败回滚」；同时剥离 PyInstaller 的 `_PYI_*` 私有环境变量，避免新进程误判为旧程序的 worker 而加载已删除的 `_MEI` 目录。

## 快速开始

**环境要求**

- Windows 10 / 11
- Python 3.13+
- SQL Server ODBC Driver 17 或 18（自动探测 11 / 13 / 17 / 18）
- 目标表已提前建好：参考 `create_all_tables.sql`，表名 `enterprise_info_001~046`

```bash
pip install -r requirements.txt
python main.py
```

**打包为单文件 exe**

```bash
pyinstaller build.spec --noconfirm
```

`build.spec` 会把 `sheet_names.txt`、`assets/icon.png` 打进包内；`local.db` 与 `import_log.txt` 在首次运行时生成于 exe 同目录。

**发版与自动更新**

1. 修改 `app/version.py` 中的 `__version__`
2. `git tag -a vX.Y.Z -m "release vX.Y.Z"`
3. `git push origin vX.Y.Z`

GitHub Actions 会自动完成 Windows 打包、SHA256 旁车文件生成与 Release 发布；客户端通过 GitHub Releases 检查更新并在退出后整包替换。

**项目边界**

- 每次导入为全量覆盖，不做增量导入、数据对比或清洗；
- 工具不建表、不做用户权限与 Web / API，也不生成报表；
- 源数据文件不随仓库分发，运行时由用户选择。

## 反馈

使用问题或建议请提 [Issue](https://github.com/yhg-xxx/sifang-data-importer/issues)。

本仓库未附带开源许可证；如需复用代码，请先联系作者。
