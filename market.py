"""兼容转发：market 的实现已移至 core.resume.market。"""
import sys as _sys
from core.resume import market as _impl
_sys.modules[__name__] = _impl
