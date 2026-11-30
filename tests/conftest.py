"""Shared fixtures: the synthetic data folder written by ``scripts/make_synthetic_example.py``.

Everything in that folder is invented. No test reaches a model provider: the API key is
removed from the environment and the provider address points at this computer.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from rfq_copilot.config import PRIVATE_DATA_ENV_VAR

EXAMPLE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "make_synthetic_example.py"


@pytest.fixture(scope="session")
def example() -> ModuleType:
    """The ``scripts/make_synthetic_example.py`` module."""
    spec = importlib.util.spec_from_file_location("make_synthetic_example", EXAMPLE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_synthetic_example"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def private_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, example: ModuleType) -> Path:
    """A synthetic data folder that ``RFQ_PRIVATE_DATA_DIR`` points at."""
    target = tmp_path / "synthetic-data"
    example.write_example(target)
    monkeypatch.setenv(PRIVATE_DATA_ENV_VAR, str(target))
    return target


@pytest.fixture(autouse=True)
def no_model_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests start without an API key and can never reach a real provider."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("RFQ_EXTRACTION_MODEL", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
