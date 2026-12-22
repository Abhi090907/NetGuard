"""Deterministic grouping keys.

An incident's identity is `group_key`. It is derived from the scope and the class
of condition, never from a timestamp or a random id, which is what makes
deduplication reproducible: the same problem always lands on the same key.

Deliberate merges (one incident instead of several for one problem):

* latency + packet loss  -> `performance`
* TCP + HTTP failures    -> `service`
* all multi-device correlation -> one `network` key found by `NETWORK_GROUP_KEY`
"""

from __future__ import annotations

import uuid

from app.models.enums import IncidentGroup


def device_group_key(device_id: uuid.UUID, group: IncidentGroup) -> str:
    return f"device:{device_id}:{group.value}"


#: Network-scoped incidents have no single device, so the scope segment is `*`.
NETWORK_GROUP_KEY = f"network:*:{IncidentGroup.NETWORK.value}"


__all__ = ["NETWORK_GROUP_KEY", "device_group_key"]
