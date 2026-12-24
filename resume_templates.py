"""兼容转发：resume_templates 的实现已移至 core.resume.resume_templates。"""
import sys as _sys
from core.resume import resume_templates as _impl
_sys.modules[__name__] = _impl
