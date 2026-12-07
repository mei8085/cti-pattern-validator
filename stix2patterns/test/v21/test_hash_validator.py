"""
Hash-digest validation tests for STIX 2.1 patterns.

The test data and checks themselves live in hash_cases.py so that STIX 2.0
and STIX 2.1 are exercised by exactly the same conditions.
"""
from stix2patterns.test.hash_cases import build_hash_tests

for _test_func in build_hash_tests("2.1"):
    globals()[_test_func.__name__] = _test_func
