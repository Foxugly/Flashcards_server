import pytest


@pytest.fixture(autouse=True)
def _ai_in_line(settings):
    """Conversion and checks run in the request thread in tests."""
    settings.FLASHCARDS_AI_ASYNC = False
