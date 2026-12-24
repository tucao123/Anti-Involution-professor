"""兼容转发：approval_gate 的实现已移至 core.security.approval_gate。"""
import sys as _sys
from core.security import approval_gate as _impl
_sys.modules[__name__] = _impl
