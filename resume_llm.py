"""兼容转发：resume_llm 的实现已移至 core.models.resume_llm。"""
import sys as _sys
from core.models import resume_llm as _impl
_sys.modules[__name__] = _impl
