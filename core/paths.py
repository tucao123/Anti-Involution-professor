"""项目根目录解析：各层模块统一从这里取路径。

模块实现已按职责分到 core/ 子包，若继续用 Path(__file__).parent
会把 .privacy/ .templates/ 等数据目录指到子包内部，因此统一由本模块
返回仓库根目录（本文件位于 core/ 下，故取 parent）。
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
