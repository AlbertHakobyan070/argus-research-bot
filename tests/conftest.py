import pytest

from argus import llm
from argus.engines import fetchers


@pytest.fixture(autouse=True)
def _no_quota_latch():
    """Each test starts with no provider latched out of quota (llm._quota_out is process-wide)."""
    llm._quota_out.clear()
    yield
    llm._quota_out.clear()


@pytest.fixture(autouse=True)
def _no_formula_reader(monkeypatch):
    """No test reads a PDF's formulas unless it asks for it: with the ``ocr`` group installed that downloads a model."""
    monkeypatch.setattr(fetchers, "OCR_AVAILABLE", False)
