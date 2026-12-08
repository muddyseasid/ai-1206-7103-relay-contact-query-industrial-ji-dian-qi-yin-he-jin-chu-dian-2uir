"""Offline ranking evaluator for MRR, NDCG@k, Recall@k, and MAP with zero-division safety."""

import math

from .contracts import (
    EvalQueryCase,
    OfflineEvalError,
    OfflineEvalReport,
    PerQueryEvalResult,
)


def _coerce_cases(raw_cases: list[dict[str, object]] | list[EvalQueryCase]) -> list[EvalQueryCase]:
    cases: list[EvalQueryCase] = []
    for idx, item in enumerate(raw_cases):
        if isinstance(item, EvalQueryCase):
            cases.append(item)
        elif isinstance(item, dict):
            qid = str(item.get("query_id", "")).strip() or f"q-{idx + 1}"
            query = str(item.get("query", "")).strip()
            ranked_raw = item.get("ranked_ids")
            rel_raw = item.get("relevant_ids")
            if not isinstance(ranked_raw, list) or not isinstance(rel_raw, list):
                raise OfflineEvalError(f"case {qid} must provide list 'ranked_ids' and 'relevant_ids'")
            # Deduplicate ranked predictions while preserving order
            seen: set[str] = set()
            ranked_dedup: list[str] = []
            for cid in ranked_raw:
                s = str(cid).strip()
                if s and s not in seen:
                    seen.add(s)
                    ranked_dedup.append(s)
            rel_dedup = tuple(dict.fromkeys(str(rid).strip() for rid in rel_raw if str(rid).strip()))
            cases.append(
                EvalQueryCase(
                    query_id=qid,
                    query=query,
                    ranked_ids=tuple(ranked_dedup),
                    relevant_ids=rel_dedup,
                )
            )
        else:
            raise OfflineEvalError(f"unsupported case entry at index {idx}")
    return cases


class RelayOfflineEvalService:
    """Computes MRR, NDCG@k, Recall@k, and MAP while guarding empty-positive and all-negative buckets."""

    def evaluate_case(self, case: EvalQueryCase, k: int) -> PerQueryEvalResult:
        if k < 1:
            raise OfflineEvalError("k must be >= 1")
        pos_set = set(case.relevant_ids)
        pos_count = len(pos_set)
        cand_count = len(case.ranked_ids)

        if pos_count == 0:
            return PerQueryEvalResult(
                query_id=case.query_id,
                status_code="NO_POSITIVES",
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                precision_at_k=0.0,
                average_precision=0.0,
                hit_count=0,
                positive_count=0,
                candidate_count=cand_count,
            )

        if cand_count == 0:
            return PerQueryEvalResult(
                query_id=case.query_id,
                status_code="EMPTY_CANDIDATES",
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                precision_at_k=0.0,
                average_precision=0.0,
                hit_count=0,
                positive_count=pos_count,
                candidate_count=0,
            )

        top_k = case.ranked_ids[:k]
        hits_in_k = [cid for cid in top_k if cid in pos_set]
        if not hits_in_k:
            # Check if any positive exists past k for MRR/AP
            first_rank = next((idx + 1 for idx, cid in enumerate(case.ranked_ids) if cid in pos_set), None)
            mrr = (1.0 / first_rank) if first_rank is not None else 0.0
            ap = self._average_precision(case.ranked_ids, pos_set)
            status = "ALL_NEGATIVE_BUCKET" if first_rank is None else "HIT_OUTSIDE_TOPK"
            return PerQueryEvalResult(
                query_id=case.query_id,
                status_code=status,
                mrr=round(mrr, 6),
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                precision_at_k=0.0,
                average_precision=round(ap, 6),
                hit_count=0,
                positive_count=pos_count,
                candidate_count=cand_count,
            )

        first_rank = next(idx + 1 for idx, cid in enumerate(case.ranked_ids) if cid in pos_set)
        mrr = 1.0 / first_rank
        dcg = sum(
            1.0 / math.log2(rank + 1.0)
            for rank, cid in enumerate(top_k, start=1)
            if cid in pos_set
        )
        ideal_hits = min(pos_count, k)
        idcg = sum(1.0 / math.log2(rank + 1.0) for rank in range(1, ideal_hits + 1))
        ndcg = dcg / idcg if idcg > 0.0 else 0.0
        recall = len(hits_in_k) / pos_count
        precision = len(hits_in_k) / len(top_k)
        ap = self._average_precision(case.ranked_ids, pos_set)

        return PerQueryEvalResult(
            query_id=case.query_id,
            status_code="OK",
            mrr=round(mrr, 6),
            ndcg_at_k=round(ndcg, 6),
            recall_at_k=round(recall, 6),
            precision_at_k=round(precision, 6),
            average_precision=round(ap, 6),
            hit_count=len(hits_in_k),
            positive_count=pos_count,
            candidate_count=cand_count,
        )

    def _average_precision(self, ranked_ids: tuple[str, ...], pos_set: set[str]) -> float:
        if not pos_set or not ranked_ids:
            return 0.0
        hits = 0
        sum_prec = 0.0
        for rank, cid in enumerate(ranked_ids, start=1):
            if cid in pos_set:
                hits += 1
                sum_prec += hits / rank
        return sum_prec / len(pos_set)

    def evaluate_dataset(
        self,
        raw_cases: list[dict[str, object]] | list[EvalQueryCase],
        k: int = 3,
    ) -> OfflineEvalReport:
        if k < 1:
            raise OfflineEvalError("k must be >= 1")
        cases = _coerce_cases(raw_cases)
        if not cases:
            return OfflineEvalReport(
                k=k,
                status_code="EMPTY_DATASET",
                total_queries=0,
                valid_queries=0,
                empty_positive_queries=0,
                all_negative_buckets=0,
                empty_candidate_queries=0,
                macro_valid_mrr=0.0,
                macro_valid_ndcg_at_k=0.0,
                macro_valid_recall_at_k=0.0,
                macro_valid_map=0.0,
                all_queries_zero_fill_mrr=0.0,
                all_queries_zero_fill_ndcg_at_k=0.0,
                all_queries_zero_fill_recall_at_k=0.0,
                per_query=(),
            )

        # Deterministic ordering by query_id ensures permutation invariance across case shuffling
        ordered_cases = sorted(cases, key=lambda c: c.query_id)
        per_query = tuple(self.evaluate_case(case, k=k) for case in ordered_cases)

        valid_items = [item for item in per_query if item.status_code != "NO_POSITIVES"]
        empty_pos_count = sum(1 for item in per_query if item.status_code == "NO_POSITIVES")
        all_neg_count = sum(1 for item in per_query if item.status_code == "ALL_NEGATIVE_BUCKET")
        empty_cand_count = sum(1 for item in per_query if item.status_code == "EMPTY_CANDIDATES")

        if valid_items:
            v_n = len(valid_items)
            valid_mrr = sum(item.mrr for item in valid_items) / v_n
            valid_ndcg = sum(item.ndcg_at_k for item in valid_items) / v_n
            valid_recall = sum(item.recall_at_k for item in valid_items) / v_n
            valid_map = sum(item.average_precision for item in valid_items) / v_n
            overall_status = "OK_WITH_DEGRADED_BUCKETS" if (empty_pos_count or all_neg_count or empty_cand_count) else "OK"
        else:
            valid_mrr = 0.0
            valid_ndcg = 0.0
            valid_recall = 0.0
            valid_map = 0.0
            overall_status = "NO_VALID_POSITIVE_QUERIES"

        t_n = len(per_query)
        zero_mrr = sum(item.mrr for item in per_query) / t_n
        zero_ndcg = sum(item.ndcg_at_k for item in per_query) / t_n
        zero_recall = sum(item.recall_at_k for item in per_query) / t_n

        return OfflineEvalReport(
            k=k,
            status_code=overall_status,
            total_queries=t_n,
            valid_queries=len(valid_items),
            empty_positive_queries=empty_pos_count,
            all_negative_buckets=all_neg_count,
            empty_candidate_queries=empty_cand_count,
            macro_valid_mrr=round(valid_mrr, 6),
            macro_valid_ndcg_at_k=round(valid_ndcg, 6),
            macro_valid_recall_at_k=round(valid_recall, 6),
            macro_valid_map=round(valid_map, 6),
            all_queries_zero_fill_mrr=round(zero_mrr, 6),
            all_queries_zero_fill_ndcg_at_k=round(zero_ndcg, 6),
            all_queries_zero_fill_recall_at_k=round(zero_recall, 6),
            per_query=per_query,
        )
