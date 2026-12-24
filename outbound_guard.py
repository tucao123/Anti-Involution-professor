"""兼容转发：outbound_guard 的实现已移至 core.security.outbound_guard。"""
import sys as _sys
from core.security import outbound_guard as _impl
_sys.modules[__name__] = _impl
