#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小人工标注检索评测（离线、确定性、无 LLM 裁判、无云端出站）。

用法：
  py -3.12 tests/eval_minimal.py              # 打印三路对比与汇总
  py -3.12 tests/eval_minimal.py --json out.json   # 同时导出可核查结果

口径说明：
- 样本与查询均来自 data/eval_minimal.json（20 条 D 级脱敏样本 + 20 条人工标注查询）。
- 指标只描述召回与排序（hit@5 / precision@5 / 双通道一致），不评价生成答案质量，
  也不代表中国境内招聘市场，禁止据此输出薪资、同比、蓝海岗位等结论。
- 评测在临时稀疏索引与本地内存向量索引中进行，禁用云端写入与探测，不污染真实索引。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "data" / "eval_minimal.json"
TOP_K = 5
_ID_RE = re.compile(r"EVAL-(JOB|TALK)-\d{2}")


def _sample_id(title: str) -> str:
    m = _ID_RE.search(str(title or ""))
    return ("job-" if m.group(1) == "JOB" else "talk-") + str(title).split("-")[-1].split()[0] if m else ""


def _load_isolated():
    """把检索链路切到离线隔离环境，返回 (rag_store, vector_store, hybrid, cleanup)。"""
    import core.retrieval.rag_store as rag_store
    import core.retrieval.vector_store as vector_store
    import core.retrieval.hybrid as hybrid

    tmp = tempfile.TemporaryDirectory(prefix="zhiyin-eval-")
    orig_store_file = rag_store.STORE_FILE
    orig_cloud_allowed = vector_store.cloud_writes_allowed
    orig_probe = vector_store.probe
    orig_audit = vector_store.outbound_guard.audit
    orig_rag_audit = rag_store.privacy.audit
    orig_assessment = rag_store.sources.log_assessment

    rag_store.STORE_FILE = Path(tmp.name) / "index.json"
    vector_store.cloud_writes_allowed = lambda: False
    vector_store.probe = lambda force=False: {"reachable": False, "backend": "offline-eval"}
    vector_store.outbound_guard.audit = lambda *a, **k: None
    rag_store.privacy.audit = lambda *a, **k: None
    rag_store.sources.log_assessment = lambda *a, **k: None
    vector_store.clear_local()

    def cleanup():
        rag_store.STORE_FILE = orig_store_file
        vector_store.cloud_writes_allowed = orig_cloud_allowed
        vector_store.probe = orig_probe
        vector_store.outbound_guard.audit = orig_audit
        rag_store.privacy.audit = orig_rag_audit
        rag_store.sources.log_assessment = orig_assessment
        vector_store.clear_local()
        tmp.cleanup()

    return rag_store, vector_store, hybrid, cleanup


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", dest="json_out", default="", help="导出结果 JSON 路径")
    args = ap.parse_args()

    data = json.loads(DATA.read_text(encoding="utf-8"))
    samples, cases = data["samples"], data["cases"]
    rag_store, vector_store, hybrid, cleanup = _load_isolated()
    try:
        # 两路统一 source_id=demo（D 级已批准），并按同一 chunk 口径对齐，
        # 使 hybrid._key 的 (source_id, title, text[:60]) 在稀疏与稠密之间可对齐。
        dense_items = []
        for s in samples:
            chunks = rag_store._chunks(s["text"])
            for i, chunk in enumerate(chunks):
                r = rag_store.ingest(chunk, source_id="demo", title=s["title"],
                                     purpose="research", purpose_ack=True, origin="pasted_text")
                if not r.get("ok"):
                    raise RuntimeError("稀疏入库失败 %s: %s" % (s["id"], r))
                dense_items.append({
                    "id": "%s#%d" % (s["id"], i),
                    "text": rag_store.snippet_from_start(chunk)[:rag_store.MAX_HIT_CHARS],
                    "title": s["title"],
                    "material_kind": s["material_kind"],
                })
        limit = vector_store.outbound_guard.OUTBOUND_POLICY["max_batch_points"]
        dense = {}
        for start in range(0, len(dense_items), limit):
            dense = vector_store.ingest(dense_items[start:start + limit],
                                        scope="public", source_id="demo")
            if dense.get("backend") != "local-memory":
                raise RuntimeError("评测必须走本地内存后端，实际 " + str(dense.get("backend")))

        rows = []
        for c in cases:
            q = c["q"]
            expected = set(c["expected_ids"])
            def uniq(ids):
                seen, out = set(), []
                for s in ids:
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
                return out[:TOP_K]

            sparse_ids = uniq(_sample_id(h["title"]) for h in rag_store.query(q, TOP_K * 2)["hits"])
            dense_ids = uniq(_sample_id(h["title"]) for h in vector_store.search(q, TOP_K * 2, scope="public")["hits"])
            fused = hybrid.search(q, TOP_K * 2)
            fused_ids = uniq(_sample_id(h["title"]) for h in fused["hits"])

            def hit(ids):
                return len(expected & set(ids)) / max(1, len(expected))

            def prec(ids):
                return len(expected & set(ids)) / max(1, len(ids))

            def mrr(ids):
                for rank, sid in enumerate(ids, 1):
                    if sid in expected:
                        return 1.0 / rank
                return 0.0

            dual = sum(1 for h in fused["hits"]
                       if {"sparse", "dense"} <= set(h.get("channels") or []))
            rows.append({
                "id": c["id"], "scene": c["scene"], "q": q,
                "expected": sorted(expected),
                "sparse_ids": sparse_ids, "dense_ids": dense_ids, "fused_ids": fused_ids,
                "hit_at_k": {"sparse": hit(sparse_ids), "dense": hit(dense_ids), "rrf": hit(fused_ids)},
                "precision_at_k": {"sparse": prec(sparse_ids), "dense": prec(dense_ids), "rrf": prec(fused_ids)},
                "mrr_at_k": {"sparse": mrr(sparse_ids), "dense": mrr(dense_ids), "rrf": mrr(fused_ids)},
                "dual_channel_hits": dual,
                "comparison": fused["comparison"],
            })

        def avg(key, channel):
            return round(sum(r[key][channel] for r in rows) / max(1, len(rows)), 4)

        summary = {
            "cases": len(rows), "samples": len(samples), "top_k": TOP_K,
            "hit_at_k": {ch: avg("hit_at_k", ch) for ch in ("sparse", "dense", "rrf")},
            "precision_at_k": {ch: avg("precision_at_k", ch) for ch in ("sparse", "dense", "rrf")},
            "mrr_at_k": {ch: avg("mrr_at_k", ch) for ch in ("sparse", "dense", "rrf")},
            "dual_channel_hits_total": sum(r["dual_channel_hits"] for r in rows),
            "empty_fused_cases": sum(1 for r in rows if not r["fused_ids"]),
            "embedding_backend": dense["embedding"]["backend"],
            "semantic": dense["embedding"]["semantic"],
            "note": data["meta"]["scoring_note"] + " 本结果只描述召回与排序，不声称生成质量提升。",
        }

        for r in rows:
            h = r["hit_at_k"]
            print("%s [%s] sparse=%.2f dense=%.2f rrf=%.2f | exp=%s fused=%s" % (
                r["id"], r["scene"], h["sparse"], h["dense"], h["rrf"],
                ",".join(r["expected"]), ",".join(r["fused_ids"])))
        print("--- SUMMARY ---")
        print(json.dumps(summary, ensure_ascii=False, indent=2))

        if args.json_out:
            out = Path(args.json_out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({"meta": data["meta"], "summary": summary, "cases": rows},
                                      ensure_ascii=False, indent=2), encoding="utf-8")
            print("EXPORTED", out)
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
