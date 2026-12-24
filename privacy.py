"""兼容转发：privacy 的实现已移至 core.security.privacy。"""
import sys as _sys
from core.security import privacy as _impl
_sys.modules[__name__] = _impl
