"""No test leaves a process holding a mind, or reaches one that some other test left."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tapestry import holder, local
from tapestry.hosts import claude_code as cc


@pytest.fixture(autouse=True)
def nobody_holds_a_mind(monkeypatch):
    """What a hook asks the process that holds its mind is answered here, by the same code, with
    whatever `cc.open_mind` is now. The process itself is tested in test_holder.py."""
    def exchange(mind, request, *, timeout):
        held = holder.Held(Path(mind["path"]), lambda: cc.open_mind(), cc._attach)
        try:
            return json.loads(json.dumps(held.reply(json.loads(json.dumps(request)))))
        finally:
            held.close()
    monkeypatch.setattr(local, "exchange", exchange)
    monkeypatch.setenv("TAPESTRY_HOLD_FOR", "10")   # for a command a test runs as a process of its own
