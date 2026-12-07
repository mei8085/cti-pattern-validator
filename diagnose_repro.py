"""
Reproduction for compiled-pattern-reuse.md diagnosis.

Mirrors the described rule engine:
  * compile each indicator ONCE at startup (stix2patterns.pattern.Pattern == v20 shim)
  * fetch inspection summary on every request
  * a team-written attribute-frequency traverser is attached to / reused with
    the compiled result
Then demonstrates the two ops symptoms and the safe alternatives.
Run: python3 diagnose_repro.py
"""
import collections
import threading

from stix2patterns.inspector import _string_literal_to_string
from stix2patterns.pattern import Pattern as TopLevelPattern  # always v20
from stix2patterns.v21.pattern import Pattern as Pattern21
from stix2patterns.v21.inspector import InspectionListener
from stix2patterns.v21.grammars.STIXPatternListener import STIXPatternListener
from stix2patterns.validator import validate


ATTR_PATTERN = (
    "[file-object:hashes.md5 = '79054025255fb1a26e4bc422aef54eb4']"
    " AND [ipv4-addr:value = '10.0.0.1']"
)

BAD_HASH = "[file:hashes.'SHA-256' = 'f00']"
DUP_QUAL = (
    "[network-traffic:dst_ref.value = '192.0.2.1']"
    " WITHIN 5 SECONDS WITHIN 6 SECONDS"
)
NO_BRACKETS = "file:size = 1280"


class AttrFreqListener(STIXPatternListener):
    """Team's custom traverser: count attribute usage frequency."""

    def __init__(self):
        self.freq = collections.Counter()
        self._obj_type = None
        self._path = None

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
            from stix2patterns.inspector import INDEX_STAR
            self._path.append(INDEX_STAR)
        else:
            self._path.append(int(ctx.IntPosLiteral().getText()))

    def _count(self):
        attr = "{}:{}".format(
            self._obj_type, ".".join(str(p) for p in (self._path or []))
        )
        self.freq[attr] += 1

    def exitPropTestEqual(self, ctx):
        self._count()

    def exitPropTestOrder(self, ctx):
        self._count()

    def exitPropTestLike(self, ctx):
        self._count()

    def exitPropTestRegex(self, ctx):
        self._count()

    def exitPropTestSet(self, ctx):
        self._count()

    def exitPropTestIsSubset(self, ctx):
        self._count()

    def exitPropTestIsSuperset(self, ctx):
        self._count()


def section(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def symptom_1_accumulation():
    section("SYMPTOM 1a: one shared custom listener reused across requests")
    compiled = Pattern21(ATTR_PATTERN)          # compiled once at startup
    shared_traverser = AttrFreqListener()       # team keeps the traverser alive
    for req in range(1, 6):
        compiled.walk(shared_traverser)         # same listener every request
        print("request %d -> %s" % (req, dict(shared_traverser.freq)))
    print("expected per single walk: {'file-object:hashes.md5': 1, "
          "'ipv4-addr:value': 1}")

    section("SYMPTOM 1b: even the stock InspectionListener accumulates if reused")
    compiled20 = TopLevelPattern(ATTR_PATTERN)  # what stix2patterns.pattern exports
    shared_inspector = InspectionListener()
    for req in range(1, 4):
        compiled20.walk(shared_inspector)
        data = shared_inspector.pattern_data()
        lengths = {k: len(v) for k, v in data.comparisons.items()}
        print("request %d -> comparison tuples per object type: %s"
              % (req, lengths))

    section("SAFE 1: Pattern.inspect() builds a fresh listener per call")
    stable = Pattern21(ATTR_PATTERN)
    for req in range(1, 4):
        data = stable.inspect()
        lengths = {k: len(v) for k, v in data.comparisons.items()}
        print("request %d -> %s" % (req, lengths))

    section("SAFE 2: compute frequency once, freeze, share the snapshot")
    once = AttrFreqListener()
    stable.walk(once)
    frozen = dict(once.freq)  # plain immutable-ish snapshot cached with Pattern
    print("cached frequency snapshot:", frozen)
    for req in range(3):
        print("request %d reads cached snapshot: %s" % (req, frozen))

    section("CONCURRENCY: same shared listener from threads (deterministic drift)")
    bad = AttrFreqListener()

    def worker_shared():
        for _ in range(20):
            compiled.walk(bad)

    threads = [threading.Thread(target=worker_shared) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("shared listener after 4 threads x 20 walks:", dict(bad.freq),
          "(naive expectation 80 each; accumulation + races)")

    section("CONCURRENCY: each thread gets its own listener on shared Pattern/tree")
    results = []

    def worker_fresh():
        local = AttrFreqListener()
        for _ in range(20):
            local = AttrFreqListener()
            compiled.walk(local)
        results.append(dict(local.freq))

    threads = [threading.Thread(target=worker_fresh) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("per-thread final listener counts:", results)


def symptom_2_validation_gap():
    section("SYMPTOM 2a: bad hash literal -- compile + inspect succeed")
    p = Pattern21(BAD_HASH)
    data = p.inspect()
    print("compile OK; inspect comparisons:", dict(data.comparisons))
    for ver in ("2.0", "2.1"):
        ok, errs = validate(BAD_HASH, stix_version=ver, ret_errs=True)
        print("validate(%s) passed=%s errors=%s" % (ver, ok, errs))

    section("SYMPTOM 2b: duplicate qualifier type -- inspect dedupes strings only")
    p2 = Pattern21(DUP_QUAL)
    d2 = p2.inspect()
    print("compile OK; qualifiers summary:", sorted(d2.qualifiers))
    print("inspect reports no error (set of distinct qualifier strings)")
    for ver in ("2.0", "2.1"):
        ok, errs = validate(DUP_QUAL, stix_version=ver, ret_errs=True)
        print("validate(%s) passed=%s errors=%s" % (ver, ok, errs))

    section("SYMPTOM 2c: missing brackets -- compile raises, validator adds hint")
    try:
        TopLevelPattern(NO_BRACKETS)
        print("TopLevelPattern(...) compiled (unexpected)")
    except Exception as e:
        print("compile raises %s: %s" % (type(e).__name__, e))
    ok, errs = validate(NO_BRACKETS, stix_version="2.1", ret_errs=True)
    print("validate(2.1) passed=%s" % ok)
    for e in errs:
        print("  error:", e)

    section("VERSION WIRING: top-level Pattern is v20; validate default is 2.1")
    import stix2patterns
    import stix2patterns.pattern as pp
    print("stix2patterns.DEFAULT_VERSION =", stix2patterns.DEFAULT_VERSION)
    print("stix2patterns.pattern.Pattern ->", pp.Pattern.__module__)
    print("stix2patterns.v21.pattern.Pattern ->", Pattern21.__module__)


if __name__ == "__main__":
    symptom_1_accumulation()
    symptom_2_validation_gap()
