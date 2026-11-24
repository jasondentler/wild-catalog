"""Explicit timing and operation counts; no assumed device synchronizer."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import perf_counter_ns


@dataclass(slots=True)
class Metrics:
    clock: Callable[[], int] = perf_counter_ns
    synchronize: Callable[[], None] = lambda: None
    duration_ns: dict[str, int] = field(default_factory=dict)
    calls: dict[str, int] = field(default_factory=dict)
    inputs: dict[str, int] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)

    @contextmanager
    def stage(self, name: str, *, inputs: int = 1) -> Iterator[None]:
        """Inclusive stage timings; nested totals must not be added together."""
        if inputs < 0:
            raise ValueError("inputs must be nonnegative")
        self.synchronize()
        start = self.clock()
        self.calls[name] = self.calls.get(name, 0) + 1
        self.inputs[name] = self.inputs.get(name, 0) + inputs
        try:
            yield
        except BaseException:
            self.errors[name] = self.errors.get(name, 0) + 1
            raise
        finally:
            self.synchronize()
            self.duration_ns[name] = self.duration_ns.get(name, 0) + self.clock() - start
