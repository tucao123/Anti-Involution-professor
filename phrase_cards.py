"""兼容转发：phrase_cards 的实现已移至 core.resume.phrase_cards。"""
import sys as _sys
from core.resume import phrase_cards as _impl
_sys.modules[__name__] = _impl
