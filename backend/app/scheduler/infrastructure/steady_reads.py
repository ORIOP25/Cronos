"""Configuration that one long request reads once.

An absence of a whole week repeats the same calculation for each lesson. The school-year
lock is held while the lessons are judged, and the calculation writes only logs,
substitutions and debt, so the rest gives the same answer every time.

The ``GET`` routes that repeat a calculation for each lesson or date open the block too.
A block must never write the configuration that a ``steady`` function reads.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Hashable, Mapping, Set
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

_KEY = "steady_reads"


@asynccontextmanager
async def steady_reads(db: AsyncSession) -> AsyncIterator[None]:
    """Inside the block, a ``steady`` function runs once for each set of arguments.

    A nested block keeps the answers already read by the outer block.
    """
    if db.info.get(_KEY) is not None:
        yield
        return
    db.info[_KEY] = {}
    try:
        yield
    finally:
        del db.info[_KEY]


def steady[**P, T](read: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Mark a read of rows that no absence changes. Outside ``steady_reads`` nothing changes."""

    @wraps(read)
    async def once(*args: P.args, **kwargs: P.kwargs) -> T:
        db, *rest = args
        answers: dict[Hashable, Any] | None = db.info.get(_KEY)
        if answers is None:
            return await read(*args, **kwargs)
        key = (read, *map(_hashable, rest), *((k, _hashable(v)) for k, v in sorted(kwargs.items())))
        if key not in answers:
            answers[key] = await read(*args, **kwargs)
        return _own_copy(answers[key])

    return once


def _hashable(value: Any) -> Hashable:
    if isinstance(value, Set):
        return frozenset(value)
    return tuple(value) if isinstance(value, list) else value


def _own_copy(value: Any) -> Any:
    """The callers replace entries of the mappings they receive."""
    if isinstance(value, Mapping):
        return dict(value)
    if type(value) is tuple:
        return tuple(map(_own_copy, value))
    return value
