import pytest

from gridlab.data.source import synthetic


@pytest.fixture
def ranging_data():
    return synthetic(n=800, start_price=100.0, regime="range", seed=11, sigma=0.012)


@pytest.fixture
def trending_data():
    return synthetic(n=800, start_price=100.0, regime="trend", seed=11, sigma=0.01, mu=0.001)
