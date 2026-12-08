"""Data contracts for offline relay contact rewrite ranking evaluation."""

from dataclasses import dataclass, field


class OfflineEvalError(ValueError):
    """Raised when evaluation parameters or case schemas are invalid."""


@dataclass(frozen=True)
class EvalQueryCase:
    """Single offline ranking evaluation query with ordered predictions and ground-truth positives."""

    query_id: str
    query: str
    ranked_ids: tuple[str, ...]
    relevant_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "query": self.query,
            "ranked_ids": list(self.ranked_ids),
            "relevant_ids": list(self.relevant_ids),
        }


@dataclass(frozen=True)
class PerQueryEvalResult:
    """Per-query ranking metrics and explicit empty/negative bucket status code."""

    query_id: str
    status_code: str
    mrr: float
    ndcg_at_k: float
    recall_at_k: float
    precision_at_k: float
    average_precision: float
    hit_count: int
    positive_count: int
    candidate_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "status_code": self.status_code,
            "mrr": self.mrr,
            "ndcg_at_k": self.ndcg_at_k,
            "recall_at_k": self.recall_at_k,
            "precision_at_k": self.precision_at_k,
            "average_precision": self.average_precision,
            "hit_count": self.hit_count,
            "positive_count": self.positive_count,
            "candidate_count": self.candidate_count,
        }


@dataclass(frozen=True)
class OfflineEvalReport:
    """Aggregate offline ranking report explicitly separating empty-positive and all-negative buckets."""

    k: int
    status_code: str
    total_queries: int
    valid_queries: int
    empty_positive_queries: int
    all_negative_buckets: int
    empty_candidate_queries: int
    macro_valid_mrr: float
    macro_valid_ndcg_at_k: float
    macro_valid_recall_at_k: float
    macro_valid_map: float
    all_queries_zero_fill_mrr: float
    all_queries_zero_fill_ndcg_at_k: float
    all_queries_zero_fill_recall_at_k: float
    per_query: tuple[PerQueryEvalResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "k": self.k,
            "status_code": self.status_code,
            "total_queries": self.total_queries,
            "valid_queries": self.valid_queries,
            "empty_positive_queries": self.empty_positive_queries,
            "all_negative_buckets": self.all_negative_buckets,
            "empty_candidate_queries": self.empty_candidate_queries,
            "macro_valid_mrr": self.macro_valid_mrr,
            "macro_valid_ndcg_at_k": self.macro_valid_ndcg_at_k,
            "macro_valid_recall_at_k": self.macro_valid_recall_at_k,
            "macro_valid_map": self.macro_valid_map,
            "all_queries_zero_fill_mrr": self.all_queries_zero_fill_mrr,
            "all_queries_zero_fill_ndcg_at_k": self.all_queries_zero_fill_ndcg_at_k,
            "all_queries_zero_fill_recall_at_k": self.all_queries_zero_fill_recall_at_k,
            "per_query": [item.to_dict() for item in self.per_query],
        }
