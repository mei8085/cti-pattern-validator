"""Verify the ingestion snippet documented in quoted-key-path-split.md."""
import json

from stix2patterns.v21.pattern import Pattern
from stix2patterns.inspector import INDEX_STAR, _string_literal_to_string


class _Tok:
    def __init__(self, text):
        self._t = text

    def getText(self):
        return self._t


def decode_string_literal(raw):
    return _string_literal_to_string(_Tok(raw))


def ingest(pattern_str):
    rows = []
    data = Pattern(pattern_str).inspect()
    for obj_type, comps in data.comparisons.items():
        for obj_path, op, value in comps:
            path_col = json.dumps([
                "*" if p is INDEX_STAR else p for p in obj_path
            ], ensure_ascii=False)
            if value.startswith("'") and value.endswith("'"):
                decoded = decode_string_literal(value)
            elif value.startswith("("):
                decoded = [
                    decode_string_literal(v)
                    for v in value[1:-1].split(",") if v
                ]
            elif value[:2] in ("h'", "b'", "t'"):
                decoded = value[2:-1]
            else:
                decoded = value
            rows.append((obj_type, path_col, op, decoded))
    return rows


H = "a" * 64
patterns = [
    "[x-custom:extension.'a.b' = 'v1']",
    r"[file-object:hashes.'sha\'256\\x' = '" + H + "']",
    r"[file-object:hashes.sha256x = '" + H + "']",
    "[network-traffic:dst_ref.value IN ('1.2.3.4', '5.6.7.8')]",
    "[artifact:payload_bin = h'deadbeef']",
    r"[email-message:subject = 'a\\b\'c']",
    "[file-object:a.b[*][1].'c-d' = 'x']",
]

for p in patterns:
    for row in ingest(p):
        print(row)
