"""The model provider: where the credential comes from and how a client is built.

Shared by the two features that call a model:

* :mod:`rfq_copilot.inquiry_extraction` (the "Extract fields from inquiry" button), and
* :mod:`rfq_copilot.buyer_research` in its explicit live mode.

This module opens no file and reads no folder. It reads one environment variable,
``ANTHROPIC_API_KEY``, and never returns, prints or logs its value. Messages of
:class:`ProviderError` are fixed texts: they never contain the API key, a response body or an
exception message of the client library.
"""

from __future__ import annotations

import os
from typing import Any

__all__ = [
    "API_KEY_ENV_VAR",
    "DEFAULT_MODEL",
    "ProviderError",
    "NotConfiguredError",
    "is_configured",
    "configured_model",
    "create_client",
    "failure_message",
]

API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"
DEFAULT_MODEL = "claude-opus-5-5"


class ProviderError(Exception):
    """The provider gave no usable answer. The message is a fixed, value-free text."""


class NotConfiguredError(ProviderError):
    """No API key is configured, so no call was made."""


def is_configured() -> bool:
    """Whether an API key is set in the environment. Never returns or logs the key."""
    return bool(os.environ.get(API_KEY_ENV_VAR, "").strip())


def configured_model(env_var: str, default: str = DEFAULT_MODEL) -> str:
    """The model named by the environment variable ``env_var``, or ``default``."""
    return os.environ.get(env_var, "").strip() or default


def create_client(*, timeout: float, max_retries: int) -> Any:
    """An Anthropic client with the API key from the environment.

    Raises:
        NotConfiguredError: ``ANTHROPIC_API_KEY`` is not set. No call was made.
        ProviderError: the ``anthropic`` package is not installed.
    """
    key = os.environ.get(API_KEY_ENV_VAR, "").strip()
    if not key:
        raise NotConfiguredError(
            f"No API key is configured ({API_KEY_ENV_VAR} is not set). No call was made."
        )
    try:
        import anthropic
    except ImportError:
        raise ProviderError(
            "The 'anthropic' package is not installed. Run the install command again."
        ) from None
    return anthropic.Anthropic(api_key=key, timeout=timeout, max_retries=max_retries)


def failure_message(exc: Exception, *, model_env_var: str) -> str:
    """A fixed text for a failed call. Never the exception's own message.

    ``model_env_var`` names the variable to check when the model was not found.
    """
    try:
        import anthropic
    except ImportError:  # only reachable with a client that is not the Anthropic SDK
        return f"The model call failed ({type(exc).__name__})."
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return f"The API key was not accepted. Check {API_KEY_ENV_VAR}."
    if isinstance(exc, anthropic.NotFoundError):
        return f"The model was not found. Check {model_env_var}."
    if isinstance(exc, anthropic.RateLimitError):
        return "The provider is rate limiting this key. Try again later."
    if isinstance(exc, anthropic.APITimeoutError):
        return "The model did not answer in time."
    if isinstance(exc, anthropic.APIConnectionError):
        return "The provider could not be reached. Check the network connection."
    if isinstance(exc, anthropic.APIStatusError):
        return f"The provider answered with an error (HTTP {exc.status_code})."
    return f"The model call failed ({type(exc).__name__})."
