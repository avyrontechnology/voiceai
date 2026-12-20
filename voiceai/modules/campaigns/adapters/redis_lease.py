"""Redis shard leases with monotonic fencing tokens (atomic Lua; owner-checked renew/release)."""

from __future__ import annotations

from typing import Any

FENCE_PREFIX = "campaigns:fence:"
LEASE_PREFIX = "campaigns:lease:"

ACQUIRE = """
local cur = redis.call('GET', KEYS[1])
if cur then
  local owner = string.match(cur, '^(.*):%d+$')
  if owner == ARGV[1] then
    redis.call('PEXPIRE', KEYS[1], ARGV[2])
    return tonumber(string.match(cur, ':(%d+)$'))
  end
  return 0
end
local token = redis.call('INCR', KEYS[2])
redis.call('SET', KEYS[1], ARGV[1] .. ':' .. token, 'PX', ARGV[2])
return token
"""
RENEW = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return 1
end
return 0
"""
RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""
MS = 1000


class RedisLeaseStore:
    """`LeaseStore` over an async redis client. A lease is `owner:token`; only the exact holder can renew or release."""

    def __init__(self, client: Any) -> None:
        self._r = client

    async def acquire(self, key: str, owner: str, ttl_seconds: int) -> int | None:
        """Take a free lease (new fencing token) or re-confirm one this owner already holds."""
        token = int(await self._r.eval(ACQUIRE, 2, LEASE_PREFIX + key, FENCE_PREFIX + key, owner, ttl_seconds * MS))
        return token or None

    async def renew(self, key: str, owner: str, token: int, ttl_seconds: int) -> bool:
        """Extend a lease only while this owner still holds this exact token."""
        return bool(await self._r.eval(RENEW, 1, LEASE_PREFIX + key, f"{owner}:{token}", ttl_seconds * MS))

    async def release(self, key: str, owner: str, token: int) -> None:
        """Drop a lease only if still held with this exact token."""
        await self._r.eval(RELEASE, 1, LEASE_PREFIX + key, f"{owner}:{token}")
