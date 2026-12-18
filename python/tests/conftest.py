import pytest

from .fake import FakeServer


@pytest.fixture
async def fake():
    server = await FakeServer().start()
    yield server
    await server.stop()
