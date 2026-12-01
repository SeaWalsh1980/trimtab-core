"""Parametrised cases as real unittest methods (ENG-3: the standard library only).

Core's CI counts the tests the loader finds and the tests that ran
(ADR 0054), so a case run inside a loop or a subTest would count once. Here
each case of `@parametrize` becomes its own named method of one TestCase,
built when the module is imported, so the loader counts every case.

    @parametrize("item, row", [("SEC-7", "6"), ("ARC-3", "5")])
    def test_item_selects_its_row(item, row): ...

    ItemTests = build_tests(globals(), "ItemTests")

Module-level `test_*` functions are collected into the class. A function may
name `capsys` or `monkeypatch`: it is given the helper of that name, which
undoes itself when the test ends.
"""

from __future__ import annotations

import contextlib
import inspect
import io
import itertools
import os
import re
import unittest
from collections import namedtuple

Captured = namedtuple("Captured", "out err")


class Capsys:
    """What a test printed to stdout and stderr since it last asked."""

    def __init__(self, stack: contextlib.ExitStack):
        self._out, self._err = io.StringIO(), io.StringIO()
        stack.enter_context(contextlib.redirect_stdout(self._out))
        stack.enter_context(contextlib.redirect_stderr(self._err))

    def readouterr(self) -> Captured:
        taken = Captured(self._out.getvalue(), self._err.getvalue())
        for stream in (self._out, self._err):
            stream.seek(0)
            stream.truncate()
        return taken


class Monkeypatch:
    """setenv, delenv and setattr, each put back when the test ends."""

    def __init__(self, stack: contextlib.ExitStack):
        self._stack = stack

    def setenv(self, name: str, value: str) -> None:
        self._stack.callback(self._restore_env, name, os.environ.get(name))
        os.environ[name] = value

    def delenv(self, name: str) -> None:
        self._stack.callback(self._restore_env, name, os.environ.get(name))
        os.environ.pop(name, None)

    def setattr(self, target, name: str, value) -> None:
        self._stack.callback(setattr, target, name, getattr(target, name))
        setattr(target, name, value)

    @staticmethod
    def _restore_env(name: str, old: str | None) -> None:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old


class raises:  # noqa: N801 - read like the context manager it replaces
    """`with raises(Error, match=...) as err:` then `err.value`; fails when nothing is raised."""

    def __init__(self, error, match: str | None = None):
        self.error, self.match, self.value = error, match, None

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        if kind is None:
            raise AssertionError(f"did not raise {self.error.__name__}")
        if not issubclass(kind, self.error):
            return False
        if self.match is not None and not re.search(self.match, str(value)):
            raise AssertionError(f"{value!r} does not match {self.match!r}")
        self.value = value
        return True


def parametrize(names: str, values):
    """One layer of cases; stacked layers multiply, as with pytest's decorator."""
    keys = [n.strip() for n in names.split(",")]

    def mark(func):
        layers = list(getattr(func, "_layers", []))
        rows = [v if len(keys) > 1 else (v,) for v in values]
        layers.append((keys, rows))
        func._layers = layers
        return func

    return mark


def _slug(row) -> str:
    text = re.sub(r"[^A-Za-z0-9]+", "_", repr(row)).strip("_")
    return text[:40]


def _cases(func) -> list[tuple[str, dict]]:
    layers = getattr(func, "_layers", [])
    if not layers:
        return [("", {})]
    cases = []
    for number, combo in enumerate(itertools.product(*(rows for _keys, rows in layers))):
        kwargs: dict = {}
        for (keys, _rows), row in zip(layers, combo):
            kwargs.update(zip(keys, row))
        cases.append((f"__{number}_{_slug(combo)}", kwargs))
    return cases


def _method(func, kwargs: dict):
    wanted = inspect.signature(func).parameters

    def run(self):
        given = dict(kwargs)
        captured = Capsys(self._stack)  # always: a test that prints (`--help`) stays quiet
        if "capsys" in wanted:
            given["capsys"] = captured
        if "monkeypatch" in wanted:
            given["monkeypatch"] = Monkeypatch(self._stack)
        func(**given)

    return run


def build_tests(namespace: dict, name: str) -> type:
    """A TestCase holding every `test_*` function of `namespace`, one method per case."""

    def set_up(self):
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)

    body: dict = {"setUp": set_up, "__module__": namespace["__name__"]}
    for fname, func in list(namespace.items()):
        if not (fname.startswith("test_") and inspect.isfunction(func)):
            continue
        for suffix, kwargs in _cases(func):
            method = _method(func, kwargs)
            method.__name__ = fname + suffix
            method.__doc__ = func.__doc__
            if method.__name__ in body:
                raise ValueError(f"two cases are named {method.__name__}")
            body[method.__name__] = method
    return type(name, (unittest.TestCase,), body)
