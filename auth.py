"""兼容转发：auth 的实现已移至 core.security.auth。"""
import sys as _sys
from core.security import auth as _impl
_sys.modules[__name__] = _impl
