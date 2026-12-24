"""兼容转发：hybrid 的实现已移至 core.retrieval.hybrid。"""
import sys as _sys
from core.retrieval import hybrid as _impl
_sys.modules[__name__] = _impl
