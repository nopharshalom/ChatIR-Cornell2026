"""PlugIR retrieval-context extraction (paper Alg. 1 / `get_related_captions`).

Take the top-n candidates for the current query (n shrinks linearly with the round),
cluster their image embeddings with cosine k-means, and from each cluster keep the
caption whose caption-to-candidates similarity distribution has the lowest entropy.
"""
from __future__ import annotations

import numpy as np
import torch

from ..retrieval import SearchTool
from .state import DialogState


def spherical_kmeans(x: torch.Tensor, k: int, iters: int = 100, seed: int = 0, tol: float = 1e-4) -> torch.Tensor:
    """Cosine k-means. Stand-in for fast_pytorch_kmeans.KMeans(mode='cosine') used by PlugIR."""
    x = torch.nn.functional.normalize(x.float(), dim=-1)
    k = min(k, x.shape[0])
    g = torch.Generator(device="cpu").manual_seed(seed)
    centers = x[torch.randperm(x.shape[0], generator=g)[:k].to(x.device)].clone()
    labels = torch.zeros(x.shape[0], dtype=torch.long, device=x.device)
    for _ in range(iters):
        labels = (x @ centers.T).argmax(dim=1)
        new = torch.zeros_like(centers).index_add_(0, labels, x)
        empty = new.norm(dim=1) == 0
        new[empty] = centers[empty]
        new = torch.nn.functional.normalize(new, dim=-1)
        shift = (new - centers).norm(dim=1).max()
        centers = new
        if shift < tol:
            break
    return labels


def candidate_set_size(thres_low: int, round_: int) -> int:
    """PlugIR: int(thres_low - (round-1) * thres_low/10) -> 500, 450, ..., 50."""
    return max(1, int(thres_low - (round_ - 1) * (thres_low / 10.0)))


def select_representatives(img: torch.Tensor, cap: torch.Tensor | None, n_clusters: int, seed: int = 0,
                           representative: str = "entropy") -> list[int]:
    """Positions (into the rank-ordered candidate list) of one representative per cluster.

    entropy: PlugIR - the image whose caption's similarity distribution over the candidates
             has the lowest entropy (search rank plays no part).
    rank:    the best-ranked image of each cluster (candidates arrive sorted by rank).
    """
    if representative == "entropy":
        p = torch.softmax(cap @ img.T, dim=1)
        entropy = -(p * p.clamp_min(1e-12).log()).sum(dim=1)
        order = torch.argsort(entropy)  # lowest entropy first
    elif representative == "rank":
        order = torch.arange(img.shape[0], device=img.device)
    else:
        raise ValueError(representative)
    labels = spherical_kmeans(img, n_clusters, seed=seed)
    labels_sorted = labels[order]
    picks: list[int] = []
    for c in range(n_clusters):
        hit = (labels_sorted == c).nonzero()
        if len(hit):
            picks.append(int(order[hit.min()]))
    return picks


def mmr_representatives(pool: torch.Tensor, image_emb: torch.Tensor, count: int = 10,
                        weight: float = 0.85) -> list[int]:
    """AgentIR's representatives: maximal marginal relevance over the current pool.

    Port of `history_mmr` in the archived experiment pipeline (run_dialogues.py, arm
    s3_current_mmr): relevance is 1/(60 + current rank), min-max normalised over the pool;
    each pick maximises weight*relevance - (1-weight)*max cosine to the images already
    picked; ties go to the lowest corpus index. `pool` is best-ranked first. Returns corpus
    indices in pick order.
    """
    ranks = torch.arange(1, pool.numel() + 1, dtype=torch.float64)
    order = torch.argsort(pool)  # corpus ids ascending, as the original iterates them
    ids = pool[order]
    relevance = (1.0 / (60.0 + ranks[order.cpu()])).numpy()
    spread = float(np.ptp(relevance))
    relevance = (relevance - relevance.min()) / spread if spread > 1e-12 else np.zeros(len(ids))
    feats = image_emb[ids].float()
    similarity = (feats @ feats.T).clamp(-1, 1).cpu().numpy()
    available = np.ones(len(ids), dtype=bool)
    chosen: list[int] = []
    for _ in range(min(count, len(ids))):
        score = relevance.copy()
        if chosen:
            score = weight * relevance - (1 - weight) * similarity[:, chosen].max(axis=1)
        score[~available] = -np.inf
        pos = int(score.argmax())
        available[pos] = False
        chosen.append(pos)
    return [int(ids[i]) for i in chosen]


def candidate_pool(state: DialogState, sims: torch.Tensor, thres_low: int, pool_schedule: str,
                   cum_per_round: int = 200, cum_keep: int = 100) -> torch.Tensor:
    """Corpus indices the questioner's clusters are built from, best-ranked first."""
    N = sims.numel()
    if pool_schedule == "cumulative":
        new = torch.topk(sims, min(cum_per_round, N)).indices.tolist()
        pool = state.memory.setdefault("pool", [])
        seen = set(pool)
        pool.extend(i for i in new if i not in seen)
        cand = torch.tensor(pool, device=sims.device, dtype=torch.long)
        order = torch.argsort(sims[cand], descending=True)[: min(cum_keep, len(pool))]
        return cand[order]
    n = thres_low if pool_schedule == "fixed" else candidate_set_size(thres_low, state.round)
    return torch.topk(sims, min(n, N)).indices  # descending (PlugIR sorts ascending; order is irrelevant)


def related_captions(state: DialogState, search: SearchTool, thres_low: int = 500,
                     n_clusters: int = 10, seed: int = 0, representative: str = "entropy",
                     pool_schedule: str = "shrink", cum_per_round: int = 200,
                     cum_keep: int = 100, mmr_weight: float = 0.85,
                     mmr_count: int = 10) -> tuple[list[str], torch.Tensor]:
    """Returns (representative captions, candidate-pool indices)."""
    idx = search.index
    if idx.caption_emb is None:
        raise ValueError("index has no caption embeddings; rebuild it with `agentir build-index`")
    sims = search.similarity([state.query], purpose="context")[0]
    topk = candidate_pool(state, sims, thres_low, pool_schedule, cum_per_round, cum_keep)
    if representative == "mmr":
        chosen = mmr_representatives(topk, idx.image_emb, mmr_count, mmr_weight)
    else:
        picks = select_representatives(idx.image_emb[topk], idx.caption_emb[topk], n_clusters, seed, representative)
        chosen = [int(topk[i]) for i in picks]
    state.scratch["pool_size"] = int(topk.numel())
    if state.oracle_index is not None:
        # Synthetic upper bound: make sure the target's caption is among the shown captions.
        # It replaces one representative at a seeded random slot, so the list length and
        # position statistics match the honest run.
        t = int(state.oracle_index)
        state.scratch["oracle_already_shown"] = t in chosen
        if t not in chosen:
            g = torch.Generator().manual_seed(seed)
            slot = int(torch.randint(len(chosen) or 1, (1,), generator=g)) if chosen else 0
            if chosen:
                chosen[slot] = t
            else:
                chosen = [t]
    state.scratch["context_indices"] = chosen
    return [idx.captions[i] for i in chosen], topk


def format_candidates(caps: list[str]) -> str:
    return "".join(f"{i}. {c}\n" for i, c in enumerate(caps))
