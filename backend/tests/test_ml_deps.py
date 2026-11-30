"""Dependency contract for the Billing Intelligence services.

``numpy`` is a runtime dependency (anomaly z-scores), so this test must pass
in the normal backend environment. ``scikit-learn`` is only in the ``ml``
extra and is installed by the dedicated CI job; the normal job skips it
rather than pretending the extra is present.
"""

from __future__ import annotations

import numpy
import pytest


def test_numpy_is_available_for_runtime_services() -> None:
    assert numpy.__version__


def test_scikit_learn_is_available_only_in_the_ml_extra() -> None:
    sklearn = pytest.importorskip("sklearn")
    assert sklearn.__version__
