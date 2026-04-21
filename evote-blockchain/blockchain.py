from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BlockInput:
    idx: int
    prev_hash: str
    payload: dict
    created_at: str


def compute_block_hash(b: BlockInput) -> str:
    payload_json = json.dumps(b.payload, sort_keys=True, separators=(",", ":"))
    material = f"{b.idx}|{b.prev_hash}|{b.created_at}|{payload_json}"
    return sha256_hex(material)
