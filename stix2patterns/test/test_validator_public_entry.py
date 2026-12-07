"""
Tests for the first error reported by the public validation entry point.

The public entry point is ``stix2patterns.validator.run_validator``.  Per
``docs/usage.rst`` it can be called on any Python string and returns a list of
errors encountered while parsing the pattern.  Callers that decide whether a
rule may enter an alerting pipeline look only at the first error, so the
contracts covered here are:

* any string input produces a list of error strings (never an exception, an
  empty list only for a valid pattern);
* the first error refers to the earliest problem found in the pattern, and
  the remaining errors keep their relative source order (line then column);
* the "missing square brackets" hint is prepended *only* when the rule really
  lacks square brackets; syntax errors inside a bracketed rule keep their
  original line:column position and are never displaced by the hint;
* the 2.0 and 2.1 entry points each keep a consistent error aggregation and
  position contract of their own for the same rule;
* repeated calls are independent: processing another version, another kind of
  error, or an invalid rule first must not change a later first error, a later
  error order, or the result for a later valid rule.
"""

import re

import pytest

from stix2patterns.validator import DEFAULT_VERSION, run_validator, validate

VERSIONS = ("2.0", "2.1")

BRACKET_HINT = "FAIL: Error found at line 1:0. input is missing square brackets"

MSG_MISMATCH_FILE = "mismatched input 'file' expecting {'(', '['}"
MSG_EOF_EXPECT_START = "mismatched input '<EOF>' expecting {'(', '['}"
MSG_NO_VIABLE_FILE_DOT = "no viable alternative at input 'file.'"
MSG_MISMATCH_RBRACKET = (
    "mismatched input ']' expecting {IntNegLiteral, IntPosLiteral, "
    "FloatNegLiteral, FloatPosLiteral, HexLiteral, BinaryLiteral, "
    "StringLiteral, BoolLiteral, TimestampLiteral}"
)

# STIX 2.0's observation-expression rule does not know NOT/EXISTS, STIX 2.1's
# does.  Everything else in the two "expected tokens" lists is identical.
MSG_START_OF_EXPRESSION_20 = (
    "mismatched input ']' expecting {IdentifierWithoutHyphen, "
    "IdentifierWithHyphen, '('}"
)
MSG_START_OF_EXPRESSION_21 = (
    "mismatched input ']' expecting {'NOT', 'EXISTS', IdentifierWithoutHyphen, "
    "IdentifierWithHyphen, '('}"
)
MSG_EXTRA_LBRACK_20 = (
    "extraneous input '[' expecting {IdentifierWithoutHyphen, "
    "IdentifierWithHyphen, '('}"
)
MSG_EXTRA_LBRACK_21 = (
    "extraneous input '[' expecting {'NOT', 'EXISTS', IdentifierWithoutHyphen, "
    "IdentifierWithHyphen, '('}"
)

HASH_F00 = "FAIL: 'f00' is not a valid SHA-256 hash"
DUP_WITHIN = "FAIL: Duplicate qualifier type encountered: WITHIN"
DUP_REPEATS = "FAIL: Duplicate qualifier type encountered: REPEATS"
DUP_STARTSTOP = "FAIL: Duplicate qualifier type encountered: STARTSTOP"

DUPLICATE_WITHIN = "[file:size = 1280] WITHIN 5 SECONDS WITHIN 6 SECONDS"
DUPLICATE_WITHIN_HASH = (
    "[file:hashes.'SHA-256' = 'f00'] WITHIN 5 SECONDS WITHIN 6 SECONDS"
)
DUPLICATE_REPEATS_HASH = (
    "[file:hashes.'SHA-256' = 'f00'] REPEATS 2 TIMES REPEATS 3 TIMES"
)
DUPLICATE_STARTSTOP_HASH = (
    "[file:hashes.'SHA-256' = 'f00'] "
    "START t'2016-06-01T01:30:00.123Z' STOP t'2016-06-01T02:20:00.123Z' "
    "START t'2016-06-01T01:30:00.123Z' STOP t'2016-06-01T02:20:00.123Z'"
)
DUPLICATE_WITHIN_PARENTHESIZED = (
    "([file:size = 1280]) WITHIN 5 SECONDS WITHIN 6 SECONDS"
)


def err(line, column, message):
    """Build an error message exactly as STIXPatternErrorListener does."""
    return "FAIL: Error found at line {}:{}. {}".format(line, column, message)


POSITION_RE = re.compile(r"^FAIL: Error found at line (\d+):(\d+)\.")


def positions(errors):
    """Extract (line, column) pairs from position-bearing error messages."""
    return [
        tuple(int(group) for group in POSITION_RE.match(error).groups())
        for error in errors
        if POSITION_RE.match(error)
    ]


# Patterns which really lack square brackets.  The hint is expected first,
# followed by the parser's own errors, unchanged.
MISSING_BRACKET_CASES = [
    ("file:size = 1280", [err(1, 0, MSG_MISMATCH_FILE)]),
    ("(file:size = 1280)", [err(1, 1, MSG_MISMATCH_FILE)]),
    ("( ( file:size = 1280 ) )", [err(1, 4, MSG_MISMATCH_FILE)]),
    (" ( file:size = 1280 ) ", [err(1, 3, MSG_MISMATCH_FILE)]),
    ("\tfile:size = 1280", [err(1, 1, MSG_MISMATCH_FILE)]),
    ("\n file:size = 1280", [err(2, 1, MSG_MISMATCH_FILE)]),
    (" ", [err(1, 1, MSG_EOF_EXPECT_START)]),
    ("\t", [err(1, 1, MSG_EOF_EXPECT_START)]),
    ("\n", [err(2, 0, MSG_EOF_EXPECT_START)]),
    ("x", [err(1, 0, "mismatched input 'x' expecting {'(', '['}")]),
    ("]", [err(1, 0, "mismatched input ']' expecting {'(', '['}")]),
    ("()", [err(1, 1, "mismatched input ')' expecting {'(', '['}")]),
    ("file:hashes.'SHA-256' = 'f00'",
     [err(1, 0, MSG_MISMATCH_FILE)]),
]

# Bracketed rules with internal syntax errors: no hint may be prepended, and
# the parser's line:column positions must be reported as-is.
NO_HINT_CASES = [
    ("[file.size = 1280]", [err(1, 5, MSG_NO_VIABLE_FILE_DOT)]),
    (" [ file.size = ] ", [err(1, 7, MSG_NO_VIABLE_FILE_DOT)]),
    ("( ( [ file.size = ] ) )", [err(1, 10, MSG_NO_VIABLE_FILE_DOT)]),
    ("(\n[file.size = ])", [err(2, 5, MSG_NO_VIABLE_FILE_DOT)]),
    (" \n [ file.size = ]", [err(2, 7, MSG_NO_VIABLE_FILE_DOT)]),
    ("[file:size = ]", [err(1, 13, MSG_MISMATCH_RBRACKET)]),
    ("[file:size = 1280", [err(1, 17, "missing ']' at '<EOF>'")]),
    ("[file:size = 1280][file:size = ]",
     [err(1, 18, "mismatched input '[' expecting <EOF>")]),
    ("[foo:bar=1] within 2 seconds",
     [err(1, 12, "mismatched input 'within' expecting <EOF>")]),
    ("([file:size = ]) WITHIN 5 SECONDS", [err(1, 14, MSG_MISMATCH_RBRACKET)]),
    ("[file:hashes.'SHA-256' = 'f00']", [HASH_F00]),
    ("([file:size = 1280]) trailing",
     [err(1, 21, "extraneous input 'trailing' expecting <EOF>")]),
    ("([file:size = 1280]", [err(1, 19, "missing ')' at '<EOF>'")]),
]

# The same malformed rule may legitimately produce different messages in the
# two versions; what must not differ is each version's own contract.
VERSIONED_CASES = [
    ("[]", {
        "2.0": [err(1, 1, MSG_START_OF_EXPRESSION_20)],
        "2.1": [err(1, 1, MSG_START_OF_EXPRESSION_21)],
    }),
    (" []", {
        "2.0": [err(1, 2, MSG_START_OF_EXPRESSION_20)],
        "2.1": [err(1, 2, MSG_START_OF_EXPRESSION_21)],
    }),
    ("[[file:size = 1280]", {
        "2.0": [err(1, 1, MSG_EXTRA_LBRACK_20)],
        "2.1": [err(1, 1, MSG_EXTRA_LBRACK_21)],
    }),
]

# Multiple syntax errors in source order: the first error must be the earliest
# one, and later errors must not be reordered.
ORDERING_CASES = [
    ("[file.size = 1280] AND [file:size = ]", [
        err(1, 5, MSG_NO_VIABLE_FILE_DOT),
        err(1, 36, MSG_MISMATCH_RBRACKET),
    ]),
    ("[file:size = ] AND [file.size = 1280]", [
        err(1, 13, MSG_MISMATCH_RBRACKET),
        err(1, 24, MSG_NO_VIABLE_FILE_DOT),
    ]),
    ("[file.size = 1280]\n   [file:size = ]", [
        err(1, 5, MSG_NO_VIABLE_FILE_DOT),
        err(2, 3, "mismatched input '[' expecting <EOF>"),
    ]),
    # Object validation only runs when the parse is clean, so the hash error
    # must not appear when a later syntax error exists.
    ("[file:hashes.'SHA-256' = 'f00'] AND [file:size = ]", [
        err(1, 49, MSG_MISMATCH_RBRACKET),
    ]),
]

# Per-version error aggregation: 2.1 additionally reports duplicate qualifiers
# placed directly on an observation expression and prepends that diagnostic;
# 2.0 has no such check.  Duplicates on a parenthesized group are legal.
AGGREGATION_CASES = [
    (DUPLICATE_WITHIN, {
        "2.0": [],
        "2.1": [DUP_WITHIN],
    }),
    (DUPLICATE_WITHIN_HASH, {
        "2.0": [HASH_F00],
        "2.1": [DUP_WITHIN, HASH_F00],
    }),
    (DUPLICATE_REPEATS_HASH, {
        "2.0": [HASH_F00],
        "2.1": [DUP_REPEATS, HASH_F00],
    }),
    (DUPLICATE_STARTSTOP_HASH, {
        "2.0": [HASH_F00],
        "2.1": [DUP_STARTSTOP, HASH_F00],
    }),
    (DUPLICATE_WITHIN_PARENTHESIZED, {
        "2.0": [],
        "2.1": [],
    }),
]

VALID_CASES = [
    "[file:size = 1280]",
    " [file:size = 1280]",
    "( [ file:size = 1280 ] )",
    "([file:size = 1280]) WITHIN 5 SECONDS",
    "\n[file:size = 1280]",
    "[file:size = 1280] ",
    "[file:hashes.md5 = '79054025255fb1a26e4bc422aef54eb4']",
]

# Strings that are unusual but still strings; every one must yield a list.
ANY_STRING_CASES = [
    ("\x00", [BRACKET_HINT, err(1, 0, "mismatched input '\x00' expecting {'(', '['}")]),
    ("é", [BRACKET_HINT, err(1, 0, "mismatched input 'é' expecting {'(', '['}")]),
    ("日本語", [BRACKET_HINT, err(1, 0, "mismatched input '日' expecting {'(', '['}")]),
    ("﻿[file:size = 1280]",
     [BRACKET_HINT, err(1, 0, "extraneous input '﻿' expecting {'(', '['}")]),
    ("'", [BRACKET_HINT, err(1, 0, "mismatched input ''' expecting {'(', '['}")]),
    ("\\", [BRACKET_HINT, err(1, 0, "mismatched input '\\' expecting {'(', '['}")]),
]


def _build_expected():
    expected = {}
    for pattern, parser_errors in MISSING_BRACKET_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = [BRACKET_HINT] + parser_errors
    for pattern, errors in NO_HINT_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = list(errors)
    for pattern, errors_by_version in VERSIONED_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = list(errors_by_version[version])
    for pattern, errors in ORDERING_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = list(errors)
    for pattern, errors_by_version in AGGREGATION_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = list(errors_by_version[version])
    for pattern in VALID_CASES:
        for version in VERSIONS:
            expected[(pattern, version)] = []
    return expected


EXPECTED = _build_expected()


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,parser_errors", MISSING_BRACKET_CASES)
def test_missing_brackets_hint_comes_first(stix_version, pattern, parser_errors):
    """
    A rule which really lacks square brackets gets exactly one hint, at the
    very front; the parser's errors follow unchanged.
    """
    errors = run_validator(pattern, stix_version)

    assert errors, "a pattern without square brackets must not validate"
    assert errors[0] == BRACKET_HINT
    assert errors.count(BRACKET_HINT) == 1
    assert errors[1:] == parser_errors


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,expected_errors", NO_HINT_CASES)
def test_internal_errors_keep_their_position(stix_version, pattern, expected_errors):
    """
    Inside a bracketed rule there is no bracket hint, and the parser's
    line:column positions are reported unchanged, even when parens or
    whitespace precede the bracketed expression.
    """
    errors = run_validator(pattern, stix_version)

    assert BRACKET_HINT not in errors
    assert errors == expected_errors


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,errors_by_version", VERSIONED_CASES)
def test_each_version_keeps_its_own_syntax_messages(
        stix_version, pattern, errors_by_version):
    """
    The 2.0 and 2.1 entry points report version-specific syntax errors, each
    consistently for its own version.
    """
    assert run_validator(pattern, stix_version) == errors_by_version[stix_version]


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,expected_errors", ORDERING_CASES)
def test_first_error_is_the_earliest_and_order_is_kept(
        stix_version, pattern, expected_errors):
    """
    With several problems in one rule, the first error is the one the parser
    found earliest, and the list order matches source order.
    """
    errors = run_validator(pattern, stix_version)

    assert errors == expected_errors
    assert positions(errors) == sorted(positions(errors))
    assert positions(errors)[0] == min(positions(errors))


@pytest.mark.parametrize("stix_version", VERSIONS)
def test_positional_errors_are_never_out_of_order(stix_version):
    """
    Across all malformed inputs used in this module, any position-bearing
    errors stay in non-decreasing line:column order, so the first error can
    never point past a later one.
    """
    cases = MISSING_BRACKET_CASES + NO_HINT_CASES + ORDERING_CASES
    cases += [(p, None) for p in VALID_CASES]
    for pattern, _ in cases:
        errors = run_validator(pattern, stix_version)
        assert positions(errors) == sorted(positions(errors))


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,errors_by_version", AGGREGATION_CASES)
def test_each_version_aggregates_errors_consistently(
        stix_version, pattern, errors_by_version):
    """
    Error aggregation is version-specific but internally consistent: 2.1
    prepends its duplicate-qualifier diagnostic, 2.0 does not have it, and
    semantic (hash) errors are only appended after a clean parse.
    """
    assert run_validator(pattern, stix_version) == errors_by_version[stix_version]


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern", VALID_CASES)
def test_valid_pattern_returns_empty_list(stix_version, pattern):
    """
    A legal rule yields an empty list, whatever whitespace or enclosing parens
    it carries, so callers can let it through.
    """
    assert run_validator(pattern, stix_version) == []


def test_default_version_matches_stix_21_contract():
    """
    Omitting the version uses the default (2.1); the first error must be the
    2.1 one.
    """
    pattern = DUPLICATE_WITHIN

    assert run_validator(pattern) == EXPECTED[(pattern, "2.1")]
    assert run_validator(pattern, DEFAULT_VERSION) == EXPECTED[(pattern, "2.1")]


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.parametrize("pattern,expected_errors", ANY_STRING_CASES)
def test_any_string_returns_a_list_of_errors(
        stix_version, pattern, expected_errors):
    """
    Arbitrary string content (control characters, non-ASCII text, quotes,
    backslashes) is still handled as a string and yields a list, not an
    exception.
    """
    errors = run_validator(pattern, stix_version)

    assert isinstance(errors, list)
    assert errors == expected_errors
    assert all(isinstance(error, str) for error in errors)


@pytest.mark.parametrize("stix_version", VERSIONS)
@pytest.mark.xfail(
    strict=False,
    reason="brackets_check() raises UnboundLocalError on the empty string; "
           "this test encodes the documented contract (any string yields an "
           "error list) and will pass once the helper is fixed.  Production "
           "code is out of scope for this test task.",
)
def test_empty_string_returns_a_list_of_errors(stix_version):
    """
    The empty string is a string too: per the usage documentation the public
    entry point must return a list of errors for any Python string.  An empty
    rule has no square brackets, so the first error is the bracket hint at
    line 1:0, followed by the parser's premature-end-of-input error.

    KNOWN DEFECT: ``stix2patterns.helpers.brackets_check`` currently raises
    UnboundLocalError here because its loop variable is never assigned when
    there is nothing to iterate over, so this call returns no list at all.
    """
    expected = [
        BRACKET_HINT,
        err(1, 0, MSG_EOF_EXPECT_START),
    ]

    errors = run_validator("", stix_version)

    assert isinstance(errors, list)
    assert errors == expected


def test_same_rule_has_same_positions_in_both_versions():
    """
    Error aggregation and messages may legitimately differ between versions,
    but each version's position contract is consistent: for the same rule,
    where both versions report positions, those line:column positions are
    identical and stay in source order.
    """
    position_bearing_cases = [
        pattern for pattern, _ in VERSIONED_CASES
    ] + [pattern for pattern, _ in MISSING_BRACKET_CASES] + [
        pattern for pattern, _ in NO_HINT_CASES
    ] + [pattern for pattern, _ in ORDERING_CASES]

    for pattern in position_bearing_cases:
        errors_20 = run_validator(pattern, "2.0")
        errors_21 = run_validator(pattern, "2.1")

        positions_20 = positions(errors_20)
        positions_21 = positions(errors_21)

        assert positions_20 == sorted(positions_20)
        assert positions_21 == sorted(positions_21)
        if positions_20 and positions_21:
            # The first reported position is the earliest problem in the rule,
            # and it is not shifted by version-specific extra diagnostics.
            assert positions_20[0] == positions_21[0], pattern


# A sequence which deliberately mixes versions, error shapes and valid rules.
CALL_SEQUENCE = [
    ("[file.size = 1280]", "2.0"),
    (DUPLICATE_WITHIN_HASH, "2.1"),
    ("[file:size = 1280]", "2.1"),
    ("file:size = 1280", "2.0"),
    ("[file:size = ] AND [file.size = 1280]", "2.0"),
    (DUPLICATE_WITHIN, "2.0"),
    (DUPLICATE_WITHIN, "2.1"),
    ("[file:size = ]", "2.1"),
    ("[]", "2.0"),
    ("[]", "2.1"),
    ("[file:size = 1280]", "2.0"),
    ("[file:size = 1280]", "2.1"),
    ("[file:hashes.'SHA-256' = 'f00']", "2.1"),
    ("[file:size = 1280]", "2.0"),
    ("[file:size = 1280] ", "2.1"),
    ("( [ file:size = 1280 ] )", "2.0"),
    ("[file:size = 1280]", "2.1"),
]


def test_calls_do_not_share_parser_state():
    """
    Running the sequence repeatedly must always give the same results: an
    earlier call (other version, other error shape, or a valid rule) may not
    change a later first error, a later error order, or a later valid result.

    Every result is compared with the expectation for that same rule and
    version recorded independently above, so any leakage from the preceding
    call shows up as a mismatch.
    """
    for repeat in range(3):
        for pattern, stix_version in CALL_SEQUENCE:
            errors = run_validator(pattern, stix_version)
            assert errors == EXPECTED[(pattern, stix_version)], (
                "repeat {}: validating {!r} as STIX {} returned {} after "
                "earlier calls; expected {}".format(
                    repeat, pattern, stix_version, errors,
                    EXPECTED[(pattern, stix_version)]
                )
            )


def test_valid_rule_after_errors_is_still_valid():
    """
    A valid rule validated immediately after failing rules (from both
    versions) is still reported as valid, with an empty error list and no
    stale first error.
    """
    run_validator("[file:size = ]", "2.0")
    run_validator("file:size = 1280", "2.1")
    run_validator(DUPLICATE_WITHIN, "2.1")
    run_validator("[file.size = 1280]", "2.0")

    assert run_validator("[file:size = 1280]", "2.0") == []
    assert run_validator("[file:size = 1280]", "2.1") == []
    assert run_validator("[file:size = 1280] ") == []

    # And the first error of an invalid rule is unchanged right afterwards.
    assert run_validator("file:size = 1280", "2.0") == [BRACKET_HINT, err(
        1, 0, MSG_MISMATCH_FILE)]
    assert run_validator(DUPLICATE_WITHIN, "2.1") == [DUP_WITHIN]


@pytest.mark.parametrize("stix_version", VERSIONS)
def test_validate_wrapper_keeps_first_error_and_result(stix_version):
    """
    ``validate()`` is the pass/fail wrapper over ``run_validator()``.  Its
    returned error list must be the same list ``run_validator()`` reports (same
    first error, same order), and its pass/fail flag must agree with whether
    that list is empty - even when called after other rules and versions.
    """
    cases = MISSING_BRACKET_CASES + NO_HINT_CASES + [(p, []) for p in VALID_CASES]

    for pattern, parser_errors in cases:
        passed, errors = validate(
            pattern, stix_version=stix_version, ret_errs=True)

        expected = EXPECTED[(pattern, stix_version)]
        assert errors == expected
        assert passed is (len(expected) == 0)
        if errors:
            assert errors[0] == expected[0]
