"""兼容转发：user_jd 的实现已移至 core.resume.user_jd。"""
import sys as _sys
from core.resume import user_jd as _impl
_sys.modules[__name__] = _impl
