"""兼容转发：skill_text 的实现已移至 core.resume.skill_text。"""
import sys as _sys
from core.resume import skill_text as _impl
_sys.modules[__name__] = _impl
