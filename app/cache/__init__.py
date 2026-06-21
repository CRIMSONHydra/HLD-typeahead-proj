"""Distributed suggestion cache: independent LRU+TTL nodes routed by a
consistent-hashing ring. See node.py, ring.py, manager.py."""

from .manager import DistributedCache  # noqa: F401
