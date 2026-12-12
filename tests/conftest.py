import httpx
import pytest

BLOCKED = ("api.typesafe.ai", "openrouter.ai")


def _refuse(request):
    host = request.url.host or ""
    if host in BLOCKED:
        raise AssertionError(f"live call blocked: {host}")


class _SyncGuard(httpx.Client):
    def send(self, request, **kwargs):
        _refuse(request)
        return super().send(request, **kwargs)


class _AsyncGuard(httpx.AsyncClient):
    async def send(self, request, **kwargs):
        _refuse(request)
        return await super().send(request, **kwargs)


@pytest.fixture(autouse=True)
def _no_live_vendors(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _SyncGuard)
    monkeypatch.setattr(httpx, "AsyncClient", _AsyncGuard)
