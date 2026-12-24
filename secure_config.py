"""兼容转发：secure_config 的实现已移至 core.security.secure_config。"""
import sys as _sys
from core.security import secure_config as _impl
_sys.modules[__name__] = _impl
