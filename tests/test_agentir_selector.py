"""AgentIR's MMR 0.85 representatives and enriched-caption split selector (ports of
scripts/run_caption_split_selector.py and the archived s3_current_mmr pipeline)."""
import json

import numpy as np
import pytest
import torch

from agentir.agent import Agent
from agentir.agent.caption_split import (CaptionSplitRanker, labels_from, split_score,
                                         transfer_score)
from agentir.agent.context import mmr_representatives
from agentir.agent.state import DialogState, Turn
from agentir.config import RankerConfig, load_config
from agentir.retrieval import Retriever, SearchTool
from agentir.smoke import MockLLM, build_fake_world


def reference_history_mmr(pool, fused_ranks, embeddings, count=10, weight=.7):
    """Verbatim from experiments/2026-11-plugir/plugir-overnight-hits10-200/source/run_dialogues.py."""
    ids = np.asarray(sorted(pool.tolist()), dtype=int)
    relevance = 1 / (60 + fused_ranks[ids.tolist()].cpu().numpy().astype(float))
    spread = np.ptp(relevance)
    relevance = (relevance - relevance.min()) / spread if spread > 1e-12 else np.zeros(len(ids))
    features = embeddings[ids.tolist()].float()
    similarity = (features @ features.T).clamp(-1, 1).cpu().numpy()
    available = np.ones(len(ids), dtype=bool)
    chosen = []
    for _ in range(min(count, len(ids))):
        score = relevance.copy()
        if chosen:
            score = weight * relevance - (1 - weight) * similarity[:, chosen].max(axis=1)
        score[~available] = -np.inf
        pos = int(score.argmax())
        available[pos] = False
        chosen.append(pos)
    return ids[chosen].tolist()


@pytest.mark.parametrize("seed,n", [(0, 500), (1, 450), (2, 50), (3, 7)])
def test_mmr_matches_experiment_pipeline(seed, n):
    g = torch.Generator().manual_seed(seed)
    emb = torch.nn.functional.normalize(torch.randn(2000, 64, generator=g), dim=-1)
    q = torch.nn.functional.normalize(torch.randn(64, generator=g), dim=-1)
    scores = emb @ q
    order = scores.argsort().flip(0)  # as run_dialogue builds current_order
    ranks = torch.empty_like(order)
    ranks[order] = torch.arange(1, len(order) + 1)
    pool = order[:n]
    want = reference_history_mmr(pool, ranks, emb, count=10, weight=.85)
    assert mmr_representatives(pool, emb, count=10, weight=.85) == want


def test_labels_from_follows_the_selector_rules():
    assert labels_from('{"green":[1,3],"black":[2,4]}', 4) == ["green", "black", "green", "black"]
    assert labels_from('```json\n{"Green":[1],"unknown":[2]}\n```', 3) == ["green", None, None]
    assert labels_from('{"a":[1],"b":[1]}', 2) == [None, None]  # overlapping caption -> reject all
    assert labels_from('{"a":[5]}', 2) == [None, None]  # out of range
    assert labels_from("not json", 2) == [None, None]


def test_split_score_needs_two_replicated_groups():
    assert split_score(["red", "red", "blue", None], {})["score"] == 0.0
    labels = ["red", "red", "blue", "blue"]
    agree = {"red": [1, 1, 0, 0], "blue": [0, 0, 1, 1]}
    s = split_score(labels, agree)
    assert s["coverage"] == pytest.approx(4 / 6) and s["transfer"] == 1.0 and s["score"] == pytest.approx(4 / 6)
    backwards = {"red": [0, 0, 1, 1], "blue": [1, 1, 0, 0]}
    assert transfer_score(labels, backwards) == 0.0 and split_score(labels, backwards)["score"] == 0.0


class SplitLLM(MockLLM):
    """MockLLM, plus: split requests group captions by the colour each mentions, but only
    for colour questions; enrichment returns a fixed sentence."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def chat(self, messages, n=1, tag="chat", **kw):
        if tag == "enrich":
            self.seen.append("enrich")
            return ["Extra visible detail."] * n
        if tag == "split":
            payload = json.loads(messages[-1]["content"])
            self.seen.append(payload["question"])
            if "color" not in payload["question"]:
                return ["{}"] * n
            groups = {}
            for k, cap in payload["captions"].items():
                colour = next((c for c in ("red", "blue", "green", "white", "black", "yellow") if c in cap), None)
                if colour:
                    groups.setdefault(colour, []).append(int(k))
            return [json.dumps(groups)] * n
        return super().chat(messages, n=n, tag=tag, **kw)


@pytest.fixture(scope="module")
def world():
    enc, index, queries, lookup = build_fake_world(n_images=600, n_queries=10)
    # Give the fake captions colours so the split selector has something to separate.
    index.captions = [f"a {a['color']} {a['obj']} in a {a['place']}" for a in (lookup[p] for p in index.paths)]
    return Retriever(enc, index), queries


def test_selector_picks_the_question_that_splits_candidates(world):
    retriever, queries = world
    search = SearchTool(retriever)
    st = DialogState(caption="a dog in a park")
    st.scratch["context_indices"] = search.search(st.query, k=10)[0].tolist()
    llm = SplitLLM()
    ranker = CaptionSplitRanker(RankerConfig(kind="caption_split", thres_low=200), image_path=lambda p: None)
    cands = ["where is the dog?", "what color is the dog?", "where is the dog?"]
    d = ranker.select(st, cands, llm, search)
    assert d.debug["criterion"] == "caption_split" and d.debug["ordinary_choice"] in cands
    assert len(d.scores) == len(cands)
    split = {a["question"]: a["score"] for a in d.debug["assessments"]}
    assert set(split) == {"where is the dog?", "what color is the dog?"}  # duplicates assessed once
    if split["what color is the dog?"] > 0:
        assert d.question == "what color is the dog?"
    else:  # nothing separable: PlugIR's choice stands
        assert d.question == d.debug["ordinary_choice"]
    assert "enrich" not in llm.seen  # no photo available -> plain captions, no VLM call


def test_ties_keep_plugir_choice(world):
    retriever, _ = world
    search = SearchTool(retriever)
    st = DialogState(caption="a cat on a street", turns=[Turn("is it day?", "yes")])
    st.scratch["context_indices"] = search.search(st.query, k=10)[0].tolist()
    ranker = CaptionSplitRanker(RankerConfig(kind="caption_split", thres_low=200))
    d = ranker.select(st, ["where is the cat?", "is it outside?"], MockLLM(), search)
    assert all(a["score"] == 0.0 for a in d.debug["assessments"])
    assert d.question == d.debug["ordinary_choice"]


def test_enrichment_uses_the_candidate_photo_once(world, tmp_path):
    retriever, _ = world
    search = SearchTool(retriever)
    photo = tmp_path / "photo.png"
    from PIL import Image
    Image.new("RGB", (8, 8), "red").save(photo)
    llm = SplitLLM()
    ranker = CaptionSplitRanker(RankerConfig(kind="caption_split", thres_low=200), image_path=lambda p: str(photo))
    first = ranker.enrich(llm, search, 3)
    assert first == f"{retriever.index.captions[3]} Extra visible detail."
    assert ranker.enrich(llm, search, 3) == first and llm.seen.count("enrich") == 1  # cached


def test_agentir_config_runs_full_rounds(world):
    retriever, queries = world
    cfg = load_config(["configs/base.yaml", "configs/experiments/agentir_mmr85_split.yaml"],
                      ["agent.generator.thres_low=200", "agent.ranker.thres_low=200"])
    assert cfg.agent.generator.representative == "mmr" and cfg.agent.ranker.kind == "caption_split"
    agent = Agent(cfg.agent, SplitLLM(), SearchTool(retriever), seed=cfg.seed)
    st = agent.start(queries[0]["dialog"][0])
    for _ in range(3):
        d = agent.ask(st)
        assert len(d.debug["context_indices"]) == 10 and len(set(d.debug["context_indices"])) == 10
        assert d.question in d.candidates
        agent.observe(st, d.question, "red")
    assert len(st.turns) == 3 and st.query != st.caption
