"""兼容转发：resume_parse 的实现已移至 core.resume.resume_parse。"""
import sys as _sys
from core.resume import resume_parse as _impl
_sys.modules[__name__] = _impl
