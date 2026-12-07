"""
Precise probe: exact obj_path elements, raw comparison values, and the
object_validator's hash-type derivation.
"""
from antlr4 import CommonTokenStream, ParseTreeWalker, InputStream

from stix2patterns.v21.grammars.STIXPatternLexer import STIXPatternLexer
from stix2patterns.v21.grammars.STIXPatternParser import STIXPatternParser
from stix2patterns.v21.inspector import InspectionListener
from stix2patterns.v21 import object_validator as ov21
from stix2patterns.inspector import INDEX_STAR

H64 = "a" * 64
PATTERNS = [
    # dotted quoted key vs two-level unquoted path
    "[x-custom:extension.'a.b' = 'v1']",
    "[x-custom:extension.a.b = 'v2']",
    # quoted key with escaped quote + backslash, and the "same-looking" plain key
    r"[file-object:hashes.'sha\'256\\x' = '" + H64 + "']",
    r"[file-object:hashes.sha256x = '" + H64 + "']",
    # both in one pattern on the same object
    r"[file-object:hashes.'sha\'256\\x' = '" + H64 + "' AND "
    r"file-object:hashes.sha256x = '" + ("b" * 64) + "']",
    # quoted value containing escapes, set literal, hex literal
    r"[email-message:subject = 'a\\b\'c']",
    "[network-traffic:dst_ref.value IN ('1.2.3.4', '5.6.7.8')]",
    "[artifact:payload_bin = h'deadbeef']",
    # quoted key that normalizes to the same hash selector as a plain key
    "[file-object:hashes.'SHA-256' = '" + H64 + "']",
    # an unrelated path merely containing the substring 'hashes'
    "[file-object:x_hashes_foo = '" + H64 + "']",
]


def inspect(pattern):
    lexer = STIXPatternLexer(InputStream(pattern))
    parser = STIXPatternParser(CommonTokenStream(lexer))
    tree = parser.pattern()
    listener = InspectionListener()
    ParseTreeWalker.DEFAULT.walk(listener, tree)
    return listener.pattern_data()


for p in PATTERNS:
    print("=" * 78)
    print("PATTERN:", p)
    data = inspect(p)
    for obj_type, comps in data.comparisons.items():
        for obj_path, op, value in comps:
            rendered = [
                "<INDEX_STAR>" if x is INDEX_STAR else x
                for x in obj_path
            ]
            print("  type      :", obj_type)
            print("  path list :", rendered)
            print("  joined('.'):", ".".join(
                x for x in rendered if x != "<INDEX_STAR>"))
            print("  op/value  :", op, "|", value)
            if "hashes" in obj_path:
                selector = obj_path[-1]
                if selector is not INDEX_STAR:
                    derived = selector.upper().replace("-", "").replace("'", "")
                    print("  hash selector (raw last element):", selector)
                    print("  -> normalized hash type          :", derived,
                          "known?", derived in ov21.HASHES_REGEX)
    errs = ov21.verify_object(data)
    if errs:
        print("  object_validator:", errs)
