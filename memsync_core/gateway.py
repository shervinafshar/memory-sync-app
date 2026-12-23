"""The error a Knowledge request raises when the gateway's Knowledge store refuses it.

The requests themselves are answered in process by ``memsync_backend.knowledge_io``.
"""

from __future__ import annotations


class GatewayError(Exception):
    """A Knowledge request failed; the message says which one, in plain words."""
