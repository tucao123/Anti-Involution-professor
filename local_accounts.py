"""兼容转发：local_accounts 的实现已移至 core.security.local_accounts。"""
import sys as _sys
from core.security import local_accounts as _impl
_sys.modules[__name__] = _impl
