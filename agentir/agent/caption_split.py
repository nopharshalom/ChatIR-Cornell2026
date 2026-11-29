"""AgentIR's question selector: pick the question whose answers split the candidates.

Port of `scripts/run_caption_split_selector.py` (arm `pixel_enriched_captions`), the
"MMR 0.85 + enriched caption selector" method. PlugIR still generates the five candidate
questions and computes its min-KL choice; this ranker then, for every distinct question:

1. asks the LLM to group the questioner's candidate captions by the answer each caption
   explicitly supports (optionally after enriching each caption with one sentence a VLM
   writes from that candidate's own photo);
2. keeps answer groups with at least two captions, and needs at least two such groups;
3. scores `coverage * max(0, 2*transfer - 1)`: coverage is the fraction of caption pairs
   the groups separate, transfer is how consistently adding each answer to the query moves
   the retriever toward that group's photos and away from the other groups' photos.

The best-scoring question wins; ties (including all-zero) keep PlugIR's choice.
Prompts and scoring are copied verbatim from the experiment scripts so results match.
"""
from __future__ import annotations

import json
import re
import threading
from collections import Counter
from itertools import combinations
from typing import Callable, Optional

from ..config import RankerConfig
from ..llm import user_message_with_image
from ..retrieval import SearchTool
from .rankers import PlugIRKLRanker
from .state import DialogState, QuestionDecision

# scripts/run_caption_split_selector.py: PROMPT
SPLIT_PROMPT = """Read the candidate captions independently. For the given question, group candidates
by explicitly supported answers. Return only a JSON object mapping short, distinct answer
labels to arrays of 1-based caption numbers. Merge synonyms. Use the same referent throughout.
Omit missing, ambiguous or conflicting answers. Absence of a mention is never a negative.
For example {"green":[1,3],"black":[2,4]}. Return {} for an inapplicable, already answered
or repeated question in the user dialogue, or if there are no supported distinctions."""

# scripts/run_candidate_caption_enrichment.py: PROMPTS['pixels']
ENRICH_PROMPT = ('Inspect the photograph. Complement its caption with one short factual sentence '
                 'of up to 25 words about clearly visible, specific details useful for distinguishing '
                 'similar photographs. Prefer details missing from the caption. Do not speculate. '
                 'Return only the sentence.')
ENRICH_SEED = 5787000  # + corpus index, as in the experiment

_WORD = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)*")
_EMPTY_LABELS = {'', 'unknown', 'unclear', 'unsure', 'other', 'not mentioned', 'n a'}


# ----------------------------------------------------------------- scripts/enrichment_evidence.py
def norm(s: str) -> str:
    return ' '.join(_WORD.findall(s.casefold().replace('’', "'")))


def json_value(raw):
    try:
        return json.loads(re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', raw.strip(), flags=re.I))
    except (TypeError, ValueError):
        return None


def transfer_score(labels, shifts):
    """For each pair of answer groups, adding answer A should favour A's photos over B's,
    and vice versa. Uses within-photo score changes, so baseline relevance cancels."""
    groups = {v: [i for i, x in enumerate(labels) if x == v]
              for v, n in Counter(labels).items() if v and n >= 2}
    rates = []
    for a, b in combinations(groups, 2):
        for good, bad in ((a, b), (b, a)):
            s = shifts[good]
            pairs = [(s[i], s[j]) for i in groups[good] for j in groups[bad]]
            rates.append(sum((x > y) + 0.5 * (x == y) for x, y in pairs) / len(pairs))
    return sum(rates) / len(rates) if rates else None


# ----------------------------------------------------------------- scripts/run_caption_split_selector.py
def labels_from(raw, count: int) -> list[Optional[str]]:
    """Caption-number -> answer label, or all None if the reply is malformed or overlaps."""
    obj = json_value(raw)
    labels: list[Optional[str]] = [None] * count
    if not isinstance(obj, dict):
        return labels
    for answer, indices in obj.items():
        label = norm(answer)
        if label in _EMPTY_LABELS:
            continue
        if len(label.split()) > 10 or not isinstance(indices, list):
            return [None] * count
        for index in indices:
            if type(index) is not int or not 1 <= index <= count or labels[index - 1] is not None:
                return [None] * count
            labels[index - 1] = label
    return labels


def split_score(labels: list[Optional[str]], shifts: dict[str, list[float]]) -> dict:
    groups = {label: n for label, n in Counter(labels).items() if label and n >= 2}
    if len(groups) < 2:
        return {"score": 0.0}
    transfer = transfer_score(labels, shifts)
    separated = sum(a * b for a, b in combinations(groups.values(), 2))
    coverage = 2 * separated / (len(labels) * (len(labels) - 1))
    return {"coverage": coverage, "transfer": transfer, "score": coverage * max(0, 2 * transfer - 1)}


class CaptionSplitRanker:
    def __init__(self, cfg: RankerConfig, image_path: Optional[Callable[[str], Optional[str]]] = None):
        self.cfg = cfg
        self.ordinary = PlugIRKLRanker(cfg)
        self.image_path = image_path  # corpus path -> local file (for the pixel enrichment)
        self._enriched: dict[int, str] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- enrichment
    def enrich(self, llm, search: SearchTool, i: int) -> str:
        """Caption + one VLM sentence about the candidate's own photo (cached per image)."""
        caption = search.index.captions[i]
        with self._lock:
            if i in self._enriched:
                return self._enriched[i]
        path = self.image_path(search.index.paths[i]) if self.image_path else None
        if path is None:
            return caption  # photo unavailable: fall back to the plain caption
        msgs = [{"role": "system", "content": ENRICH_PROMPT}, user_message_with_image(caption, path)]
        extra = ' '.join(llm.complete(msgs, temperature=0.0, max_tokens=self.cfg.enrich_max_tokens,
                                      tag="enrich", seed_offset=ENRICH_SEED + i).split())
        enriched = f"{caption} {extra}" if extra else caption
        with self._lock:
            self._enriched[i] = enriched
        return enriched

    # ---------------------------------------------------------------- selection
    def assess(self, state: DialogState, llm, search: SearchTool, question: str,
               captions: list[str], ids: list[int], prior) -> dict:
        payload = dict(dialogue=state.dialog_list(), question=question,
                       captions={str(j): c for j, c in enumerate(captions, 1)})
        raw = llm.complete([{"role": "system", "content": SPLIT_PROMPT},
                            {"role": "user", "content": json.dumps(payload)}],
                           temperature=0.0, max_tokens=self.cfg.split_max_tokens, tag="split")
        labels = labels_from(raw, len(captions))
        record = {"question": question, "labels": labels, "response": raw, "score": 0.0}
        answers = [a for a, n in Counter(labels).items() if a and n >= 2]
        if len(answers) < 2:
            return record
        sims = search.similarity([f"{state.query} {question} {a}" for a in answers], purpose="rank")
        shifts = {a: (sims[k, ids] - prior).cpu().tolist() for k, a in enumerate(answers)}
        record.update(split_score(labels, shifts))
        return record

    def select(self, state: DialogState, candidates: list[str], llm, search: SearchTool) -> QuestionDecision:
        base = self.ordinary.select(state, candidates, llm, search)
        ids = list(state.scratch.get("context_indices") or [])
        if len(ids) < 2:
            return base
        captions = [search.index.captions[i] for i in ids]
        if self.cfg.split_captions == "pixels":
            captions = [self.enrich(llm, search, i) for i in ids]
        prior = search.similarity([state.query], purpose="rank")[0, ids]
        assessments = [self.assess(state, llm, search, q, captions, ids, prior)
                       for q in dict.fromkeys(candidates)]
        best = max(a["score"] for a in assessments)
        options = [a["question"] for a in assessments if a["score"] == best]
        choice = base.question if base.question in options else options[0]
        by_q = {a["question"]: a["score"] for a in assessments}
        debug = dict(base.debug, criterion="caption_split", ordinary_choice=base.question,
                     kl=base.scores, assessments=assessments, split_captions=captions)
        return QuestionDecision(choice, candidates, [by_q[q] for q in candidates], debug)
