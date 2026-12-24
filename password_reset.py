"""兼容转发：password_reset 的实现已移至 core.security.password_reset。"""
import sys as _sys
from core.security import password_reset as _impl
_sys.modules[__name__] = _impl
