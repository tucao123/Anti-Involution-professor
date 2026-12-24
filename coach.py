"""兼容转发：coach 的实现已移至 core.insight.coach。"""
import sys as _sys
from core.insight import coach as _impl
_sys.modules[__name__] = _impl
