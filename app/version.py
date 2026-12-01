"""应用版本号 —— 全程序唯一权威来源。

发版流程：
1. 修改此处 __version__（语义化版本：主.次.补丁）
2. 提交后打 annotated tag：git tag -a vX.Y.Z -m "release vX.Y.Z"
3. git push --tags，GitHub Actions 自动打包并发布 Release
更新器通过 GitHub Release 的 tag_name 与此处版本比较决定是否提示升级。
"""

__version__ = "1.0.10"
