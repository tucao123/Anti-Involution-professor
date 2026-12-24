"""兼容转发：orchestration 的实现已移至 core.models.orchestration。"""
import sys as _sys
from core.models import orchestration as _impl
_sys.modules[__name__] = _impl
