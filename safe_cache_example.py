"""Reference safe-cache implementation (validated before embedding in the doc)."""
from __future__ import annotations

import collections
import threading
from dataclasses import dataclass
from types import MappingProxyType
from typing import Optional, Tuple

from stix2patterns.inspector import (
    INDEX_STAR,
    _string_literal_to_string,
)
from stix2patterns.v20.pattern import Pattern as Pattern20
from stix2patterns.v21.pattern import Pattern as Pattern21
from stix2patterns.v21.grammars.STIXPatternListener import STIXPatternListener
from stix2patterns.validator import validate as stix_validate

PATTERN_CLASSES = {"2.0": Pattern20, "2.1": Pattern21}


class AttrFrequencyListener(STIXPatternListener):
    """Stateful attribute-frequency collector.

    A listener instance owns ALL its accumulation state and is meant for exactly
    ONE walk. Create a fresh instance per request (or call reset() before reuse).
    Never store one instance on the compiled Pattern or in a global/singleton.
    """

    def __init__(self):
        self.frequency: collections.Counter = collections.Counter()
        self._obj_type: Optional[str] = None
        self._path: Optional[list] = None

    def reset(self) -> None:
        self.frequency.clear()
        self._obj_type = None
        self._path = None

    # --- object path tracking (same semantics as v21/inspector.py) ---
    def exitObjectType(self, ctx):
        self._obj_type = ctx.getText()

    def exitFirstPathComponent(self, ctx):
        if ctx.StringLiteral():
            component = _string_literal_to_string(ctx.StringLiteral())
        else:
            component = ctx.getText()
        self._path = [component]

    def exitKeyPathStep(self, ctx):
        if ctx.IdentifierWithoutHyphen():
            component = ctx.IdentifierWithoutHyphen().getText()
        else:
            component = _string_literal_to_string(ctx.StringLiteral())
        self._path.append(component)

    def exitIndexPathStep(self, ctx):
        if ctx.ASTERISK():
            self._path.append(INDEX_STAR)
        else:
            self._path.append(int(ctx.IntPosLiteral().getText()))

    def _count(self):
        if self._obj_type is not None and self._path is not None:
            attr = "{}:{}".format(
                self._obj_type, ".".join(str(part) for part in self._path)
            )
            self.frequency[attr] += 1

    def exitPropTestEqual(self, ctx):
        self._count()

    def exitPropTestOrder(self, ctx):
        self._count()

    def exitPropTestSet(self, ctx):
        self._count()

    def exitPropTestLike(self, ctx):
        self._count()

    def exitPropTestRegex(self, ctx):
        self._count()

    def exitPropTestIsSubset(self, ctx):
        self._count()

    def exitPropTestIsSuperset(self, ctx):
        self._count()


def freeze_frequency(counter: collections.Counter) -> MappingProxyType:
    """Turn per-walk mutable Counter into an immutable shareable snapshot."""
    return MappingProxyType(dict(sorted(counter.items())))


@dataclass(frozen=True)
class CompiledRule:
    pattern_str: str
    stix_version: str
    pattern: Optional[object]          # cached compiled Pattern; None if syntax fatal
    frequency: MappingProxyType        # immutable, computed once at compile time
    validation_errors: Tuple[str, ...]  # full validate() report; empty == admissible

    @property
    def valid(self) -> bool:
        return not self.validation_errors

    def summary(self):
        """Official inspection summary; safe to call repeatedly (fresh listener)."""
        if self.pattern is None:
            return None
        return self.pattern.inspect()


class CompiledRuleCache:
    """Bounded, thread-safe cache of compiled rules.

    Key: (normalized pattern text, explicit STIX version). The cached value is
    immutable-ish: the Pattern's parse tree is never mutated by walks, and the
    frequency/validation reports are frozen plain data. Stateful traversers are
    created only inside _build() (once per key) or by callers per request.
    """

    def __init__(self, stix_version: str = "2.1", maxsize: int = 1024):
        if stix_version not in PATTERN_CLASSES:
            raise ValueError("unsupported stix_version: %r" % stix_version)
        self._version = stix_version
        self._maxsize = maxsize
        self._lock = threading.Lock()
        self._cache: "collections.OrderedDict[Tuple[str, str], CompiledRule]" = (
            collections.OrderedDict()
        )

    @staticmethod
    def normalize(pattern_str: str) -> str:
        return pattern_str.strip()

    def get(self, pattern_str: str) -> CompiledRule:
        key = (self.normalize(pattern_str), self._version)
        with self._lock:
            rule = self._cache.get(key)
            if rule is not None:
                self._cache.move_to_end(key)
                return rule
            rule = self._build(pattern_str)
            self._cache[key] = rule
            self._cache.move_to_end(key)
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)
            return rule

    def _build(self, pattern_str: str) -> CompiledRule:
        normalized = self.normalize(pattern_str)

        # Full admission check, same entry point + version as the validation service.
        passed, errors = stix_validate(
            normalized, stix_version=self._version, ret_errs=True
        )

        pattern = None
        frequency = MappingProxyType({})
        try:
            pattern = PATTERN_CLASSES[self._version](normalized)
            # Attribute frequency is a pure function of the pattern text: walk ONCE
            # and freeze the result instead of reusing a stateful traverser per request.
            listener = AttrFrequencyListener()
            pattern.walk(listener)
            frequency = freeze_frequency(listener.frequency)
        except Exception:
            # Fatal syntax error: validate() already captured the message(s).
            pattern = None

        return CompiledRule(
            pattern_str=normalized,
            stix_version=self._version,
            pattern=pattern,
            frequency=frequency,
            validation_errors=tuple(errors),
        )

    def invalidate(self, pattern_str: str) -> None:
        key = (self.normalize(pattern_str), self._version)
        with self._lock:
            self._cache.pop(key, None)


def request_scoped_frequency(pattern: object) -> dict:
    """Per-request custom traversal: fresh listener every call."""
    listener = AttrFrequencyListener()
    pattern.walk(listener)
    return dict(listener.frequency)


if __name__ == "__main__":
    good = (
        "[file-object:hashes.md5 = '79054025255fb1a26e4bc422aef54eb4']"
        " AND [ipv4-addr:value = '10.0.0.1']"
    )
    bad_hash = "[file:hashes.'SHA-256' = 'f00']"
    dup_qual = (
        "[network-traffic:dst_ref.value = '192.0.2.1']"
        " WITHIN 5 SECONDS WITHIN 6 SECONDS"
    )

    cache = CompiledRuleCache(stix_version="2.1", maxsize=4)

    r1 = cache.get(good)
    r2 = cache.get(good)
    assert r1 is r2, "cache must return the same CompiledRule instance"
    print("good rule valid:", r1.valid)
    print("frozen frequency:", dict(r1.frequency))
    for _ in range(100):  # 100 requests read the cached snapshot
        assert dict(r1.frequency) == {
            "file-object:hashes.md5": 1,
            "ipv4-addr:value": 1,
        }
    print("100 reads of cached frequency: stable")
    print("per-request fresh traversal:", request_scoped_frequency(r1.pattern))
    print("official summary comparisons:", dict(r1.summary().comparisons))

    bh = cache.get(bad_hash)
    print("bad-hash rule valid:", bh.valid, "| errors:", bh.validation_errors)
    assert not bh.valid and any("SHA-256" in e for e in bh.validation_errors)
    assert bh.pattern is not None  # semantic error: compile/inspect still succeed

    dq21 = cache.get(dup_qual)
    print("dup-qualifier @2.1 valid:", dq21.valid, "| errors:", dq21.validation_errors)
    assert not dq21.valid and any("Duplicate qualifier" in e for e in dq21.validation_errors)

    cache20 = CompiledRuleCache(stix_version="2.0")
    dq20 = cache20.get(dup_qual)
    print("same pattern @2.0 valid:", dq20.valid, "| errors:", dq20.validation_errors)
    assert dq20.valid  # v2.0 validator has no duplicate-qualifier check

    # concurrency: many threads, same key -> one cached object, correct frozen stats
    seen = []
    lock = threading.Lock()

    def worker():
        r = cache.get(good)
        with lock:
            seen.append((id(r), dict(r.frequency)))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({rid for rid, _ in seen}) == 1, "all threads must share one cached rule"
    assert all(f == {"file-object:hashes.md5": 1, "ipv4-addr:value": 1}
               for _, f in seen)
    print("16 concurrent threads: single cached instance, frequency correct")

    # bounded eviction
    for i in range(10):
        cache.get("[x:v = %d]" % i)
    assert len(cache._cache) == 4
    print("bounded cache eviction works, size =", len(cache._cache))
    print("ALL REFERENCE CHECKS PASSED")
