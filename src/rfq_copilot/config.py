"""Runtime configuration.

The private data directory lives outside the repository. Its location comes only from the
``RFQ_PRIVATE_DATA_DIR`` environment variable. It is split into two subfolders (see
``AGENTS.md``):

* ``test_reports/``: lab test reports. AI tools may read these, but they are never
  committed.
* ``sales/``: sales records and invoices. Confidential: never read, printed or logged by
  AI tools.

This module resolves those paths and checks that they are directories. It never reads, lists
or searches them, and its error messages never echo the path value.
"""

from __future__ import annotations

import os
from pathlib import Path

PRIVATE_DATA_ENV_VAR = "RFQ_PRIVATE_DATA_DIR"
TEST_REPORTS_SUBDIR = "test_reports"
SALES_SUBDIR = "sales"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _is_dir(path: Path, what: str) -> bool:
    """``path.is_dir()``, converting filesystem errors into a path-free ConfigError."""
    try:
        return path.is_dir()
    except (OSError, RuntimeError, ValueError):
        # e.g. ENAMETOOLONG, EACCES on an ancestor. The original exception message contains
        # the path, so it is dropped (no chaining) rather than re-raised.
        raise ConfigError(f"{what} could not be checked (invalid or inaccessible path).") from None


def get_private_data_dir() -> Path:
    """Return the private data directory from ``RFQ_PRIVATE_DATA_DIR``.

    Prefer :func:`get_test_reports_dir` or :func:`get_sales_dir` for actual data access.

    Raises:
        ConfigError: if the variable is unset/blank, does not point to an existing
            directory, or cannot be checked (e.g. overlong or inaccessible path). Error
            messages never echo the path value, and filesystem errors are not chained.
    """
    raw = os.environ.get(PRIVATE_DATA_ENV_VAR, "").strip()
    if not raw:
        raise ConfigError(
            f"Environment variable {PRIVATE_DATA_ENV_VAR} is not set. "
            "Set it to the private data folder (outside this repository) that contains the "
            f"'{TEST_REPORTS_SUBDIR}' and '{SALES_SUBDIR}' subfolders, e.g. in PowerShell: "
            f'$env:{PRIVATE_DATA_ENV_VAR} = "D:\\rfq-private"'
        )
    what = f"Environment variable {PRIVATE_DATA_ENV_VAR} is set, but the directory"
    try:
        path = Path(raw).expanduser()
    except RuntimeError:  # unknown ~user; message would contain the path
        raise ConfigError(f"{what} could not be checked (invalid or inaccessible path).") from None
    if not _is_dir(path, what):
        raise ConfigError(
            f"Environment variable {PRIVATE_DATA_ENV_VAR} is set, "
            "but it does not point to an existing directory."
        )
    return path


def _get_subdir(name: str) -> Path:
    path = get_private_data_dir() / name
    what = f"The '{name}' subfolder of {PRIVATE_DATA_ENV_VAR}"
    if not _is_dir(path, what):
        raise ConfigError(
            f"{what} does not exist. Create it inside the private data folder "
            f"(expected subfolders: '{TEST_REPORTS_SUBDIR}', '{SALES_SUBDIR}')."
        )
    return path


def get_test_reports_dir() -> Path:
    """Return ``RFQ_PRIVATE_DATA_DIR/test_reports``. Test reports are never committed.

    Raises:
        ConfigError: as :func:`get_private_data_dir`, or if the subfolder is missing or
            cannot be checked. Messages never echo the path value.
    """
    return _get_subdir(TEST_REPORTS_SUBDIR)


def get_sales_dir() -> Path:
    """Return ``RFQ_PRIVATE_DATA_DIR/sales`` (sales records and invoices; confidential).

    Code using this runs only on the user's machine, launched by the user, and must not
    print, log or put into exception messages any raw sales value (see ``AGENTS.md``).

    Raises:
        ConfigError: as :func:`get_private_data_dir`, or if the subfolder is missing or
            cannot be checked. Messages never echo the path value.
    """
    return _get_subdir(SALES_SUBDIR)
