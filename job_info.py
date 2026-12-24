"""兼容转发：job_info 的实现已移至 core.resume.job_info。"""
import sys as _sys
from core.resume import job_info as _impl
_sys.modules[__name__] = _impl
