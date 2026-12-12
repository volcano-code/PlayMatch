"""Optional offline CPU encoder for the pinned Xenova/bge-small-zh-v1.5 evaluation."""

import hashlib
import math
import time
from pathlib import Path

from playmatch.retrieval import EmbeddingUnavailable, normalize_vector

TOKENIZER_SHA256 = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
MODEL_SHA256 = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def _verified_bytes(path: Path, expected: str) -> bytes:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise EmbeddingUnavailable(f"Unexpected SHA-256 for {path.name}")
    return data


class LocalEncoder:
    """Use only the verified bytes, never resolve a remote model or custom code."""

    def __init__(self, directory: Path):
        tokenizer = _verified_bytes(directory / "tokenizer.json", TOKENIZER_SHA256)
        model = _verified_bytes(directory / "model_quantized.onnx", MODEL_SHA256)

        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_buffer(tokenizer)
        self._tokenizer.enable_truncation(max_length=512, direction="right")
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.use_deterministic_compute = True
        self._session = ort.InferenceSession(
            model, sess_options=options, providers=["CPUExecutionProvider"]
        )

    def encode_documents(self, texts: list[str], timeout: float) -> list[list[float]]:
        return self._encode(texts, timeout, query_last=False)

    def encode(self, texts: list[str], timeout: float) -> list[list[float]]:
        # EmbeddingClient.encode takes optional documents followed by exactly one query.
        return self._encode(texts, timeout, query_last=True)

    def _encode(self, texts: list[str], timeout: float, *, query_last: bool) -> list[list[float]]:
        import numpy as np

        if not math.isfinite(timeout) or timeout <= 0:
            raise EmbeddingUnavailable("Embedding deadline exceeded")
        if (
            not texts
            or len(texts) > (129 if query_last else 16)
            or any(not isinstance(t, str) or not t.strip() or len(t) > 6000 for t in texts)
        ):
            raise EmbeddingUnavailable("Embedding input limit exceeded")
        deadline = time.monotonic() + timeout
        vectors = []
        # One text per call keeps dynamic quantization independent of batch composition.
        for i, text in enumerate(texts):
            if query_last and i == len(texts) - 1:
                text = QUERY_PREFIX + text
            tokens = self._tokenizer.encode(text)
            inputs = {
                "input_ids": np.asarray([tokens.ids], dtype=np.int64),
                "attention_mask": np.asarray([tokens.attention_mask], dtype=np.int64),
                "token_type_ids": np.asarray([tokens.type_ids], dtype=np.int64),
            }
            if time.monotonic() >= deadline:
                raise EmbeddingUnavailable("Embedding deadline exceeded")
            (hidden,) = self._session.run(["last_hidden_state"], inputs)
            vectors.append(normalize_vector(hidden[0, 0].tolist()))
            if time.monotonic() >= deadline:
                raise EmbeddingUnavailable("Embedding deadline exceeded")
        return vectors
