"""兼容转发：ingest_seed_data 的实现已移至 core.retrieval.ingest_seed_data。"""
import sys as _sys
from core.retrieval import ingest_seed_data as _impl
_sys.modules[__name__] = _impl

if __name__ == "__main__":
    _impl.main()
