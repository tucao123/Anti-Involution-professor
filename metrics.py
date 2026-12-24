"""兼容转发：metrics 的实现已移至 core.runtime.metrics。"""
import sys as _sys
from core.runtime import metrics as _impl
_sys.modules[__name__] = _impl
