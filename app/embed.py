"""埋め込み（意味検索）。provider は PROVIDERS に追加すれば増やせる。"""
from __future__ import annotations

import re
import sys
import time
import zlib
from array import array
from pathlib import Path

from .config import expand

_CACHE: dict = {}


class HashNgram:
    """依存なしの簡易ベクトル（文字 3-gram のハッシュ）。テスト・退避用。意味検索ではない。"""

    dim = 256

    def __init__(self, ecfg, cfg=None):
        pass

    def encode(self, texts, kind="passage"):
        out = []
        for t in texts:
            s = re.sub(r"\s+", " ", (t or "").lower())[:2000]
            v = [0.0] * self.dim
            for i in range(max(1, len(s) - 2)):
                h = zlib.crc32(s[i : i + 3].encode("utf-8"))
                v[h % self.dim] += 1.0 if (h >> 16) & 1 else -1.0
            n = sum(x * x for x in v) ** 0.5 or 1.0
            out.append(array("f", [x / n for x in v]))
        return out


class OnnxMeanPool:
    """ONNX + tokenizer.json の平均プーリング型（multilingual-e5 / bge など）。"""

    MODEL_NAMES = ["model.onnx", "model_quantized.onnx", "model_int8.onnx",
                   "onnx/model.onnx", "onnx/model_quantized.onnx", "onnx/model_int8.onnx"]

    def __init__(self, ecfg, cfg=None):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        d = Path(expand(ecfg["model_dir"]))
        model = next((d / n for n in self.MODEL_NAMES if (d / n).is_file()), None)
        if model is None:
            found = sorted(d.rglob("*.onnx"))
            model = found[0] if found else None
        if model is None:
            raise FileNotFoundError(f"ONNX モデルが見つかりません: {d}")
        tok = d / "tokenizer.json"
        if not tok.is_file():
            raise FileNotFoundError(f"tokenizer.json が見つかりません: {d}")
        self.tok = Tokenizer.from_file(str(tok))
        self.tok.enable_truncation(max_length=512)
        pad_id = self.tok.token_to_id("<pad>")
        if pad_id is not None:
            self.tok.enable_padding(pad_id=pad_id, pad_token="<pad>")
        else:
            self.tok.enable_padding(pad_id=0, pad_token="[PAD]")
        so = ort.SessionOptions()
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(str(model), so, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.qp = ecfg.get("query_prefix", "")
        self.pp = ecfg.get("passage_prefix", "")
        self.dim = None

    def encode(self, texts, kind="passage"):
        np = self.np
        prefix = self.qp if kind == "query" else self.pp
        out = []
        for i in range(0, len(texts), 16):
            batch = [prefix + (t or "")[:1500] for t in texts[i : i + 16]]
            encs = self.tok.encode_batch(batch)
            ids = np.array([e.ids for e in encs], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            hid = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
            m = mask[..., None].astype(np.float32)
            pooled = (hid * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            pooled = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
            for row in pooled:
                out.append(array("f", row.astype(np.float32).tolist()))
        if out:
            self.dim = len(out[0])
        return out


class SentenceTransformers:
    def __init__(self, ecfg, cfg=None):
        from sentence_transformers import SentenceTransformer

        self.m = SentenceTransformer(ecfg["model_name"])
        self.qp = ecfg.get("query_prefix", "")
        self.pp = ecfg.get("passage_prefix", "")
        self.dim = None

    def encode(self, texts, kind="passage"):
        prefix = self.qp if kind == "query" else self.pp
        vecs = self.m.encode([prefix + (t or "")[:1500] for t in texts], normalize_embeddings=True)
        out = [array("f", [float(x) for x in v]) for v in vecs]
        if out:
            self.dim = len(out[0])
        return out


# 新しい種類のモデルを使うときは、ここに 1 つ追加する
PROVIDERS = {
    "onnx_meanpool": OnnxMeanPool,
    "sentence_transformers": SentenceTransformers,
    "hash_ngram": HashNgram,
}


def get_provider(cfg, quiet: bool = False):
    e = cfg["embedding"]
    if not e.get("enabled"):
        return None
    key = (e.get("provider"), e.get("model_id"), str(e.get("model_dir")))
    if key in _CACHE:
        return _CACHE[key]
    prov = None
    cls = PROVIDERS.get(e.get("provider"))
    if cls is None:
        if not quiet:
            print(f"未対応の embedding provider: {e.get('provider')}", file=sys.stderr)
    else:
        try:
            prov = cls(e, cfg)
        except Exception as ex:
            if not quiet:
                print(f"埋め込みを使えません（キーワード検索のみで動作します）: {ex}", file=sys.stderr)
    _CACHE[key] = prov
    return prov


def calibrate(cos: float, floor: float) -> float:
    if floor >= 1.0:
        return 0.0
    return max(0.0, min(1.0, (cos - floor) / (1.0 - floor)))


def count(conn, model_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM embeddings WHERE model_id=?", (model_id,)).fetchone()[0]


def embed_pending(cfg, conn, max_seconds: float | None = None, log=None, batch: int = 32) -> int:
    """未計算のメッセージのベクトルを作る。差分だけ。"""
    prov = get_provider(cfg)
    if prov is None:
        return 0
    model_id = cfg["embedding"]["model_id"]
    t0 = time.time()
    done = 0
    while True:
        rows = conn.execute(
            "SELECT m.id, m.text FROM messages m WHERE length(m.text)>=4 AND NOT EXISTS "
            "(SELECT 1 FROM embeddings e WHERE e.model_id=? AND e.message_id=m.id) "
            "ORDER BY m.id LIMIT ?",
            (model_id, batch),
        ).fetchall()
        if not rows:
            break
        vecs = prov.encode([r["text"] for r in rows], "passage")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "INSERT OR REPLACE INTO embeddings(model_id,message_id,dim,vec) VALUES(?,?,?,?)",
                [(model_id, r["id"], len(v), v.tobytes()) for r, v in zip(rows, vecs)],
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        done += len(rows)
        if log:
            log(f"埋め込み {done} 件")
        if max_seconds and time.time() - t0 > max_seconds:
            break
    return done
