"""
Edge-case probe:
  A. value vs key unescape asymmetry
  B. which path fragments drive hash-algorithm selection
  C. collision demonstration when ingestion sanitizes keys itself
  D. MD6 regex anchoring weakness
"""
import re

from antlr4 import CommonTokenStream, ParseTreeWalker, InputStream

from stix2patterns.v21.grammars.STIXPatternLexer import STIXPatternLexer
from stix2patterns.v21.grammars.STIXPatternParser import STIXPatternParser
from stix2patterns.v21.inspector import InspectionListener
from stix2patterns.v21 import object_validator as ov
from stix2patterns.inspector import INDEX_STAR


def inspect(pattern):
    lexer = STIXPatternLexer(InputStream(pattern))
    parser = STIXPatternParser(CommonTokenStream(lexer))
    tree = parser.pattern()
    listener = InspectionListener()
    ParseTreeWalker.DEFAULT.walk(listener, tree)
    return listener.pattern_data()


print("### A. quoted KEY is unescaped; quoted VALUE stays raw ###")
p = r"[x-custom:'a\.b\'c' = 'x\\y\'z']"
for t, comps in inspect(p).comparisons.items():
    for path, op, value in comps:
        print("  key path elements :", path)
        print("  value (raw token)  :", value)

print()
print("### B. hash algorithm selection uses obj_path[-1], membership via 'hashes' in path ###")
cases = [
    "[file-object:hashes.MD5 = '" + "a" * 32 + "']",
    "[file-object:hashes.'sha-256' = '" + "a" * 64 + "']",
    "[x-custom:hashes[*] = '" + "a" * 64 + "']",          # last element is INDEX_STAR
    "[file-object:x_hashes_foo = '" + "a" * 64 + "']",    # substring match, no last-step selector
    "[file-object:hashes.'weird-algo' = '" + "a" * 64 + "']",  # unknown -> skipped
]
for c in cases:
    data = inspect(c)
    for t, comps in data.comparisons.items():
        for path, op, value in comps:
            last = path[-1]
            print("  pattern:", c)
            print("    path:", path, "| last is INDEX_STAR:", last is INDEX_STAR)
            if "hashes" in path and last is not INDEX_STAR:
                norm = last.upper().replace("-", "").replace("'", "")
                print("    normalized selector:", norm,
                      "-> recognized:", norm in ov.HASHES_REGEX)
    errs = ov.verify_object(data)
    print("    verify_object errors:", errs or "(none)")

print()
print("### C. ingestion-side sanitizer collision ###")
# What the inspector actually returns for two distinct properties:
p1 = r"[file-object:hashes.'sha\'256\\x' = '" + "a" * 64 + "']"
p2 = r"[file-object:hashes.sha256x = '" + "b" * 64 + "']"
paths = []
for c in (p1, p2):
    for t, comps in inspect(c).comparisons.items():
        for path, op, value in comps:
            paths.append(path)
print("  inspector paths (distinct):", paths)
# naive ingestion: join then strip quotes/backslashes
def naive_column(path):
    return "".join(path).replace("'", "").replace("\\", "").lower()
cols = [naive_column(p) for p in paths]
print("  after naive sanitize      :", cols, "-> collision:", cols[0] == cols[1])
# correct usage: keep the list, key columns per element
print("  list identity preserved   :", paths[0] != paths[1])

print()
print("### D. MD6 regex: only the whole alternative is anchored ###")
md6_re = ov.HASHES_REGEX["MD6"][0]
for sample in ("abc", "a" * 7, "a" * 32, "a" * 40):
    print(f"  re.match(MD6, {sample!r}) ->", bool(re.match(md6_re, sample)))
