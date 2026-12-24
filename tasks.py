"""兼容转发：tasks 的实现已移至 core.runtime.tasks。"""
import sys as _sys
from core.runtime import tasks as _impl
_sys.modules[__name__] = _impl
