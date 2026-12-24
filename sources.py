"""兼容转发：sources 的实现已移至 core.retrieval.sources。"""
import sys as _sys
from core.retrieval import sources as _impl
_sys.modules[__name__] = _impl
