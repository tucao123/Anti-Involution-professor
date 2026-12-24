"""兼容转发：vector_store 的实现已移至 core.retrieval.vector_store。"""
import sys as _sys
from core.retrieval import vector_store as _impl
_sys.modules[__name__] = _impl
