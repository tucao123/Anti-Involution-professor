"""兼容转发：user_llm 的实现已移至 core.models.user_llm。"""
import sys as _sys
from core.models import user_llm as _impl
_sys.modules[__name__] = _impl
