"""兼容转发：llm 的实现已移至 core.models.llm。"""
import sys as _sys
from core.models import llm as _impl
_sys.modules[__name__] = _impl
