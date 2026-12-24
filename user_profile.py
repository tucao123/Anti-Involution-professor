"""兼容转发：user_profile 的实现已移至 core.insight.user_profile。"""
import sys as _sys
from core.insight import user_profile as _impl
_sys.modules[__name__] = _impl
