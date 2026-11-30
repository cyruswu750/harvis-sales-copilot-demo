"""Start the local RFQ review page: ``python -m rfq_copilot.review_app [--port N]``.

Runs Streamlit in this process with the options in
:data:`rfq_copilot.review_app.LAUNCH_OPTIONS`, then opens the page in the default browser at
``http://localhost:8501``. Stop it with Ctrl+C.
"""

from __future__ import annotations

import argparse

from rfq_copilot.review_app import LAUNCH_COMMAND, LAUNCH_OPTIONS, PAGE

DEFAULT_PORT = 8501


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a port number") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")
    return value


def streamlit_args(port: int = DEFAULT_PORT) -> list[str]:
    """The arguments of the ``streamlit`` command that serves the page locally."""
    options = [f"--{name}={value}" for name, value in LAUNCH_OPTIONS.items()]
    return ["run", str(PAGE), *options, f"--server.port={port}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=LAUNCH_COMMAND,
        description="Start the local RFQ review page (this computer only).",
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        metavar="N",
        help=f"local port to serve the page on (default: {DEFAULT_PORT})",
    )
    args = parser.parse_args(argv)

    from streamlit.web import cli

    cli.main(args=streamlit_args(args.port), prog_name="streamlit")  # exits when stopped
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
