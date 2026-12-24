"""兼容转发：celery_app 的实现已移至 core.runtime.celery_app。"""
import sys as _sys
from core.runtime import celery_app as _impl
_sys.modules[__name__] = _impl
