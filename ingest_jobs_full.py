"""兼容转发：ingest_jobs_full 的实现已移至 core.retrieval.ingest_jobs_full。"""
import sys as _sys
from core.retrieval import ingest_jobs_full as _impl
_sys.modules[__name__] = _impl

if __name__ == "__main__":
    _impl.main()
