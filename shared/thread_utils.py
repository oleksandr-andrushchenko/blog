"""Run blocking request work in a reusable Lambda executor."""

import asyncio
from concurrent.futures import Executor, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from functools import partial


class _InvocationExecutor(Executor):
    def __init__(self, pool: ThreadPoolExecutor):
        self.pool = pool
        self.futures = []

    def submit(self, fn, /, *args, **kwargs):
        future = self.pool.submit(fn, *args, **kwargs)
        self.futures.append(future)
        return future


_current_executor = ContextVar("invocation_executor", default=None)


@contextmanager
def invocation_workers(pool: ThreadPoolExecutor):
    executor = _InvocationExecutor(pool)
    token = _current_executor.set(executor)
    try:
        yield
    finally:
        _current_executor.reset(token)
        # Cancelling an await cannot interrupt a running thread. Finish the work
        # before Lambda freezes the environment or accepts another invocation.
        wait(executor.futures)


def to_thread(func, *args, **kwargs):
    call = partial(copy_context().run, func, *args, **kwargs)
    return asyncio.get_running_loop().run_in_executor(_current_executor.get(), call)
