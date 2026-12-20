"""Knowledge base search (the "R" in RAG).

Each "## heading" in knowledge/*.md is one passage. Passages are ranked with BM25, which needs
no extra service and no embedding fees and works well up to a few hundred passages. For a bigger
knowledge base, replace `search` with a vector store; nothing else has to change.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

STOP = set("a an and are at be can do does for from have how i if in is it me my of on or our "
           "so that the there to we what when which will with you your much any get "
           "dentist dental clinic".split())
# words customers use -> words the knowledge base uses
SYNONYMS = {
    "cost": "price", "fee": "price", "expensive": "price", "charge": "price", "cheap": "price",
    "kid": "child", "children": "child", "son": "child", "daughter": "child",
    "park": "parking", "garage": "parking", "car": "parking",
    "reschedule": "cancel", "cancellation": "cancel", "move": "cancel",
    "scared": "nervous", "afraid": "nervous", "anxious": "nervous", "anxiety": "nervous",
    "fear": "nervous", "pain": "emergency", "hurt": "emergency", "urgent": "emergency",
    "broken": "emergency", "emergencie": "emergency",
    "financing": "payment", "installment": "payment", "pay": "payment",
    "insured": "insurance", "uninsured": "insurance", "invisalign": "aligner",
    "open": "hour", "opening": "hour", "close": "hour", "senior": "discount",
    "military": "discount", "veteran": "discount", "bleach": "whitening",
    "wheelchair": "accessibility", "disabled": "accessibility",
    "spanish": "language", "speak": "language",
}


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us")):
            w = w[:-1]
        out.append(SYNONYMS.get(w, w))
    return out


@dataclass(frozen=True)
class Passage:
    title: str
    text: str
    source: str


class KnowledgeBase:
    K1, B = 1.4, 0.6

    def __init__(self, passages: list[Passage]):
        if not passages:
            raise ValueError("the knowledge base is empty")
        self.passages = passages
        # the heading counts three times: it says what the passage is about
        self._docs = [Counter(tokens(p.title) * 3 + tokens(p.text)) for p in passages]
        self._len = [sum(d.values()) for d in self._docs]
        self._avg = sum(self._len) / len(self._len)
        self._df = Counter(w for d in self._docs for w in d)

    @classmethod
    def load(cls, folder: Path) -> "KnowledgeBase":
        passages = []
        for file in sorted(Path(folder).glob("*.md")):
            for part in re.split(r"^## ", file.read_text("utf-8"), flags=re.M)[1:]:
                title, _, text = part.partition("\n")
                if text.strip():
                    passages.append(Passage(title.strip(), text.strip(), file.name))
        return cls(passages)

    def search(self, query: str, limit: int = 3,
               min_score: float = 1.5) -> list[tuple[float, Passage]]:
        """Best passages with their scores; an empty list means "we don't know"."""
        n, scored = len(self._docs), []
        for i, doc in enumerate(self._docs):
            score = 0.0
            for w in set(tokens(query)):
                if tf := doc.get(w):
                    idf = math.log(1 + (n - self._df[w] + 0.5) / (self._df[w] + 0.5))
                    norm = self.K1 * (1 - self.B + self.B * self._len[i] / self._avg)
                    score += idf * tf * (self.K1 + 1) / (tf + norm)
            if score >= min_score:
                scored.append((round(score, 2), self.passages[i]))
        scored.sort(key=lambda s: -s[0])
        return scored[:limit]
