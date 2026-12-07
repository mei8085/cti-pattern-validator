"""
Tests for complete duplicate time-window qualifier checking.

The check is shared by the STIX 2.0 and 2.1 validators and is scoped per
observation unit (a square-bracketed observation or a parenthesized group
of observations).  Every duplicate occurrence must be reported with its
category and the position of the affected observation segment, while
qualifier chains stacked across a parenthesis boundary remain valid.
"""

from antlr4 import CommonTokenStream, InputStream
import pytest

from stix2patterns.qualifier_check import DuplicateQualifierTypeError, QualType, find_duplicate_qualifiers
from stix2patterns.v21.grammars.STIXPatternLexer import STIXPatternLexer as V21Lexer
from stix2patterns.v21.grammars.STIXPatternParser import STIXPatternParser as V21Parser
from stix2patterns.validator import validate


def parse_tree(pattern, lexer_cls=V21Lexer, parser_cls=V21Parser):
    lexer = lexer_cls(InputStream(pattern))
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = parser_cls(stream)
    parser.removeErrorListeners()
    return parser.pattern()


# A rule with two independent duplicate spots (different categories and
# different observation units).
MULTI_DUP_PATTERN = (
    "[file:name = 'a'] WITHIN 5 SECONDS WITHIN 6 SECONDS AND "
    "[file:name = 'b'] REPEATS 2 TIMES REPEATS 3 TIMES"
)

# Layer-by-layer stacking across parenthesis boundaries: each layer is a
# different time window and must be accepted.
LAYERED_PATTERNS = [
    "([win-registry-key:key = 'hkey_local_machine\\\\foo\\\\bar'] REPEATS 2 TIMES) REPEATS 2 TIMES",
    "([file:name = 'a'] WITHIN 1 SECONDS) WITHIN 2 SECONDS",
    "(([file:name = 'a'] WITHIN 1 SECONDS) WITHIN 2 SECONDS) WITHIN 3 SECONDS",
    "([file:hashes.MD5 = '79054025255fb1a26e4bc422aef54eb4'] FOLLOWEDBY "
    "[win-registry-key:key = 'HKEY_LOCAL_MACHINE\\\\foo\\\\bar']) WITHIN 300 SECONDS",
    # Different categories on the same unit are not duplicates of each other.
    "[file:name = 'a'] REPEATS 2 TIMES WITHIN 3 SECONDS",
    "[network-traffic:dst_ref.type = 'domain-name' AND "
    "network-traffic:dst_ref.value = 'example.com'] REPEATS 5 TIMES WITHIN 1800 SECONDS",
]


@pytest.mark.parametrize("stix_version", ["2.0", "2.1"])
@pytest.mark.parametrize("pattern", LAYERED_PATTERNS)
def test_layered_qualifier_stacking_passes(stix_version, pattern):
    """Qualifiers stacked across parenthesis layers are separate windows."""
    passed, errors = validate(pattern, stix_version=stix_version, ret_errs=True)
    assert passed is True, errors


@pytest.mark.parametrize("stix_version", ["2.0", "2.1"])
def test_every_duplicate_in_a_rule_is_reported(stix_version):
    """All duplicate spots are returned, in source order, with positions."""
    passed, errors = validate(MULTI_DUP_PATTERN, stix_version=stix_version, ret_errs=True)

    assert passed is False
    dup_errors = [e for e in errors if "Duplicate qualifier type encountered" in e]
    assert dup_errors == [
        "FAIL: Duplicate qualifier type encountered: WITHIN at line 1:0",
        "FAIL: Duplicate qualifier type encountered: REPEATS at line 1:56",
    ]


@pytest.mark.parametrize("stix_version", ["2.0", "2.1"])
@pytest.mark.parametrize(
    "pattern,category,segment_position",
    [
        ("[file:name = 'a'] WITHIN 5 SECONDS WITHIN 6 SECONDS",
         "WITHIN", (1, 0)),
        ("([file:name = 'a'] REPEATS 2 TIMES REPEATS 3 TIMES)",
         "REPEATS", (1, 1)),
        ("([file:name = 'a']) WITHIN 5 SECONDS WITHIN 6 SECONDS",
         "WITHIN", (1, 0)),
        ("[file:name = 'a'] "
         "START t'2016-06-01T01:30:00.123Z' STOP t'2016-06-01T02:20:00.123Z' "
         "START t'2016-06-01T01:30:00.123Z' STOP t'2016-06-01T02:20:00.123Z'",
         "STARTSTOP", (1, 0)),
        # Duplicate qualifiers inside a parenthesized group are attributed
        # to the bracketed observation segment, not the outer group.
        ("([file:name = 'a'] WITHIN 1 SECONDS WITHIN 2 SECONDS)",
         "WITHIN", (1, 1)),
    ],
)
def test_duplicate_categories_and_segment_positions(
    stix_version, pattern, category, segment_position
):
    """The historical wording prefix is preserved and a location is appended."""
    line, column = segment_position
    expected_prefix = (
        "FAIL: Duplicate qualifier type encountered: %s at line %d:%d"
        % (category, line, column)
    )
    passed, errors = validate(pattern, stix_version=stix_version, ret_errs=True)
    assert passed is False
    dup_errors = [e for e in errors if "Duplicate qualifier type encountered" in e]
    assert len(dup_errors) == 1
    assert dup_errors[0] == expected_prefix
    # The downstream-recognizable wording must remain an exact prefix.
    assert dup_errors[0].startswith(
        "FAIL: Duplicate qualifier type encountered: " + category
    )


@pytest.mark.parametrize("stix_version", ["2.0", "2.1"])
def test_three_same_category_qualifiers_report_two_duplicates(stix_version):
    """Each occurrence after the first is a separate reported duplicate."""
    pattern = "[file:name = 'a'] WITHIN 1 SECONDS WITHIN 2 SECONDS WITHIN 3 SECONDS"
    passed, errors = validate(pattern, stix_version=stix_version, ret_errs=True)
    assert passed is False
    dup_errors = [e for e in errors if "Duplicate qualifier type encountered" in e]
    assert len(dup_errors) == 2
    assert all(
        e == "FAIL: Duplicate qualifier type encountered: WITHIN at line 1:0"
        for e in dup_errors
    )


@pytest.mark.parametrize("stix_version", ["2.0", "2.1"])
def test_multiline_segment_position_uses_segment_line(stix_version):
    """A segment on line 1 is located at line 1 even if a qualifier wraps."""
    pattern = "[file:name = 'a'] WITHIN 1 SECONDS\nWITHIN 2 SECONDS"
    passed, errors = validate(pattern, stix_version=stix_version, ret_errs=True)
    assert passed is False
    assert any(
        e == "FAIL: Duplicate qualifier type encountered: WITHIN at line 1:0"
        for e in errors
    )


def test_finder_reports_structured_findings_in_source_order():
    tree = parse_tree(MULTI_DUP_PATTERN)
    findings = find_duplicate_qualifiers(tree)

    assert [(f.qual_type, f.segment_line, f.segment_column) for f in findings] == [
        (QualType.WITHIN, 1, 0),
        (QualType.REPEATS, 1, 56),
    ]
    # The duplicate qualifier keywords themselves are located too.
    assert [(f.qualifier_line, f.qualifier_column) for f in findings] == [
        (1, 35),
        (1, 90),
    ]


def test_finder_flags_group_unit_duplicate():
    tree = parse_tree("([file:name = 'a']) WITHIN 5 SECONDS WITHIN 6 SECONDS")
    findings = find_duplicate_qualifiers(tree)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.qual_type is QualType.WITHIN
    assert (finding.segment_line, finding.segment_column) == (1, 0)
    assert (finding.qualifier_line, finding.qualifier_column) == (1, 37)


@pytest.mark.parametrize("pattern", LAYERED_PATTERNS)
def test_finder_finds_no_duplicates_for_layered_rules(pattern):
    tree = parse_tree(pattern)
    assert find_duplicate_qualifiers(tree) == []


def test_legacy_exception_wording_is_preserved():
    exc = DuplicateQualifierTypeError(QualType.WITHIN)
    assert str(exc) == "Duplicate qualifier type encountered: WITHIN"
    assert exc.qual_type is QualType.WITHIN


def test_v21_validator_reexports_legacy_names():
    # Backwards-compatible import surface for code that used the v21
    # validator's QualType / DuplicateQualifierTypeError.
    from stix2patterns.v21 import validator as v21_validator

    assert v21_validator.QualType is QualType
    assert v21_validator.DuplicateQualifierTypeError is DuplicateQualifierTypeError
