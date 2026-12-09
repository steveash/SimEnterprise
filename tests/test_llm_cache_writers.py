"""The response cache: two writers of the same key at once both succeed.

Two scenarios rendering concurrently can make the identical request (the same prompt),
so the cache sees two puts of one key at the same time. Each writer has its own
temporary file, and the entry is one writer's complete value.
"""

from __future__ import annotations

import threading
from pathlib import Path

from enterprise_sim.core.llm.cache import ResponseCache
from enterprise_sim.core.llm.types import Completion


def test_concurrent_puts_of_one_key_all_succeed(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "cache")
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def put() -> None:
        start.wait()
        try:
            for _ in range(50):
                cache.put("k", Completion(text="same answer"))
        except BaseException as e:  # noqa: BLE001 - collected and asserted below
            errors.append(e)

    threads = [threading.Thread(target=put) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    got = cache.get("k")
    assert got is not None and got.text == "same answer"
    assert not list((tmp_path / "cache").glob("*.tmp"))  # every temporary file was moved
