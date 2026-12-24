"""兼容转发：docx_template 的实现已移至 core.resume.docx_template。"""
import sys as _sys
from core.resume import docx_template as _impl
_sys.modules[__name__] = _impl
