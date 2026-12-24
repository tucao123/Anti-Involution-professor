"""兼容转发：github_meta 的实现已移至 core.insight.github_meta。"""
import sys as _sys
from core.insight import github_meta as _impl
_sys.modules[__name__] = _impl
