"""Service implementing Tarjan SCC cycle condensation and length-normalized beam search."""

from collections import deque
import math

from .contracts import (
    AliasEdge,
    CondensedGraph,
    RewriteCandidate,
    RewriteTree,
    SynonymGraphError,
)


def _pick_representative(
    members: list[str],
    canonical_nodes: set[str],
) -> str:
    def _rank_key(node: str) -> tuple[int, int, int, str]:
        is_canon = 0 if node in canonical_nodes else 1
        is_alloy_code = 0 if node.startswith("Ag") and node.isascii() else 1
        return (is_canon, is_alloy_code, len(node), node)

    return min(members, key=_rank_key)


class SilverSynGraphService:
    """Builds cycle-free alias DAGs via Tarjan SCC and searches rewrite trees with n-gram blocking."""

    def __init__(self, initial_config_hash: str = "seed-v0") -> None:
        self._active_config_hash: str = initial_config_hash
        self._dag_cache: dict[str, CondensedGraph] = {}
        self._rewrite_cache: dict[tuple[str, str, str, int, int, int], RewriteTree] = {}
        self._invalidation_count: int = 0

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self._active_config_hash,
            "dag_cache_size": len(self._dag_cache),
            "rewrite_cache_size": len(self._rewrite_cache),
            "invalidation_count": self._invalidation_count,
        }

    def invalidate_cache(self, new_config_hash: str | None = None) -> dict[str, object]:
        cleared_dags = len(self._dag_cache)
        cleared_rewrites = len(self._rewrite_cache)
        self._dag_cache.clear()
        self._rewrite_cache.clear()
        if new_config_hash:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return {
            "module": "silver_syn_graph",
            "cleared_dags": cleared_dags,
            "cleared_rewrites": cleared_rewrites,
            "active_config_hash": self._active_config_hash,
            "invalidation_count": self._invalidation_count,
        }

    def tarjan_scc(self, nodes: set[str], adj: dict[str, list[str]]) -> list[list[str]]:
        """Compute strongly connected components deterministically using iterative-safe Tarjan."""
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        components: list[list[str]] = []

        def strongconnect(start_node: str) -> None:
            nonlocal index_counter
            call_stack: list[tuple[str, int]] = [(start_node, 0)]
            indices[start_node] = index_counter
            lowlink[start_node] = index_counter
            index_counter += 1
            stack.append(start_node)
            on_stack.add(start_node)

            while call_stack:
                v, nbr_idx = call_stack[-1]
                neighbors = adj.get(v, [])
                if nbr_idx < len(neighbors):
                    call_stack[-1] = (v, nbr_idx + 1)
                    w = neighbors[nbr_idx]
                    if w not in indices:
                        indices[w] = index_counter
                        lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_stack.append((w, 0))
                    elif w in on_stack:
                        lowlink[v] = min(lowlink[v], indices[w])
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[v])
                    if lowlink[v] == indices[v]:
                        comp: list[str] = []
                        while True:
                            member = stack.pop()
                            on_stack.remove(member)
                            comp.append(member)
                            if member == v:
                                break
                        comp.sort()
                        components.append(comp)

        for node in sorted(nodes):
            if node not in indices:
                strongconnect(node)
        return components

    def build_condensed_dag(
        self,
        edges_raw: list[dict[str, object]] | list[AliasEdge],
        canonical_nodes: list[str] | None = None,
        config_hash: str | None = None,
        strict_acyclic: bool = False,
    ) -> CondensedGraph:
        cfg_hash = config_hash or self._active_config_hash
        if not strict_acyclic and cfg_hash in self._dag_cache:
            return self._dag_cache[cfg_hash]

        parsed_edges: list[AliasEdge] = []
        nodes: set[str] = set(canonical_nodes or [])
        adj: dict[str, list[str]] = {}
        self_loops: set[str] = set()

        for item in edges_raw:
            if isinstance(item, AliasEdge):
                edge = item
            elif isinstance(item, dict):
                src = str(item.get("src", "")).strip()
                dst = str(item.get("dst", "")).strip()
                weight = float(item.get("weight", 0.5))
                tag = str(item.get("tag", "alias")).strip() or "alias"
                if not src or not dst:
                    raise SynonymGraphError("edge src and dst must be non-empty")
                if not (0.0 < weight <= 1.0):
                    raise SynonymGraphError(f"edge weight must be in (0, 1], got {weight}")
                edge = AliasEdge(src=src, dst=dst, weight=weight, tag=tag)
            else:
                raise SynonymGraphError("unsupported edge entry type")
            parsed_edges.append(edge)
            nodes.add(edge.src)
            nodes.add(edge.dst)
            adj.setdefault(edge.src, []).append(edge.dst)
            if edge.src == edge.dst:
                self_loops.add(edge.src)

        for k in adj:
            adj[k] = sorted(set(adj[k]))

        sccs = self.tarjan_scc(nodes, adj)
        canon_set = set(canonical_nodes or [])
        detected_cycles: list[tuple[str, ...]] = []
        node_to_rep: dict[str, str] = {}

        for comp in sccs:
            if len(comp) > 1 or (len(comp) == 1 and comp[0] in self_loops):
                detected_cycles.append(tuple(comp))
            rep = _pick_representative(comp, canon_set)
            for member in comp:
                node_to_rep[member] = rep

        if strict_acyclic and detected_cycles:
            cycle_desc = "; ".join(" -> ".join(c) for c in detected_cycles[:4])
            raise SynonymGraphError(f"cycle detected in strict acyclic mode: {cycle_desc}")

        best_dag_edges: dict[tuple[str, str], AliasEdge] = {}
        for edge in parsed_edges:
            u_rep = node_to_rep[edge.src]
            v_rep = node_to_rep[edge.dst]
            if u_rep == v_rep:
                continue
            key = (u_rep, v_rep)
            existing = best_dag_edges.get(key)
            if existing is None or edge.weight > existing.weight:
                best_dag_edges[key] = AliasEdge(src=u_rep, dst=v_rep, weight=edge.weight, tag=edge.tag)

        dag_edges = tuple(sorted(best_dag_edges.values(), key=lambda e: (e.src, -e.weight, e.dst)))
        rep_nodes = sorted(set(node_to_rep.values()))
        indegree: dict[str, int] = {node: 0 for node in rep_nodes}
        dag_adj: dict[str, list[str]] = {node: [] for node in rep_nodes}
        for edge in dag_edges:
            dag_adj[edge.src].append(edge.dst)
            indegree[edge.dst] += 1

        queue = deque(sorted(n for n, deg in indegree.items() if deg == 0))
        topo: list[str] = []
        while queue:
            cur = queue.popleft()
            topo.append(cur)
            for nxt in sorted(dag_adj[cur]):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)

        if len(topo) != len(rep_nodes):
            raise SynonymGraphError("condensed graph failed topological verification")

        condensed = CondensedGraph(
            config_hash=cfg_hash,
            sccs=tuple(tuple(c) for c in sccs),
            detected_cycles=tuple(detected_cycles),
            node_to_rep=node_to_rep,
            topological_order=tuple(topo),
            edges=dag_edges,
        )
        if not strict_acyclic:
            self._dag_cache[cfg_hash] = condensed
        return condensed

    def search_rewrites(
        self,
        seed_term: str,
        edges_raw: list[dict[str, object]] | list[AliasEdge],
        canonical_nodes: list[str] | None = None,
        target_load: str = "",
        beam_width: int = 4,
        max_steps: int = 4,
        ngram_block_size: int = 2,
        length_penalty_alpha: float = 0.65,
        config_hash: str | None = None,
    ) -> RewriteTree:
        clean_seed = " ".join(seed_term.strip().split())
        if not clean_seed:
            raise SynonymGraphError("seed_term cannot be empty")
        if beam_width < 1 or max_steps < 1:
            raise SynonymGraphError("beam_width and max_steps must be >= 1")
        if ngram_block_size < 1:
            raise SynonymGraphError("ngram_block_size must be >= 1")

        cfg_hash = config_hash or self._active_config_hash
        cache_key = (cfg_hash, clean_seed, target_load, beam_width, max_steps, ngram_block_size)
        cached = self._rewrite_cache.get(cache_key)
        if cached is not None:
            return RewriteTree(
                config_hash=cached.config_hash,
                seed_term=cached.seed_term,
                resolved_root=cached.resolved_root,
                cache_hit=True,
                detected_cycles=cached.detected_cycles,
                candidates=cached.candidates,
            )

        dag = self.build_condensed_dag(edges_raw, canonical_nodes=canonical_nodes, config_hash=cfg_hash)
        root = dag.node_to_rep.get(clean_seed, clean_seed)

        adj: dict[str, list[AliasEdge]] = {}
        for edge in dag.edges:
            adj.setdefault(edge.src, []).append(edge)

        def _norm_score(raw_log_prob: float, path_len: int) -> float:
            denom = ((5.0 + float(path_len)) / 6.0) ** length_penalty_alpha
            return round(raw_log_prob / denom, 6)

        # Beam entries: (norm_score, raw_log_prob, path_nodes, tags, visited, ngrams)
        beam: list[tuple[float, float, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[tuple[str, ...]]]] = [
            (0.0, 0.0, (root,), (), frozenset({root}), frozenset())
        ]
        completed: list[RewriteCandidate] = []

        for _step in range(max_steps):
            next_beam: list[
                tuple[float, float, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[tuple[str, ...]]]
            ] = []
            for _score, raw_lp, path, tags, visited, ngrams in beam:
                tail = path[-1]
                outgoing = adj.get(tail, [])
                if not outgoing:
                    if len(path) > 1:
                        completed.append(
                            RewriteCandidate(
                                path=path,
                                canonical_target=tail,
                                raw_log_prob=round(raw_lp, 6),
                                normalized_score=_norm_score(raw_lp, len(path)),
                                tags=tags,
                            )
                        )
                    continue

                for edge in outgoing:
                    if edge.dst in visited:
                        continue
                    candidate_path = path + (edge.dst,)
                    if len(candidate_path) >= ngram_block_size:
                        ng = candidate_path[-ngram_block_size:]
                        if ng in ngrams:
                            continue
                        new_ngrams = ngrams | {ng}
                    else:
                        new_ngrams = ngrams

                    bonus = 0.0
                    if target_load and target_load.upper() in edge.dst.upper():
                        bonus = 0.12
                    step_lp = math.log(min(max(edge.weight, 1e-6), 0.995)) + bonus
                    new_raw_lp = raw_lp + step_lp
                    new_norm = _norm_score(new_raw_lp, len(candidate_path))
                    new_tags = tags + (edge.tag,)
                    next_beam.append(
                        (
                            new_norm,
                            new_raw_lp,
                            candidate_path,
                            new_tags,
                            visited | {edge.dst},
                            new_ngrams,
                        )
                    )
                    completed.append(
                        RewriteCandidate(
                            path=candidate_path,
                            canonical_target=edge.dst,
                            raw_log_prob=round(new_raw_lp, 6),
                            normalized_score=new_norm,
                            tags=new_tags,
                        )
                    )

            if not next_beam:
                break
            next_beam.sort(key=lambda item: (-item[0], item[2]))
            beam = next_beam[:beam_width]

        if not completed and root:
            completed.append(
                RewriteCandidate(
                    path=(root,),
                    canonical_target=root,
                    raw_log_prob=-0.05,
                    normalized_score=_norm_score(-0.05, 1),
                    tags=("self_canonical",),
                )
            )

        dedup: dict[tuple[str, ...], RewriteCandidate] = {}
        for cand in completed:
            if not any(part.strip() == "" for part in cand.path):
                prev = dedup.get(cand.path)
                if prev is None or cand.normalized_score > prev.normalized_score:
                    dedup[cand.path] = cand

        ranked = tuple(
            sorted(dedup.values(), key=lambda c: (-c.normalized_score, -len(c.path), c.path))[: beam_width * 2]
        )
        result = RewriteTree(
            config_hash=cfg_hash,
            seed_term=clean_seed,
            resolved_root=root,
            cache_hit=False,
            detected_cycles=dag.detected_cycles,
            candidates=ranked,
        )
        self._rewrite_cache[cache_key] = result
        return result
