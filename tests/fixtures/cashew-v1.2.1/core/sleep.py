"""Signature from https://github.com/rajkripal/cashew/blob/v1.2.1/core/sleep.py"""

from typing import Optional

MAX_EDGES_PER_CYCLE = 100_000


def run_sleep_cycle(
    db_path: str = None,
    limit: Optional[int] = None,
    model_fn=None,
    background_dream: bool = False,
    max_edges: int = MAX_EDGES_PER_CYCLE,
    cross_source_only: bool = False,
) -> dict:
    raise AssertionError("signature fixture")
