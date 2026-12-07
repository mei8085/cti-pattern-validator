"""
Shared hash-digest validation test data and checks.

The same expectations must hold for both STIX 2.0 and STIX 2.1 patterns, so
the v20 and v21 test modules build their tests from the data in this module.

Expected behavior is derived from the STIX hash-algorithm vocabulary and the
length/character-set of each algorithm's digest -- not from any particular
implementation output:

1. Algorithm selectors that only differ by quotes, letter case or hyphens
   denote the same algorithm.  Legacy spellings and the wildcard selector
   (``file:hashes[*]``) must continue to be accepted.
2. Only equality comparisons (``=`` / ``!=``) against a complete digest are
   checked against the algorithm's digest format.  Every other form of hash
   comparison must not be rejected merely because its value does not look
   like a digest.
3. A given hash condition produces the same accept/reject verdict under
   STIX 2.0 and STIX 2.1.
4. However a hash condition is written, validation returns a verdict (an
   empty error list, or errors with reasons) and never raises an exception.
"""

from stix2patterns.validator import validate

# ---------------------------------------------------------------------------
# Digest reference data, keyed by the canonical HASHES_REGEX algorithm name.
# Lengths/character sets follow the STIX "hash-algorithm" vocabulary.
# ---------------------------------------------------------------------------

_HEX = "0123456789abcdef"
_HEX_UPPER = "ABCDEF0123456789"

# (canonical key, STIX vocabulary display spelling, digest length in hex chars)
HEX_ALGORITHMS = [
    ("MD5", "MD5", 32),
    ("MD6", "MD6", 32),          # MD6 allows 32/40/56/64/96/128 hex chars
    ("RIPEMD160", "RIPEMD-160", 40),
    ("SHA1", "SHA-1", 40),
    ("SHA224", "SHA-224", 56),
    ("SHA256", "SHA-256", 64),
    ("SHA384", "SHA-384", 96),
    ("SHA512", "SHA-512", 128),
    ("SHA3224", "SHA3-224", 56),
    ("SHA3256", "SHA3-256", 64),
    ("SHA3384", "SHA3-384", 96),
    ("SHA3512", "SHA3-512", 128),
    ("WHIRLPOOL", "WHIRLPOOL", 128),
]

# SSDEEP is not a hex digest: 1-128 chars from [a-zA-Z0-9/+:.]
SSDEEP_VALID = "192:WLD6+wASjM6x8rVvjT:WLDGwASjM6xrVvT"

# Every length accepted for an MD6 digest.
MD6_LENGTHS = (32, 40, 56, 64, 96, 128)


def _hex_digest(length, uppercase=False):
    alphabet = _HEX_UPPER if uppercase else _HEX
    return "".join(alphabet[i % len(alphabet)] for i in range(length))


# ---------------------------------------------------------------------------
# Requirement 1: selector spellings that denote the same algorithm
# ---------------------------------------------------------------------------

def _spelling_variants(key, display):
    """Grammar-legal selector spellings that must all denote one algorithm.

    The STIX pattern grammar only allows hyphens inside a quoted path step,
    so a hyphenated vocabulary name such as ``SHA-256`` is legal quoted
    (``'SHA-256'``) while its compact legacy form is legal as a bare
    identifier (``SHA256``).  Quote marks and letter case never change which
    algorithm is meant.
    """
    variants = [
        key,                 # bare compact identifier, canonical case
        key.lower(),         # bare compact identifier, lower case
        "'" + display + "'",          # quoted vocabulary spelling
        "'" + display.lower() + "'",  # quoted, lower case
        "'" + display.title() + "'",  # quoted, mixed case
    ]
    if key == display:
        # No hyphen: the canonical spelling is itself a legal bare identifier,
        # so exercise it quoted as well.
        variants.append("'" + key + "'")
        variants.append("'" + key.lower() + "'")
        variants.append("'" + key.title() + "'")
    return variants


# (pattern, selector used in the pattern) -- all must be accepted with a
# digest that is valid for the algorithm.
SPELLING_PASS_CASES = []
for key, display, length in HEX_ALGORITHMS:
    digest = _hex_digest(length)
    for selector in _spelling_variants(key, display):
        SPELLING_PASS_CASES.append(
            (
                "[file:hashes.{selector} = '{digest}']".format(
                    selector=selector, digest=digest,
                ),
                selector,
            )
        )

# SSDEEP has no hyphen, but its quote/case variants must still work.
for selector in ("SSDEEP", "'SSDEEP'", "ssdeep", "'ssdeep'", "Ssdeep",
                 "'Ssdeep'"):
    SPELLING_PASS_CASES.append(
        (
            "[file:hashes.{selector} = '{digest}']".format(
                selector=selector, digest=SSDEEP_VALID,
            ),
            selector,
        )
    )

# An invalid digest must be rejected no matter how the same algorithm is
# spelled -- normalization must not silently switch algorithms or skip checks.
SPELLING_FAIL_CASES = []
for key, display, length in HEX_ALGORITHMS:
    bad_digest = "z" * length  # correct length, illegal character set
    for selector in _spelling_variants(key, display):
        SPELLING_FAIL_CASES.append(
            (
                "[file:hashes.{selector} = '{digest}']".format(
                    selector=selector, digest=bad_digest,
                ),
                selector,
            )
        )

# Legacy / wildcard spellings: no specific algorithm is named, so no digest
# format check applies -- any quoted value must be accepted.
LEGACY_PASS_CASES = [
    "[file:hashes[*] = '8665c8d477534008b3058b72e2dae8ae']",
    "[file:hashes[*] = 'not-a-digest-at-all']",
    "[file:hashes[*] = '']",
    # Numeric index steps name no algorithm either; they must not crash or be
    # rejected based on digest format.
    "[file:hashes[0] = 'whatever']",
    "[file:hashes[1] = 'cead3f77f6cda6ec00f57d76c9a6879f']",
]

# ---------------------------------------------------------------------------
# Requirement 2: complete-digest equality comparisons are format-checked;
# every other comparison form is not.
# ---------------------------------------------------------------------------

VALID_DIGEST_PASS_CASES = []
for key, display, length in HEX_ALGORITHMS:
    digest = _hex_digest(length)
    VALID_DIGEST_PASS_CASES.append(
        "[file:hashes.{key} = '{digest}']".format(key=key, digest=digest)
    )
    # upper-case hex is equally valid
    VALID_DIGEST_PASS_CASES.append(
        "[file:hashes.{key} = '{digest}']".format(
            key=key, digest=_hex_digest(length, uppercase=True),
        )
    )

# MD6: every one of its accepted digest lengths.
for length in MD6_LENGTHS:
    VALID_DIGEST_PASS_CASES.append(
        "[file:hashes.MD6 = '{digest}']".format(
            digest=_hex_digest(length),
        )
    )

# SSDEEP valid values, including the 1-char minimum and the 128-char limit.
VALID_DIGEST_PASS_CASES.append(
    "[file:hashes.SSDEEP = '{digest}']".format(digest=SSDEEP_VALID)
)
VALID_DIGEST_PASS_CASES.append(
    "[file:hashes.SSDEEP = 'a']"
)
VALID_DIGEST_PASS_CASES.append(
    "[file:hashes.SSDEEP = '{digest}']".format(digest="a" * 128)
)

# A real-looking mixed-case MD5/SHA-256 pair, as analysts actually write them.
VALID_DIGEST_PASS_CASES.append(
    "[file:hashes.MD5 = 'cead3f77f6cda6ec00f57d76c9a6879f']"
)
VALID_DIGEST_PASS_CASES.append(
    "[file:hashes.'SHA-256' = "
    "'aec070645fe53ee3b3763059376134f058cc337247c978add178b6ccdfb0019f']"
)

# Malformed digests in an equality comparison must be rejected with a reason.
# Each entry is (pattern, digest value that should appear in the reason).
INVALID_DIGEST_FAIL_CASES = [
    # too short / too long / wrong character set, per algorithm
    ("[file:hashes.MD5 = 'f00']", "f00"),
    ("[file:hashes.MD5 = '{digest}']".format(digest="g" * 32), "g" * 32),
    ("[file:hashes.MD5 = '{digest}']".format(digest="a" * 31), "a" * 31),
    ("[file:hashes.MD5 = '{digest}']".format(digest="a" * 33), "a" * 33),
    ("[file:hashes.'SHA-256' = 'f00']", "f00"),
    ("[file:hashes.SHA256 = '{digest}']".format(digest="g" * 64), "g" * 64),
    ("[file:hashes.SHA256 = '{digest}']".format(digest="a" * 63), "a" * 63),
    ("[file:hashes.SHA256 = '{digest}']".format(digest="a" * 65), "a" * 65),
    ("[file:hashes.SHA1 = 'zzz']", "zzz"),
    ("[file:hashes.SHA1 = '{digest}']".format(digest="a" * 41), "a" * 41),
    ("[file:hashes.SHA224 = '{digest}']".format(digest="a" * 55), "a" * 55),
    ("[file:hashes.SHA384 = '{digest}']".format(digest="a" * 95), "a" * 95),
    ("[file:hashes.SHA512 = '{digest}']".format(digest="a" * 127), "a" * 127),
    ("[file:hashes.SHA3224 = '{digest}']".format(digest="a" * 55), "a" * 55),
    ("[file:hashes.SHA3256 = '{digest}']".format(digest="a" * 63), "a" * 63),
    ("[file:hashes.SHA3384 = '{digest}']".format(digest="a" * 95), "a" * 95),
    ("[file:hashes.SHA3512 = '{digest}']".format(digest="a" * 127), "a" * 127),
    ("[file:hashes.RIPEMD160 = '{digest}']".format(digest="a" * 39),
     "a" * 39),
    ("[file:hashes.WHIRLPOOL = '{digest}']".format(digest="a" * 127),
     "a" * 127),
    # MD6: an illegal character, and an unsupported length
    ("[file:hashes.MD6 = 'short']", "short"),
    ("[file:hashes.MD6 = '{digest}']".format(digest="a" * 35), "a" * 35),
    # anchors must cover the whole value: valid prefix + junk suffix
    ("[file:hashes.MD6 = '{digest}zzz']".format(digest="a" * 32),
     "{digest}zzz".format(digest="a" * 32)),
    ("[file:hashes.MD5 = '{digest}zz']".format(digest="a" * 32),
     "{digest}zz".format(digest="a" * 32)),
    # SSDEEP: illegal character, empty value, over-length value
    ("[file:hashes.SSDEEP = 'bad value!']", "bad value!"),
    ("[file:hashes.SSDEEP = '']", ""),
    ("[file:hashes.SSDEEP = '{digest}']".format(digest="a" * 129),
     "a" * 129),
    # an empty digest is never valid
    ("[file:hashes.MD5 = '']", ""),
]

# A digest that is valid for one algorithm must not satisfy another one:
# checks are per-algorithm, not a generic hex test.
CROSS_ALGORITHM_FAIL_CASES = [
    # 40-hex SHA-1 value offered as MD5
    ("[file:hashes.MD5 = '{digest}']".format(digest=_hex_digest(40)),
     _hex_digest(40)),
    # 32-hex MD5 value offered as SHA-256
    ("[file:hashes.SHA256 = '{digest}']".format(digest=_hex_digest(32)),
     _hex_digest(32)),
    # 64-hex SHA-256 value offered as SHA-512
    ("[file:hashes.SHA512 = '{digest}']".format(digest=_hex_digest(64)),
     _hex_digest(64)),
]

# != is still a complete-digest comparison: a malformed digest on either side
# of an equality operator is a malformed rule.
INEQUALITY_FAIL_CASES = [
    ("[file:hashes.MD5 != 'f00']", "f00"),
    ("[file:hashes.'SHA-256' != 'not-a-digest']", "not-a-digest"),
]
INEQUALITY_PASS_CASES = [
    "[file:hashes.MD5 != 'cead3f77f6cda6ec00f57d76c9a6879f']",
    "[file:hashes.'SHA-256' != "
    "'aec070645fe53ee3b3763059376134f058cc337247c978add178b6ccdfb0019f']",
]

# Non-equality comparison forms: their values are not complete digests, so a
# value that does not look like a digest must never cause a rejection.
NON_DIGEST_PASS_CASES = [
    "[file:hashes.SHA256 LIKE 'abc%']",
    "[file:hashes.SHA256 NOT LIKE 'abc%']",
    "[file:hashes.MD5 MATCHES '^[a-f0-9]{32}$']",
    "[file:hashes.MD5 NOT MATCHES '^[a-f0-9]{32}$']",
    "[file:hashes.MD5 IN ('f00', 'bar')]",
    "[file:hashes.MD5 NOT IN ('f00')]",
    "[file:hashes.SHA1 ISSUBSET 'whatever']",
    "[file:hashes.SHA1 NOT ISSUBSET 'whatever']",
    "[file:hashes.SHA1 ISSUPERSET 'whatever']",
    "[file:hashes.SHA1 NOT ISSUPERSET 'whatever']",
    "[file:hashes.MD5 > 'zzz']",
    "[file:hashes.MD5 < 'zzz']",
    "[file:hashes.MD5 >= 'zzz']",
    "[file:hashes.MD5 <= 'zzz']",
    "[file:hashes.MD5 NOT > 'zzz']",
]

# Hash conditions that are awkward but grammar-legal: validation must always
# return a verdict instead of raising on an unexpected value type.
ROBUSTNESS_PATTERNS = [
    "[file:hashes.MD5 = true]",
    "[file:hashes.MD5 = 123]",
    "[file:hashes[*] = true]",
    "[file:hashes[0] = 123]",
]

# Every hash pattern exercised above, collected so the no-exception and
# cross-version parity checks cover them all.
ALL_HASH_PATTERNS = []
ALL_HASH_PATTERNS.extend(case for case, _selector in SPELLING_PASS_CASES)
ALL_HASH_PATTERNS.extend(case for case, _selector in SPELLING_FAIL_CASES)
ALL_HASH_PATTERNS.extend(LEGACY_PASS_CASES)
ALL_HASH_PATTERNS.extend(VALID_DIGEST_PASS_CASES)
ALL_HASH_PATTERNS.extend(case for case, _digest in INVALID_DIGEST_FAIL_CASES)
ALL_HASH_PATTERNS.extend(case for case, _digest in CROSS_ALGORITHM_FAIL_CASES)
ALL_HASH_PATTERNS.extend(case for case, _digest in INEQUALITY_FAIL_CASES)
ALL_HASH_PATTERNS.extend(INEQUALITY_PASS_CASES)
ALL_HASH_PATTERNS.extend(NON_DIGEST_PASS_CASES)
ALL_HASH_PATTERNS.extend(ROBUSTNESS_PATTERNS)


# ---------------------------------------------------------------------------
# Checks, parameterized by STIX version
# ---------------------------------------------------------------------------

def build_hash_tests(stix_version):
    """Return pytest-style test functions bound to the given STIX version."""

    import pytest

    def run(pattern):
        # Requirement 4: validation must never raise; use ret_errs so a
        # failure becomes an assertion rather than a pipeline crash.
        return validate(
            pattern, stix_version=stix_version, ret_errs=True,
        )

    @pytest.mark.parametrize("pattern,_selector", SPELLING_PASS_CASES)
    def test_algorithm_spelling_variants_pass(pattern, _selector):
        passed, errors = run(pattern)
        message = "legacy/normalized spelling rejected: " + ", ".join(errors)
        assert passed is True, message
        assert errors == []

    @pytest.mark.parametrize("pattern,_selector", SPELLING_FAIL_CASES)
    def test_algorithm_spelling_variants_still_check_digest(pattern,
                                                            _selector):
        passed, errors = run(pattern)
        assert passed is False
        assert errors, "a malformed digest must be rejected with a reason"
        assert all(err.startswith("FAIL:") for err in errors)
        assert all("hash" in err for err in errors)

    @pytest.mark.parametrize("pattern", LEGACY_PASS_CASES)
    def test_legacy_and_wildcard_hash_conditions_pass(pattern):
        passed, errors = run(pattern)
        assert passed is True, (
            "legacy/wildcard hash condition was rejected: " + ", ".join(errors)
        )

    @pytest.mark.parametrize("pattern", VALID_DIGEST_PASS_CASES)
    def test_well_formed_digests_pass(pattern):
        passed, errors = run(pattern)
        assert passed is True, (
            "a valid digest was rejected: " + ", ".join(errors)
        )
        assert errors == []

    @pytest.mark.parametrize("pattern,digest", INVALID_DIGEST_FAIL_CASES)
    def test_malformed_digests_fail_with_reason(pattern, digest):
        passed, errors = run(pattern)
        assert passed is False
        assert errors, "rejection must include a reason"
        reason = errors[0]
        assert reason.startswith("FAIL:")
        # the reason names both the offending value and the algorithm
        assert digest in reason
        assert "hash" in reason

    @pytest.mark.parametrize("pattern,digest", CROSS_ALGORITHM_FAIL_CASES)
    def test_digest_length_is_checked_per_algorithm(pattern, digest):
        passed, errors = run(pattern)
        assert passed is False
        assert errors
        assert digest in errors[0]

    @pytest.mark.parametrize("pattern,digest", INEQUALITY_FAIL_CASES)
    def test_inequality_comparison_also_checks_digest(pattern, digest):
        passed, errors = run(pattern)
        assert passed is False
        assert errors and digest in errors[0]

    @pytest.mark.parametrize("pattern", INEQUALITY_PASS_CASES)
    def test_inequality_comparison_with_valid_digest_passes(pattern):
        passed, errors = run(pattern)
        assert passed is True
        assert errors == []

    @pytest.mark.parametrize("pattern", NON_DIGEST_PASS_CASES)
    def test_non_digest_comparison_forms_are_not_digest_checked(pattern):
        passed, errors = run(pattern)
        message = "non-digest form rejected as bad hash: " + ", ".join(errors)
        assert passed is True, message
        assert not any("hash" in err for err in errors)

    @pytest.mark.parametrize("pattern", ALL_HASH_PATTERNS)
    def test_hash_validation_never_raises(pattern):
        # Whatever the condition looks like, the caller always gets a verdict.
        try:
            passed, errors = run(pattern)
        except Exception as exc:  # pragma: no cover - failure path
            pytest.fail("validation raised %s: %s" % (
                type(exc).__name__, exc,
            ))
        assert isinstance(passed, bool)
        assert isinstance(errors, list)
        if not passed:
            assert errors, "a rejected rule must carry a reason"

    @pytest.mark.parametrize("pattern", ALL_HASH_PATTERNS)
    def test_verdict_matches_the_other_stix_version(pattern):
        other = "2.0" if stix_version == "2.1" else "2.1"
        passed_here, _ = run(pattern)
        passed_there, _ = validate(
            pattern, stix_version=other, ret_errs=True,
        )
        assert passed_here is passed_there, (
            "STIX %s and %s disagree on %s" % (
                stix_version, other, pattern,
            )
        )

    return [
        test_algorithm_spelling_variants_pass,
        test_algorithm_spelling_variants_still_check_digest,
        test_legacy_and_wildcard_hash_conditions_pass,
        test_well_formed_digests_pass,
        test_malformed_digests_fail_with_reason,
        test_digest_length_is_checked_per_algorithm,
        test_inequality_comparison_also_checks_digest,
        test_inequality_comparison_with_valid_digest_passes,
        test_non_digest_comparison_forms_are_not_digest_checked,
        test_hash_validation_never_raises,
        test_verdict_matches_the_other_stix_version,
    ]
