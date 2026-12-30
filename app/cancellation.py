"""Cooperative cancellation for the synchronous subtitle worker and its active I/O."""
from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Callable

import httpx


class GenerationCancelled(BaseException):
    """Like asyncio.CancelledError, bypass normal retry and fallback handlers."""


class StopSignal:
    def __init__(self):
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.interrupt: Callable[[], None] | None = None

    def stop(self):
        with self.lock:
            self.event.set()
            if self.interrupt:
                # A child may have exited just before its kill callback ran.
                with suppress(OSError):
                    self.interrupt()


_current: ContextVar[StopSignal | None] = ContextVar("subtitle_stop", default=None)


@contextmanager
def running(signal: StopSignal):
    token = _current.set(signal)
    try:
        check()
        yield
    finally:
        _current.reset(token)


def active() -> bool:
    return _current.get() is not None


def requested() -> bool:
    signal = _current.get()
    return signal is not None and signal.event.is_set()


def check():
    if requested():
        raise GenerationCancelled()


def sleep(seconds: float):
    signal = _current.get()
    if signal is None:
        time.sleep(seconds)
    elif signal.event.wait(seconds):
        raise GenerationCancelled()


@contextmanager
def interruptible(interrupt: Callable[[], None]):
    """Register one blocking operation. Close the gap between starting it and registering."""
    signal = _current.get()
    if signal is None:
        yield
        return
    with signal.lock:
        if signal.event.is_set():
            with suppress(OSError):
                interrupt()
            raise GenerationCancelled()
        signal.interrupt = interrupt
    try:
        yield
    finally:
        with signal.lock:
            signal.interrupt = None
        # A killed process can report an error. Do not retry it or mark this job failed.
        check()


def request(method: str, url: str, **kwargs) -> httpx.Response:
    """Close the outstanding HTTP exchange on Stop, without abandoning a request thread."""
    if not active():
        return getattr(httpx, method.lower())(url, **kwargs)
    check()

    async def send():
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        with interruptible(lambda: loop.call_soon_threadsafe(task.cancel)):
            async with httpx.AsyncClient() as client:
                return await client.request(method, url, **kwargs)

    # The worker runs on its own synchronous thread, separate from FastAPI's loop.
    try:
        return asyncio.run(send())
    except asyncio.CancelledError:
        raise GenerationCancelled() from None
