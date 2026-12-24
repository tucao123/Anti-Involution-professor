"""兼容转发：learning_links 的实现已移至 core.insight.learning_links。"""
import sys as _sys
from core.insight import learning_links as _impl
_sys.modules[__name__] = _impl
