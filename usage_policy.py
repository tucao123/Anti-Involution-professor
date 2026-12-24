"""兼容转发：usage_policy 的实现已移至 core.security.usage_policy。"""
import sys as _sys
from core.security import usage_policy as _impl
_sys.modules[__name__] = _impl
