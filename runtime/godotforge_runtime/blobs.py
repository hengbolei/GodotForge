"""Large payloads referenced by blob_ref and fetched in chunks with blob.get (PROTOCOL 3, I2-3).

Messages stay small (default limit 4 MB, diffs over 64 KB are not inlined); the payload is kept
here, addressed by its SHA-256, and the editor pulls it chunk by chunk. In memory only, least
recently used first out once the total passes the cap: blobs are views of data the Runtime can
recompute (diffs), never the only copy of anything."""

from __future__ import annotations

import base64
import hashlib
from collections import OrderedDict

INLINE_LIMIT = 64 * 1024          # payloads up to this size stay inline in the message
DEFAULT_CAP = 64 * 1024 * 1024


class BlobStore:
    def __init__(self, cap_bytes: int = DEFAULT_CAP):
        self.cap = cap_bytes
        self._blobs: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0

    def put(self, data: bytes | str) -> str:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        ref = "blob-" + hashlib.sha256(raw).hexdigest()
        if ref in self._blobs:
            self._blobs.move_to_end(ref)
            return ref
        self._blobs[ref] = raw
        self._size += len(raw)
        while self._size > self.cap and len(self._blobs) > 1:
            _, old = self._blobs.popitem(last=False)
            self._size -= len(old)
        return ref

    def get(self, ref: str) -> bytes | None:
        raw = self._blobs.get(ref)
        if raw is not None:
            self._blobs.move_to_end(ref)
        return raw

    def chunk(self, ref: str, offset: int, length: int) -> dict | None:
        """blob.get result, or None if the blob is unknown (evicted or never stored)."""
        raw = self.get(ref)
        if raw is None:
            return None
        part = raw[offset:offset + length]
        return {"blob_ref": ref, "offset": offset, "data_base64": base64.b64encode(part).decode("ascii"),
                "total_size": len(raw), "eof": offset + len(part) >= len(raw)}


def inline_or_ref(store: BlobStore, text: str) -> dict:
    """{"unified": text} when small enough, else {"blob_ref": ...} (used for DiffItem text diffs)."""
    if len(text.encode("utf-8")) <= INLINE_LIMIT:
        return {"unified": text}
    return {"blob_ref": store.put(text)}