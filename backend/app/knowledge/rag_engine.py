"""向量 RAG 引擎（自包含 · 纯标准库 · 离线可跑）。

把"一堆文档 → 切块 → 向量化 → 语义检索 → 组装上下文"做成可复用底层件。
- 默认 mock 模式：纯标准库 TF-IDF + 余弦相似度，零依赖、可断网跑。
- 可选 embedding 模式：配置 EMBED_API_KEY(+EMBED_BASE_URL/EMBED_MODEL) 后，
  改用 OpenAI 兼容 embedding 接口；失败自动回退 TF-IDF。

运行：python rag_engine.py ["你的问题"]
"""
from __future__ import annotations

import math
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

# 英文按词，中文按 2-gram（无需 jieba 等第三方分词库）。
_WORD = re.compile(r"[a-zA-Z0-9]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    text = (text or "").lower()
    tokens = _WORD.findall(text)
    cjk = _CJK.findall(text)
    tokens += ["".join(pair) for pair in zip(cjk, cjk[1:])]   # 相邻 2-gram
    tokens += cjk                                              # 单字兜底
    return tokens


def chunk_text(text: str, size: int = 120, overlap: int = 20) -> list[str]:
    """按长度滑窗 + 重叠切块，尽量在标点/换行处断开，避免切碎句子。"""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("。"), window.rfind("."), window.rfind("！"),
                      window.rfind("？"), window.rfind("\n"), window.rfind("；"))
            if cut > size * 0.5:
                end = start + cut + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(0, end - overlap)
    return [c for c in chunks if c]


@dataclass
class Chunk:
    doc_id: str
    text: str
    vec: dict[str, float] = field(default_factory=dict)   # TF-IDF 稀疏向量
    emb: Optional[list[float]] = None                     # 可选稠密向量


def cosine_sparse(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    keys = a.keys() & b.keys()
    dot = sum(a[k] * b[k] for k in keys)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def cosine_dense(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def embed(texts: list[str]) -> Optional[list[list[float]]]:
    """可选 embedding（OpenAI 兼容）；无 key / 无库 / 失败 → None 回退 TF-IDF。"""
    key = os.getenv("EMBED_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    try:
        from openai import OpenAI  # type: ignore
    except Exception:
        return None
    try:
        client = OpenAI(api_key=key, base_url=os.getenv("EMBED_BASE_URL", "https://api.openai.com/v1"))
        model = os.getenv("EMBED_MODEL", "text-embedding-3-small")
        resp = client.embeddings.create(model=model, input=texts)
        return [d.embedding for d in resp.data]
    except Exception:
        return None


class RagEngine:
    """最小可用 RAG：add → build(TF-IDF 或 embedding) → retrieve → build_context。"""

    def __init__(self, chunk_size: int = 120, overlap: int = 20, use_embedding: bool = True):
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.use_embedding = use_embedding
        self.chunks: list[Chunk] = []
        self._idf: dict[str, float] = {}
        self._mode = "tfidf"

    def add(self, doc_id: str, text: str) -> None:
        for piece in chunk_text(text, self.chunk_size, self.overlap):
            self.chunks.append(Chunk(doc_id=doc_id, text=piece))

    def build(self) -> str:
        """构建索引：优先 embedding，回退 TF-IDF。返回所用模式。"""
        texts = [c.text for c in self.chunks]
        embs = embed(texts) if self.use_embedding else None
        if embs and len(embs) == len(self.chunks):
            for c, e in zip(self.chunks, embs):
                c.emb = e
            self._mode = "embedding"
            return self._mode
        df: Counter = Counter()
        tokenized = []
        for c in self.chunks:
            toks = tokenize(c.text)
            tokenized.append(toks)
            for t in set(toks):
                df[t] += 1
        n = max(1, len(self.chunks))
        self._idf = {t: math.log((1 + n) / (1 + d)) + 1 for t, d in df.items()}
        for c, toks in zip(self.chunks, tokenized):
            tf = Counter(toks)
            total = max(1, len(toks))
            c.vec = {t: (cnt / total) * self._idf.get(t, 0.0) for t, cnt in tf.items()}
        self._mode = "tfidf"
        return self._mode

    def _query_vec(self, query: str):
        if self._mode == "embedding":
            e = embed([query])
            return e[0] if e else None
        toks = tokenize(query)
        tf = Counter(toks)
        total = max(1, len(toks))
        return {t: (cnt / total) * self._idf.get(t, 0.0) for t, cnt in tf.items()}

    def retrieve(self, query: str, k: int = 3) -> list[tuple[float, Chunk]]:
        qv = self._query_vec(query)
        scored = []
        for c in self.chunks:
            if self._mode == "embedding" and qv and c.emb:
                s = cosine_dense(qv, c.emb)
            else:
                s = cosine_sparse(qv or {}, c.vec)
            scored.append((s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:k]

    def build_context(self, query: str, k: int = 3) -> str:
        hits = self.retrieve(query, k)
        return "\n\n".join(f"[来源 {c.doc_id}] {c.text}" for s, c in hits if s > 0)


def render(query: str, hits: list[tuple[float, Chunk]], mode: str) -> str:
    lines = [
        "# 向量 RAG 检索报告",
        f"\n- 查询：{query}",
        f"- 向量模式：**{mode}**",
        f"- 命中块数：{len(hits)}\n",
        "## Top-K 命中",
        "| 排名 | 相似度 | 来源 | 片段 |",
        "|---|---|---|---|",
    ]
    for i, (s, c) in enumerate(hits, 1):
        snippet = c.text[:40].replace("|", "｜").replace("\n", " ")
        lines.append(f"| {i} | {s:.3f} | {c.doc_id} | {snippet}… |")
    return "\n".join(lines)


DEMO_DOCS = {
    "滑模控制": "滑模控制是一种强鲁棒非线性控制方法，通过设计滑模面把误差强行拉到面上并锁住，"
                "对外部扰动和模型参数失配有很强的抑制能力，代价是控制量抖振，常用边界层缓解。",
    "RAG": "检索增强生成 RAG 先把知识库切块并向量化，查询时检索最相关的片段拼进提示词，"
           "让大模型基于真实资料回答，显著降低幻觉，是企业知识库问答的标准做法。",
    "PID": "PID 控制由比例、积分、微分三项组成，结构简单、易整定，是工业界使用最广的线性控制器，"
           "但面对强非线性和大干扰时鲁棒性不如滑模等高级控制。",
}


def _demo(query: str) -> None:
    eng = RagEngine()
    for did, txt in DEMO_DOCS.items():
        eng.add(did, txt)
    mode = eng.build()
    hits = eng.retrieve(query, k=3)
    print(render(query, hits, mode))
    print("\n## 组装给 LLM 的上下文\n")
    print(eng.build_context(query, k=2) or "（无相关内容）")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 控制台中文兜底
    except Exception:
        pass
    q = sys.argv[1] if len(sys.argv) > 1 else "什么方法能抑制扰动？"
    _demo(q)
