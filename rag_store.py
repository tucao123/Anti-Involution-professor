"""兼容转发：rag_store 的实现已移至 core.retrieval.rag_store。"""
import sys as _sys
from core.retrieval import rag_store as _impl
_sys.modules[__name__] = _impl
