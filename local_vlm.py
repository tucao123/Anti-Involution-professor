"""兼容转发：local_vlm 的实现已移至 core.models.local_vlm。"""
import sys as _sys
from core.models import local_vlm as _impl
_sys.modules[__name__] = _impl
