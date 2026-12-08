"""Data contracts for Tarjan SCC condensation and constrained beam search rewrite trees."""

from dataclasses import dataclass, field


class SynonymGraphError(ValueError):
    """Raised when synonym graph construction or beam decoding fails validation."""


@dataclass(frozen=True)
class AliasEdge:
    """Directed weighted edge in the silver contact alias graph."""

    src: str
    dst: str
    weight: float
    tag: str = "alias"

    def to_dict(self) -> dict[str, object]:
        return {
            "src": self.src,
            "dst": self.dst,
            "weight": self.weight,
            "tag": self.tag,
        }


@dataclass(frozen=True)
class CondensedGraph:
    """Cycle-free condensation DAG produced by Tarjan SCC collapse."""

    config_hash: str
    sccs: tuple[tuple[str, ...], ...]
    detected_cycles: tuple[tuple[str, ...], ...]
    node_to_rep: dict[str, str]
    topological_order: tuple[str, ...]
    edges: tuple[AliasEdge, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "config_hash": self.config_hash,
            "scc_count": len(self.sccs),
            "detected_cycles": [list(c) for c in self.detected_cycles],
            "node_to_rep": dict(self.node_to_rep),
            "topological_order": list(self.topological_order),
            "edge_count": len(self.edges),
        }


@dataclass(frozen=True)
class RewriteCandidate:
    """Single non-empty, cycle-free rewrite path from constrained beam search."""

    path: tuple[str, ...]
    canonical_target: str
    raw_log_prob: float
    normalized_score: float
    tags: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "path": list(self.path),
            "canonical_target": self.canonical_target,
            "raw_log_prob": self.raw_log_prob,
            "normalized_score": self.normalized_score,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class RewriteTree:
    """Canonical rewrite tree bound to an edition config_hash."""

    config_hash: str
    seed_term: str
    resolved_root: str
    cache_hit: bool
    detected_cycles: tuple[tuple[str, ...], ...]
    candidates: tuple[RewriteCandidate, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "config_hash": self.config_hash,
            "seed_term": self.seed_term,
            "resolved_root": self.resolved_root,
            "cache_hit": self.cache_hit,
            "detected_cycles": [list(c) for c in self.detected_cycles],
            "candidates": [cand.to_dict() for cand in self.candidates],
        }
