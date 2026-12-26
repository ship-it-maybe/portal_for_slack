from __future__ import annotations

import bolt.handlers.mirror as bolt_mirror
import core.services.mirror_pipeline as mirror_pipeline


def test_mirror_message_to_source_symbol_removed():
    assert not hasattr(mirror_pipeline, "mirror_message_to_source"), (
        "Only explicit replies may reach the original thread."
    )


def test_mirror_to_source_wrapper_removed():
    assert not hasattr(bolt_mirror, "_mirror_to_source"), (
        "Do not restore implicit forwarding into the original thread."
    )


def test_pipeline_has_no_silent_delete_on_mirror_failure():
    """Coarse safeguard: mirror_pipeline must not pair a mirror with `.delete()`
    — a failed delivery must fall into retry/ops-alert, not delete the row."""
    import inspect

    src = inspect.getsource(mirror_pipeline)
    assert "mev.delete()" not in src, (
        "Keep a delivery record when message delivery fails."
    )
