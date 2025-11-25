# trackerx_live/trackerx_live/utils/route_cache_util.py

"""
Lightweight, process-local route cache controls.

- We keep a simple integer `ROUTE_CACHE_VERSION` in memory.
- Call `bump_route_cache_version()` from hooks (on_update / after_insert / on_trash)
  of doctypes that affect routing: Operation Map, Cut Kit Plan, Cut Kit Operations,
  Cut Kit Plan Bundle Details, Tracking Order.
- The SOP uses this version as part of LRU cache keys, so bumping the version
  effectively invalidates all cached route lookups across this process.
"""

from __future__ import annotations
from functools import lru_cache
from typing import Optional

# Process-local version. (If you run multiple workers, each process maintains its
# own version; hooks in each process will bump it on write events hitting that worker.)
_ROUTE_CACHE_VERSION: int = 0


def get_route_cache_version() -> int:
    """Return current route cache version."""
    return _ROUTE_CACHE_VERSION


def bump_route_cache_version() -> int:
    """Increment and return route cache version (invalidates versioned LRU keys)."""
    global _ROUTE_CACHE_VERSION
    _ROUTE_CACHE_VERSION += 1
    return _ROUTE_CACHE_VERSION


def reset_route_cache_version() -> None:
    """Reset version to 0 (rarely needed)."""
    global _ROUTE_CACHE_VERSION
    _ROUTE_CACHE_VERSION = 0
