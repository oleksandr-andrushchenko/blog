"""Failures without a complete ASGI response must still fail the Lambda invocation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import os
from pathlib import Path
import sys

import pytest

project_root = Path(os.environ.get("PROJECT_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(project_root / "shared"))
import lambda_adapter
from lambda_adapter import _invoke, make_handler
from thread_utils import to_thread


@pytest.mark.parametrize("started", [False, True])
def test_incomplete_response_does_not_suppress_application_error(started):
    async def app(scope, receive, send):
        if started:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"partial", "more_body": True})
        raise RuntimeError("application failure")

    with pytest.raises(RuntimeError, match="application failure"):
        asyncio.run(_invoke(app, {"rawPath": "/"}))


def test_warm_handler_reuses_workers_with_current_request_context(monkeypatch):
    from threading import local
    import boto3
    import shared_utils

    monkeypatch.setattr(shared_utils, "_dynamodb_thread_state", local())
    monkeypatch.setattr(lambda_adapter, "ThreadPoolExecutor",
                        lambda **kwargs: ThreadPoolExecutor(max_workers=1, **kwargs))
    resources = []

    class FakeResource:
        def Table(self, name):
            table = object()
            resources.append(table)
            return table

    class FakeSession:
        def resource(self, service, **kwargs):
            assert service == "dynamodb"
            return FakeResource()

    monkeypatch.setattr(boto3, "Session", FakeSession)
    request_path = ContextVar("request_path")
    reads = []

    def read():
        reads.append((request_path.get(), shared_utils.get_dynamodb_table()))

    async def app(scope, receive, send):
        request_path.set(scope["path"])
        await to_thread(read)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body"})

    main_thread_table = shared_utils.get_dynamodb_table()
    handler = make_handler(app)
    for path in ("/first", "/second"):
        assert handler({"rawPath": path}, None)["statusCode"] == 200
    assert reads == [("/first", resources[1]), ("/second", resources[1])]
    assert main_thread_table is resources[0]
    assert len(resources) == 2


def test_handler_drains_offloaded_work_after_the_request_raises(monkeypatch):
    from threading import Event
    import thread_utils

    started, release, finished = Event(), Event(), Event()
    real_wait = thread_utils.wait

    def block():
        started.set()
        if release.wait(3):
            finished.set()

    def drain(futures):
        assert len(futures) == 1 and futures[0].running()
        release.set()
        real_wait(futures)

    monkeypatch.setattr(thread_utils, "wait", drain)

    async def app(scope, receive, send):
        pending = to_thread(block)
        assert started.wait(2)
        pending.cancel()
        raise RuntimeError("request failed")

    with pytest.raises(RuntimeError, match="request failed"):
        make_handler(app)({}, None)
    assert finished.is_set()
