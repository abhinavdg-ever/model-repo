"""Evidence costs plus the move margin, then one order.

Nodes: 0 = START / END (the order is a loop through it), 1..n = the pages in scan order.
cost(a, b) = -log P_evidence(b follows a) + margin, unless b is a's scan successor
(a -> a + 1, START -> 1, n -> END), which pays no margin. A pair the candidate step never scored
gets P = FLOOR.

* up to ``EXACT_MAX`` pages: exact (Held-Karp);
* ``search`` -- block moves and reversals from the scan order while the total cost drops;
* ``cover``  -- the assignment problem (each page picks one successor and one predecessor; scipy) gives
  the loop through START plus, possibly, separate cycles; each is broken at its dearest link and
  inserted where it costs least; then the search polishes the result;
* ``best``   -- both, and the cheaper order (v9).

``reverse_share``: a link to the page scanned just before (a reversed run read backwards) pays that
share of the margin. ``swaps``: the search also swaps two pages anywhere.

Anchors: a forced link a -> b costs nothing and every other link out of a or into b costs
ANCHOR_PENALTY more; the search then starts from the scan order with each anchored chain kept together.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

EXACT_MAX = 11
ANCHOR_PENALTY = 25.0
FLOOR = 1e-6  # probability of a pair the candidate step never scored


def cost_matrix(n: int, probs: dict[tuple[int, int], float]) -> np.ndarray:
    """(n+1) x (n+1) costs over node 0 = START and nodes 1..n = pages in scan order."""
    cost = np.full((n + 1, n + 1), -math.log(FLOOR))
    for (a, b), p in probs.items():
        cost[a, b] = -math.log(max(FLOOR, min(1.0, p)))
    np.fill_diagonal(cost, np.inf)
    return cost


def path_cost(order: Sequence[int], cost: np.ndarray) -> float:
    full = [0, *order, 0]
    return float(sum(cost[a, b] for a, b in zip(full, full[1:])))


def held_karp(cost: np.ndarray) -> list[int]:
    n = cost.shape[0] - 1
    if n <= 1:
        return list(range(1, n + 1))
    full = 1 << n
    dp = np.full((full, n), np.inf)
    parent = np.full((full, n), -1, dtype=np.int64)
    for j in range(n):
        dp[1 << j, j] = cost[0, j + 1]
    for mask in range(full):
        row = dp[mask]
        for j in range(n):
            if not (mask >> j) & 1 or row[j] == np.inf:
                continue
            base = row[j]
            for k in range(n):
                if (mask >> k) & 1:
                    continue
                m2 = mask | (1 << k)
                value = base + cost[j + 1, k + 1]
                if value < dp[m2, k]:
                    dp[m2, k] = value
                    parent[m2, k] = j
    last_mask = full - 1
    end = int(np.argmin(dp[last_mask] + cost[1:, 0]))
    order, mask, j = [], last_mask, end
    while j != -1:
        order.append(j + 1)
        prev = int(parent[mask, j])
        mask ^= 1 << j
        j = prev
    return order[::-1]


def _best_swap(cost: np.ndarray, full: list[int]) -> tuple[float, int, int]:
    """The cheapest swap of two pages at least two places apart: (delta, i, j), positions in ``full``."""
    arr = np.asarray(full)
    n = len(full) - 2
    best = (np.inf, -1, -1)
    if n < 4:
        return best
    v, prev, nxt = arr[1:-1], arr[:-2], arr[2:]  # position k (1..n) -> page, before, after
    for i in range(n - 2):
        js = np.arange(i + 2, n)
        x, y = v[i], v[js]
        delta = (cost[prev[i], y] + cost[y, nxt[i]] + cost[prev[js], x] + cost[x, nxt[js]]
                 - cost[prev[i], x] - cost[x, nxt[i]] - cost[prev[js], y] - cost[y, nxt[js]])
        k = int(np.argmin(delta))
        if delta[k] < best[0]:
            best = (float(delta[k]), i + 1, int(js[k]) + 1)
    return best


def local_search(cost: np.ndarray, start: Sequence[int], max_block: int = 40, max_rounds: int = 200,
                 swaps: bool = False) -> list[int]:
    """Block moves (with optional reversal) from ``start`` while the path gets cheaper; with
    ``swaps``, also swaps of two pages anywhere (two moves that only pay off together)."""
    order = list(start)
    n = len(order)
    for _ in range(max_rounds):
        full = [0, *order, 0]
        # prefix sums of forward and reversed link costs along the current path
        fwd = np.zeros(n + 2)
        rev = np.zeros(n + 2)
        for k in range(1, n + 2):
            fwd[k] = fwd[k - 1] + cost[full[k - 1], full[k]]
            rev[k] = rev[k - 1] + cost[full[k], full[k - 1]]
        arr = np.asarray(full)
        xs, ys = arr[:-1], arr[1:]  # every link k: full[k] -> full[k+1]
        gaps = cost[xs, ys]
        best = (-1e-9, None)
        for i in range(1, n + 1):  # block = full[i..j]
            for j in range(i, min(n, i + max_block - 1) + 1):
                p, q = full[i - 1], full[j + 1]
                head, tail = full[i], full[j]
                removed = cost[p, head] + cost[tail, q]
                inner_f = fwd[j] - fwd[i]
                inner_r = rev[j] - rev[i]
                closed = cost[p, q]
                # reverse in place
                delta = (cost[p, tail] + cost[head, q] + inner_r) - (removed + inner_f)
                if j > i and delta < best[0]:
                    best = (delta, ("rev", i, j, None))
                # move the block between full[k] and full[k+1], k outside [i-1, j]
                base = closed - removed
                d_fwd = base + cost[xs, head] + cost[tail, ys] - gaps
                d_fwd[i - 1 : j + 1] = np.inf
                k = int(np.argmin(d_fwd))
                if d_fwd[k] < best[0]:
                    best = (float(d_fwd[k]), ("move", i, j, k, False))
                if j > i:
                    d_rev = base + cost[xs, tail] + cost[head, ys] - gaps + inner_r - inner_f
                    d_rev[i - 1 : j + 1] = np.inf
                    k = int(np.argmin(d_rev))
                    if d_rev[k] < best[0]:
                        best = (float(d_rev[k]), ("move", i, j, k, True))
        if swaps:
            delta, si, sj = _best_swap(cost, full)
            if delta < best[0]:
                best = (delta, ("swap", si, sj))
        if best[1] is None:
            break
        move = best[1]
        if move[0] == "swap":
            _, si, sj = move
            order[si - 1], order[sj - 1] = order[sj - 1], order[si - 1]
            continue
        block_idx = (move[1] - 1, move[2])  # slice into order
        block = order[block_idx[0]:block_idx[1]]
        if move[0] == "rev":
            order[block_idx[0]:block_idx[1]] = block[::-1]
            continue
        _, i, j, k, reverse = move
        rest = order[: i - 1] + order[j:]
        # k counted positions in full (0 = START); map to an index in rest
        insert_at = k if k < i - 1 else k - (j - i + 1)
        rest[insert_at:insert_at] = block[::-1] if reverse else block
        order = rest
    return order


def v3_costs(n: int, edge: dict[tuple[int, int], float], margin: float, reverse_share: float = 1.0) -> np.ndarray:
    cost = cost_matrix(n, edge)
    if margin:
        scan = np.zeros_like(cost, dtype=bool)
        for a in range(n + 1):
            scan[a, (a + 1) % (n + 1)] = True  # 0->1, 1->2, ..., n->0
        extra = np.full(cost.shape, float(margin))
        if reverse_share != 1.0:
            for a in range(2, n + 1):
                extra[a, a - 1] = margin * reverse_share  # a reversed run, read backwards
        cost = np.where(scan | ~np.isfinite(cost), cost, cost + extra)
    return cost


def _cover(cost: np.ndarray) -> list[int]:
    from scipy.optimize import linear_sum_assignment

    n = cost.shape[0] - 1
    big = np.where(np.isfinite(cost), cost, 1e9)
    rows, cols = linear_sum_assignment(big)
    succ = dict(zip(rows.tolist(), cols.tolist()))
    # the loop through START
    main, k, seen = [], succ[0], {0}
    while k != 0 and k not in seen:
        main.append(k)
        seen.add(k)
        k = succ[k]
    # other cycles -> chains, broken at their dearest link
    chains = []
    for start in range(1, n + 1):
        if start in seen:
            continue
        cycle, k = [], start
        while k not in seen:
            cycle.append(k)
            seen.add(k)
            k = succ[k]
        dearest = max(range(len(cycle)), key=lambda i: cost[cycle[i], cycle[(i + 1) % len(cycle)]])
        chains.append(cycle[dearest + 1:] + cycle[:dearest + 1])
    # cheapest insertion, chains taken in the scan order of their first page
    for chain in sorted(chains, key=lambda c: min(c)):
        full = [0, *main, 0]
        best, at = None, 0
        for i in range(len(full) - 1):
            x, y = full[i], full[i + 1]
            delta = cost[x, chain[0]] + cost[chain[-1], y] - cost[x, y]
            if best is None or delta < best:
                best, at = delta, i
        main = main[:at] + chain + main[at:]
    return main


def apply_anchors(cost: np.ndarray, anchors) -> np.ndarray:
    cost = cost.copy()
    for a, b in anchors:
        keep = cost[a, b]
        cost[a, :] = np.where(np.isfinite(cost[a, :]), cost[a, :] + ANCHOR_PENALTY, cost[a, :])
        cost[:, b] = np.where(np.isfinite(cost[:, b]), cost[:, b] + ANCHOR_PENALTY, cost[:, b])
        cost[a, b] = 1e-6 if np.isfinite(keep) else keep
    return cost


def decode_v3(n: int, edge: dict[tuple[int, int], float], margin: float, solver: str = "search",
              max_block: int = 40, anchors=(), reverse_share: float = 1.0, swaps: bool = False) -> list[int]:
    if n == 0:
        return []
    cost = v3_costs(n, edge, margin, reverse_share)
    begin = list(range(1, n + 1))
    if anchors:
        from .evidence import anchor_order

        cost = apply_anchors(cost, anchors)
        begin = anchor_order(n, anchors)
    if n <= EXACT_MAX:
        return held_karp(cost)
    searched = local_search(cost, begin, max_block=max_block, swaps=swaps) if solver in ("search", "best") else None
    covered = None
    if solver in ("cover", "best"):
        start = _cover(cost)
        polished = local_search(cost, start, max_block=max_block, swaps=swaps)
        covered = polished if path_cost(polished, cost) <= path_cost(start, cost) else start
    if searched is None:
        return covered
    if covered is None:
        return searched
    return covered if path_cost(covered, cost) < path_cost(searched, cost) else searched
