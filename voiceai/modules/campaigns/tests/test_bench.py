"""The benchmark's invariants hold on a small rung with crashes injected (CI runs the 2k rung)."""

from __future__ import annotations

from voiceai.modules.campaigns.bench import run_rung


async def test_small_rung_passes_with_two_replica_crashes():
    report = await run_rung(2000, replicas=3, batch=100, kills=2)
    assert report["passed"], report["checks"]
    assert report["crashes_injected"] == 2
    assert report["counts"] == {"failed": 2000}  # the fake carrier never reports, so every call reaches its deadline


async def test_rung_without_crashes_dials_everyone():
    report = await run_rung(500, replicas=2, batch=50, kills=0)
    assert report["passed"] and report["crashes_injected"] == 0
