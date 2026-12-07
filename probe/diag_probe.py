"""
Diagnostic probe: feed representative STIX patterns through the v2.0/v2.1
InspectionListener and object validator, and print exactly what the library
hands back to an ingestion service.
"""
import sys

from antlr4 import CommonTokenStream, ParseTreeWalker, InputStream

from stix2patterns.v21.grammars.STIXPatternLexer import STIXPatternLexer
from stix2patterns.v21.grammars.STIXPatternParser import STIXPatternParser
from stix2patterns.v21.inspector import InspectionListener
from stix2patterns.v21 import object_validator as ov21
from stix2patterns.inspector import INDEX_STAR

PATTERNS = [
    # 1. extended property whose *name itself contains a dot*
    "[x-custom:extension.'a.b' = 'v1']",
    # 2. property name containing a single quote and a backslash
    r"[file-object:hashes.'sha\'256\\x' = 'd' * 64]",
    # 2b. same object, a normal-looking second property (collision case)
    r"[file-object:hashes.'sha\'256\\x' = 'a' * 64 AND "
    r"file-object:hashes.'sha256x' = 'b' * 64]",
    # 3. ordinary unquoted nested path (reference baseline)
    "[file-object:hashes.sha256 = 'c' * 64]",
    # 4. set/literal values, LIKE, MATCHES and a numeric value
    "[network-traffic:dst_ref.value IN ('1.2.3.4', '5.6.7.8')]",
    "[email-message:subject LIKE 'mal%']",
    "[email-message:subject MATCHES '^phish']",
    "[network-traffic:src_port = 443]",
    # 5. index steps incl. star
    "[artifact:payload_bin[1] = h'deadbeef']",
    "[file-object:extensions.'windows-pebinary-ext'.pe_type[*] = 'x']",
]


def inspect(pattern):
    lexer = STIXPatternLexer(InputStream(pattern))
    stream = CommonTokenStream(lexer)
    parser = STIXPatternParser(stream)
    tree = parser.pattern()
    listener = InspectionListener()
    ParseTreeWalker.DEFAULT.walk(listener, tree)
    return listener.pattern_data()


def show(path):
    return [
        "INDEX_STAR" if p is INDEX_STAR else repr(p)
        for p in path
    ]


for p in PATTERNS:
    print("=" * 78)
    print("PATTERN :", p)
    data = inspect(p)
    for obj_type, comps in data.comparisons.items():
        for obj_path, op, value in comps:
            print("  obj_type =", repr(obj_type))
            print("  obj_path =", show(obj_path), " (len=%d)" % len(obj_path))
            print("  op       =", repr(op))
            print("  value    =", repr(value), " type:", type(value).__name__)
    errs = ov21.verify_object(data)
    if errs:
        print("  object_validator errors:", errs)
