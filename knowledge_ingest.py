"""兼容转发：knowledge_ingest 的实现已移至 core.retrieval.knowledge_ingest。"""
import sys as _sys
from core.retrieval import knowledge_ingest as _impl
_sys.modules[__name__] = _impl
