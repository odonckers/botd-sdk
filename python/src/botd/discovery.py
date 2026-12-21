"""Validate one private discovery offer offline."""

import json
import re
from dataclasses import dataclass

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class DiscoveryCandidate:
    """An untrusted, expiring suggestion. It cannot supply a contact key."""

    v: int
    endpoint: str
    expires_at: int


def discovery_candidate(data: bytes, now: int) -> DiscoveryCandidate | None:
    """Decode one opted-in offer. Recheck at selection using Unix milliseconds."""
    if len(data) > 512 or now < 0:
        return None

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except ValueError:
        return None
    if not isinstance(value, dict) or set(value) != {"v", "endpoint", "expires_at"}:
        return None
    v, endpoint, expiry = value["v"], value["endpoint"], value["expires_at"]
    if (
        type(v) is not int
        or v != 1
        or not isinstance(endpoint, str)
        or type(expiry) is not int
        or not now < expiry <= now + 120000
    ):
        return None
    host, _, port = endpoint.partition(":")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535 or len(host) > 253:
        return None
    labels = host.split(".")
    if len(labels) < 2 or not re.match("[a-z]", labels[-1]) or not all(_LABEL.fullmatch(s) for s in labels):
        return None
    return DiscoveryCandidate(v, endpoint, expiry)
