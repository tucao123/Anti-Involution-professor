"""兼容转发：layout_plan 的实现已移至 core.resume.layout_plan。"""
import sys as _sys
from core.resume import layout_plan as _impl
_sys.modules[__name__] = _impl
