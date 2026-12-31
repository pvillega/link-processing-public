"""Offline token counting with a hash-verified, explicitly installed vocabulary."""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

from ..contracts import PipelineError

VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
PATTERN = "|".join([
    r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
    r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
    r"\p{N}{1,3}", r" ?[^\s\p{L}\p{N}]+[\r\n/]*", r"\s*[\r\n]+", r"\s+(?!\S)", r"\s+",
])


def install_vocabulary(state_dir: Path) -> Path:
    """Setup only: a fixed dependency download, never called during ingestion."""
    directory = state_dir / "tokenizers"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise PipelineError("invalid-tokenizer-path")
    path = directory / "o200k_base.tiktoken"
    if path.exists() or path.is_symlink():
        _read_vocabulary(path)
        return path
    with urlopen(VOCAB_URL, timeout=30) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != VOCAB_SHA256:
        raise PipelineError("tokenizer-vocabulary-mismatch")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(data)
    return path


def _read_vocabulary(path: Path) -> bytes:
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as source:
        data = source.read(8 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != VOCAB_SHA256:
        raise PipelineError("tokenizer-vocabulary-mismatch")
    return data


@lru_cache(maxsize=4)
def _encoding(asset: str):
    import tiktoken
    data = _read_vocabulary(Path(asset))
    ranks = {base64.b64decode(token, validate=True): int(rank)
             for token, rank in (line.split() for line in data.splitlines())}
    return tiktoken.Encoding(name="o200k_base", pat_str=PATTERN,
        mergeable_ranks=ranks, special_tokens={"<|endoftext|>": 199999, "<|endofprompt|>": 200018})


def count_tokens(data: bytes, encoding: str, asset: str = "") -> int:
    if encoding == "utf8-upper-bound":
        return len(data)
    if encoding != "o200k_base" or not asset:
        raise PipelineError("tokenizer-unavailable")
    encoder = _encoding(asset)
    text = data.decode("utf-8", errors="strict")
    # Bounded regex workloads; ordinary encoding treats apparent special tokens
    # in hostile text as text. Splits add a small conservative boundary overhead.
    return sum(len(encoder.encode_ordinary(text[start:start+32768])) + 8
               for start in range(0, len(text), 32768))
