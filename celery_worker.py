"""兼容转发：celery_worker 的实现已移至 core.runtime.celery_worker。"""
import sys as _sys
from core.runtime import celery_worker as _impl
_sys.modules[__name__] = _impl
