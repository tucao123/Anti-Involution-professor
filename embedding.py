"""兼容转发：embedding 的实现已移至 core.retrieval.embedding。"""
import sys as _sys
from core.retrieval import embedding as _impl
_sys.modules[__name__] = _impl
