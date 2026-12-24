"""兼容转发：jtbd 的实现已移至 core.insight.jtbd。"""
import sys as _sys
from core.insight import jtbd as _impl
_sys.modules[__name__] = _impl
