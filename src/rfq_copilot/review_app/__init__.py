"""Local Streamlit page for reviewing one sewing-thread RFQ.

Launch it with ``python -m rfq_copilot.review_app``. The logic is in
:mod:`rfq_copilot.rfq_review`; the page itself is ``review_page.py`` in this folder. It sits
in a folder of its own because Streamlit puts the folder of the page on ``sys.path``.

The page is for this computer only. The launcher binds the server to ``localhost``, turns the
usage statistics off, skips the e-mail prompt and hides the "Deploy" button
(:data:`LAUNCH_OPTIONS`). The page checks the first two again when it starts
(:func:`local_only_problem`) and shows nothing if they do not hold, for example when it is
started with a plain ``streamlit run``.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["PAGE", "LAUNCH_COMMAND", "LAUNCH_OPTIONS", "LOOPBACK_ADDRESSES", "local_only_problem"]

#: The Streamlit script.
PAGE = Path(__file__).resolve().with_name("review_page.py")

LAUNCH_COMMAND = "python -m rfq_copilot.review_app"

#: Streamlit options the launcher always sets.
LAUNCH_OPTIONS: dict[str, str] = {
    # Listen on this computer only: not reachable from the network.
    "server.address": "localhost",
    # No usage statistics are sent to Streamlit.
    "browser.gatherUsageStats": "false",
    # No prompt for an e-mail address on the first run.
    "server.showEmailPrompt": "false",
    # Hides the developer menu, which holds the "Deploy" (publish to the cloud) button.
    "client.toolbarMode": "minimal",
    # An unexpected error shows its type in the browser, never its message.
    "client.showErrorDetails": "type",
}

LOOPBACK_ADDRESSES = frozenset({"localhost", "127.0.0.1", "::1"})


def local_only_problem() -> str | None:
    """Return why the running Streamlit server is not local-only, or ``None`` if it is."""
    from streamlit import config

    if config.get_option("server.address") not in LOOPBACK_ADDRESSES:
        return "The server is not bound to localhost, so other computers could open this page."
    if config.get_option("browser.gatherUsageStats"):
        return "Streamlit usage statistics are switched on."
    return None
