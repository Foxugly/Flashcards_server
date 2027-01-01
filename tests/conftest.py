import pytest


@pytest.fixture(autouse=True)
def _ai_in_line(settings):
    """Conversion and checks run in the request thread in tests."""
    settings.FLASHCARDS_AI_ASYNC = False


@pytest.fixture(autouse=True)
def _no_image_key(settings):
    """A key in the developer's environment must never reach a test (paid calls)."""
    settings.GEMINI_API_KEY = settings.OPENAI_API_KEY = ""
    settings.IMAGE_AI_PROVIDER = "gemini"
