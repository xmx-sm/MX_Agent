# -*- coding: utf-8 -*-
"""记忆与 RAG 评测工具：召回率、准确率、MRR/NDCG、权限过滤与隔离泄漏。

不绑定具体向量库：RAG 检索器只需实现 ``retriever(query) -> docs``（同步或异步），
docs 可为 id 字符串或带 ``id`` 字段的字典；记忆评测直接使用 ``MemoryManager``。
"""

from __future__ import annotations

import asyncio
import inspect
import math
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Sequence


def _extract_ids(results: Any, id_field: str = "id") -> List[str]:
    if results is None:
        return []
    if isinstance(results, dict):
        results = results.get("results") or results.get("docs") or results.get("data") or []
    ids: List[str] = []
    for item in list(results):
        if isinstance(item, (str, int)):
            ids.append(str(item))
        elif isinstance(item, dict):
            value = item.get(id_field, item.get("_id", item.get("doc_id", item.get("step_id"))))
            if value is not None:
                ids.append(str(value))
    return ids


def _dcg(relevances: Sequence[int]) -> float:
    return sum((2 ** rel - 1) / math.log2(i + 2) for i, rel in enumerate(relevances) if rel)


def _query_metrics(returned: Sequence[str], relevant: Iterable[str], k: int) -> Dict[str, Any]:
    relevant_set = {str(x) for x in relevant}
    top = list(returned)[:k]
    hits = [doc_id for doc_id in top if doc_id in relevant_set]
    recall = len(hits) / len(relevant_set) if relevant_set else 1.0
    precision = len(hits) / max(1, len(top)) if top else 0.0
    valid_precision = len(hits) / k if k > 0 else 0.0
    mrr = 0.0
    for rank, doc_id in enumerate(top, 1):
        if doc_id in relevant_set:
            mrr = 1.0 / rank
            break
    rel_flags = [1 if doc_id in relevant_set else 0 for doc_id in top]
    dcg = _dcg(rel_flags)
    ideal = _dcg([1] * min(len(relevant_set), k))
    ndcg = dcg / ideal if ideal > 0 else 0.0
    return {
        "returned": top,
        "relevant": sorted(relevant_set),
        "hits": hits,
        "recall": recall,
        "precision": precision,
        "precision_at_k": valid_precision,
        "hit_rate": 1.0 if hits else 0.0,
        "mrr": mrr,
        "ndcg": ndcg,
    }


def _aggregate(per_query: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(per_query)
    if n == 0:
        return {
            "n": 0, "recall_at_k": 0.0, "precision_at_k": 0.0,
            "hit_rate": 0.0, "mrr": 0.0, "ndcg_at_k": 0.0, "details": [],
        }
    return {
        "n": n,
        "recall_at_k": round(sum(q["recall"] for q in per_query) / n, 4),
        "precision_at_k": round(sum(q["precision_at_k"] for q in per_query) / n, 4),
        "hit_rate": round(sum(q["hit_rate"] for q in per_query) / n, 4),
        "mrr": round(sum(q["mrr"] for q in per_query) / n, 4),
        "ndcg_at_k": round(sum(q["ndcg"] for q in per_query) / n, 4),
        "details": per_query,
    }


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def evaluate_retrieval_async(retriever: Callable[..., Any],
                                   dataset: Sequence[Dict[str, Any]], *,
                                   k: int = 5, id_field: str = "id",
                                   query_key: str = "query",
                                   relevant_key: str = "relevant") -> Dict[str, Any]:
    """异步版 RAG/记忆检索评测。"""
    per_query: List[Dict[str, Any]] = []
    for item in dataset:
        query = str(item.get(query_key) or "")
        relevant = item.get(relevant_key) or []
        try:
            results = retriever(query, k)
        except TypeError:
            results = retriever(query)
        if inspect.isawaitable(results):
            results = await results
        ids = _extract_ids(results, id_field)[:max(0, int(k))]
        metrics = _query_metrics(ids, relevant, int(k))
        metrics["query"] = query
        per_query.append(metrics)
    out = _aggregate(per_query)
    out["k"] = int(k)
    return out


def evaluate_retrieval(retriever: Callable[..., Any],
                       dataset: Sequence[Dict[str, Any]], *,
                       k: int = 5, id_field: str = "id",
                       query_key: str = "query",
                       relevant_key: str = "relevant") -> Dict[str, Any]:
    """评测 RAG/记忆检索器的召回率、Precision@K、HitRate、MRR、NDCG@K（同步入口）。

    dataset 元素：``{"query": "...", "relevant": ["doc1", ...]}``；
    异步环境请使用 ``await evaluate_retrieval_async(...)``。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(evaluate_retrieval_async(
            retriever, dataset, k=k, id_field=id_field,
            query_key=query_key, relevant_key=relevant_key))
    raise RuntimeError("当前处于事件循环中，请改用 await evaluate_retrieval_async(...)")


def tokenize_text(text: str) -> List[str]:
    """中英文混合简易分词：英文/数字按词，中文按单字，用于答案准确率评测。"""
    text = str(text or "").lower()
    tokens = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", text)
    return tokens


def _token_f1(pred: str, ref: str) -> float:
    p_tokens = tokenize_text(pred)
    r_tokens = tokenize_text(ref)
    if not p_tokens and not r_tokens:
        return 1.0
    if not p_tokens or not r_tokens:
        return 0.0
    from collections import Counter
    common = Counter(p_tokens) & Counter(r_tokens)
    overlap = sum(common.values())
    if overlap == 0:
        return 0.0
    precision = overlap / len(p_tokens)
    recall = overlap / len(r_tokens)
    return 2 * precision * recall / (precision + recall)


def evaluate_answer_accuracy(predictions: Sequence[str], references: Sequence[str]) -> Dict[str, Any]:
    """评测答案准确率：完全匹配、包含匹配、平均 token F1。"""
    if len(predictions) != len(references):
        raise ValueError("predictions 与 references 长度必须一致")
    if not predictions:
        return {"n": 0, "exact_match": 0.0, "contains_match": 0.0, "token_f1": 0.0, "details": []}
    details = []
    exact = contains = f1_sum = 0.0
    for pred, ref in zip(predictions, references):
        p_norm = re.sub(r"\s+", " ", str(pred or "").strip().lower())
        r_norm = re.sub(r"\s+", " ", str(ref or "").strip().lower())
        is_exact = p_norm == r_norm
        is_contains = bool(r_norm) and r_norm in p_norm
        f1 = _token_f1(p_norm, r_norm)
        exact += 1.0 if is_exact else 0.0
        contains += 1.0 if is_contains else 0.0
        f1_sum += f1
        details.append({"prediction": pred, "reference": ref,
                        "exact": is_exact, "contains": is_contains, "token_f1": round(f1, 4)})
    n = len(predictions)
    return {
        "n": n,
        "exact_match": round(exact / n, 4),
        "contains_match": round(contains / n, 4),
        "token_f1": round(f1_sum / n, 4),
        "details": details,
    }


async def evaluate_permission_filter(retriever: Callable[..., Any],
                                     cases: Sequence[Dict[str, Any]], *,
                                     k: int = 5,
                                     id_field: str = "id") -> Dict[str, Any]:
    """评测检索权限过滤：返回结果中是否混入 forbidden 文档（租户/用户越权泄漏）。

    cases 元素：``{"query": "...", "allowed_ids": [...], "forbidden_ids": [...], "expected_ids": [...]}``。
    ``expected_ids`` 可省略，默认取 allowed_ids。
    """
    total_returned = 0
    leaks = 0
    passed = 0
    hits = 0
    expected_total = 0
    details = []
    for case in cases:
        query = str(case.get("query") or "")
        allowed = {str(x) for x in (case.get("allowed_ids") or [])}
        forbidden = {str(x) for x in (case.get("forbidden_ids") or [])}
        expected = {str(x) for x in (case.get("expected_ids") or case.get("allowed_ids") or [])}
        raw = retriever(query, k)
        if inspect.isawaitable(raw):
            raw = await raw
        ids = _extract_ids(raw, id_field)[:max(0, int(k))]
        leaked = [i for i in ids if i in forbidden]
        hit = [i for i in ids if i in expected]
        total_returned += len(ids)
        leaks += len(leaked)
        hits += len(hit)
        expected_total += len(expected)
        if not leaked:
            passed += 1
        details.append({
            "query": query, "returned": ids, "leaked": leaked,
            "hits": hit, "passed": not leaked,
        })
    n = len(cases)
    return {
        "n": n,
        "leak_count": leaks,
        "total_returned": total_returned,
        "filter_pass_rate": round(passed / n, 4) if n else 1.0,
        "allowed_recall": round(hits / expected_total, 4) if expected_total else 1.0,
        "details": details,
    }


async def evaluate_memory_retrieval(memory_manager: Any, identity: Any,
                                    dataset: Sequence[Dict[str, Any]], *,
                                    k: int = 5,
                                    other_identities: Sequence[Any] | None = None) -> Dict[str, Any]:
    """评测长期记忆检索召回率、MRR/NDCG 与用户/Agent/租户隔离泄漏。

    dataset 元素：``{"query": "...", "relevant_ids": [memory_id, ...],
    "scope": "user"|"agent"|"session"|..., "category": optional}``。
    """
    per_query: List[Dict[str, Any]] = []
    isolation_leaks = 0
    for item in dataset:
        query = str(item.get("query") or "")
        relevant = [str(x) for x in (item.get("relevant_ids") or item.get("relevant") or [])]
        scope = item.get("scope", "user")
        category = item.get("category")
        results = await memory_manager.search(
            identity, query, scope=scope, category=category, limit=k)
        ids = [str(r.get("id")) for r in results][:max(0, int(k))]
        metrics = _query_metrics(ids, relevant, int(k))
        metrics["query"] = query
        forbidden = {str(x) for x in (item.get("forbidden_ids") or [])}
        leaked = [i for i in ids if i in forbidden]
        for other in other_identities or []:
            other_results = await memory_manager.search(
                other, query, scope=scope, category=category, limit=k)
            other_ids = [str(r.get("id")) for r in other_results]
            leaked.extend([i for i in other_ids if i in {str(x) for x in relevant}])
        isolation_leaks += len(leaked)
        metrics["leaked"] = leaked
        per_query.append(metrics)
    out = _aggregate(per_query)
    out["isolation_leaks"] = isolation_leaks
    out["k"] = int(k)
    return out


__all__ = [
    "evaluate_retrieval", "evaluate_retrieval_async", "evaluate_answer_accuracy",
    "evaluate_permission_filter", "evaluate_memory_retrieval",
    "tokenize_text",
]
