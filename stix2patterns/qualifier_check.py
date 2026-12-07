"""
Complete duplicate time-window qualifier checks for STIX 2.0 and 2.1.

The correlation engine derives an alert time window from the qualifiers
attached to an observation: ``WITHIN`` selects a sliding window,
``REPEATS`` a repetition count and ``START``/``STOP`` an explicit
interval.  A single observation unit -- either a square-bracketed
observation (``[ ... ]``) or a group of observations wrapped as a whole
in parentheses (``( ... )``) -- must not carry two qualifiers of the
same category, because the engine would have no way to decide which
window to use.

Qualifier chains stacked across a parenthesis boundary belong to
*different* observation units and are intentionally allowed.  For
example ``([a:b = 1] WITHIN 1 SECONDS) WITHIN 2 SECONDS`` first gives
the bracketed observation its own window and then gives the whole
parenthesized group an outer window; multi-level correlation rules have
always been expressed with such layer-by-layer stacking and must keep
passing.
"""

import enum

QualType = enum.Enum("QualType", "WITHIN REPEATS STARTSTOP")


class DuplicateQualifierTypeError(Exception):
    """
    Instances represent finding multiple qualifiers of the same type directly
    applied to an observation expression (i.e. not on some parenthesized group
    of which the observation expression is a member).
    """

    def __init__(self, qual_type):
        """
        Initialize this exception instance.

        :param qual_type: The qualifier type which was found to be duplicated.
            Must be a member of the QualType enum.
        """
        message = "Duplicate qualifier type encountered: " + qual_type.name

        super(DuplicateQualifierTypeError, self).__init__(message)

        self.qual_type = qual_type


class DuplicateQualifierFinding(object):
    """
    A single duplicate-qualifier occurrence found in a pattern.

    Each finding corresponds to one qualifier clause that repeats a
    category already present on the same observation unit.
    """

    def __init__(self, qual_type, segment_line, segment_column,
                 qualifier_line=None, qualifier_column=None):
        """
        :param qual_type: The duplicated qualifier category (QualType).
        :param segment_line: 1-based line of the observation segment the
            qualifier chain is attached to (the ``[`` or ``(`` token).
        :param segment_column: 0-based column of that segment's opening
            token on its line.
        :param qualifier_line: 1-based line of the duplicate qualifier
            keyword (``WITHIN``/``REPEATS``/``START``).
        :param qualifier_column: 0-based column of the duplicate qualifier
            keyword.
        """
        self.qual_type = qual_type
        self.segment_line = segment_line
        self.segment_column = segment_column
        self.qualifier_line = qualifier_line
        self.qualifier_column = qualifier_column

    @property
    def message(self):
        """
        The stable, downstream-recognizable error wording followed by
        the location of the offending observation segment.
        """
        return (
            "Duplicate qualifier type encountered: %s at line %d:%d"
            % (self.qual_type.name, self.segment_line, self.segment_column)
        )

    def __repr__(self):
        return (
            "DuplicateQualifierFinding(qual_type=%r, segment=%d:%d, "
            "qualifier=%s)"
            % (
                self.qual_type,
                self.segment_line,
                self.segment_column,
                "%d:%d" % (self.qualifier_line, self.qualifier_column)
                if self.qualifier_line is not None
                else None,
            )
        )


# Parse-tree context class name -> (qualifier category, accessor on the
# wrapper context returning the qualifier rule context whose start token
# is the qualifier keyword).  The generated STIX 2.0 and 2.1 grammars use
# the same context class names for these rules.
_QUALIFIER_WRAPPERS = {
    "ObservationExpressionWithinContext": (QualType.WITHIN, "withinQualifier"),
    "ObservationExpressionRepeatedContext": (QualType.REPEATS, "repeatedQualifier"),
    "ObservationExpressionStartStopContext": (
        QualType.STARTSTOP,
        "startStopQualifier",
    ),
}

# Context class names for the two kinds of observation units that qualify
# as a scope for duplicate detection.
_UNIT_CONTEXT_NAMES = (
    "ObservationExpressionSimpleContext",    # [ ... ]
    "ObservationExpressionCompoundContext",   # ( ... )
)


def _iter_parse_nodes(node):
    """Yield ``node`` and every descendant parse-tree node."""
    yield node
    children = getattr(node, "children", None)
    if children:
        for child in children:
            for descendant in _iter_parse_nodes(child):
                yield descendant


def find_duplicate_qualifiers(tree):
    """
    Find every duplicate qualifier in a parsed STIX pattern tree.

    The parse tree encodes a qualifier chain as nested wrapper nodes:
    ``Q_outer(Q_inner(<unit>, qualifier_inner), qualifier_outer)``.
    For each observation unit (a square-bracketed simple observation or a
    parenthesized compound group), the wrapper chain reached through the
    unit's parent links is exactly the set of qualifiers attached at that
    unit's own layer.  A category appearing more than once in that chain
    is a duplicate; every occurrence after the first one is reported so
    that a rule containing several independent problems (or three or more
    qualifiers on one unit) yields all of its findings at once.

    Chains separated by a parenthesis boundary are never merged: the
    inner bracketed observation and the outer parenthesized group are
    distinct units and are checked independently.

    :param tree: The root ``pattern`` context returned by the generated
        STIXPatternParser.
    :return: A list of DuplicateQualifierFinding instances, ordered by the
        source position of the duplicate qualifier clause.
    """
    findings = []

    for node in _iter_parse_nodes(tree):
        if type(node).__name__ not in _UNIT_CONTEXT_NAMES:
            continue

        # The context start token is the opening '[' or '(' of the unit.
        segment_line = node.start.line
        segment_column = node.start.column

        # Walk up through the qualifier wrappers directly stacked on this
        # unit.  The nearest wrapper is the innermost qualifier clause;
        # the chain is collected inner-first.
        chain = []
        parent = node.parentCtx
        while parent is not None and type(parent).__name__ in _QUALIFIER_WRAPPERS:
            chain.append(parent)
            parent = parent.parentCtx

        seen_counts = {}
        for wrapper in chain:
            qual_type, qualifier_accessor = _QUALIFIER_WRAPPERS[
                type(wrapper).__name__
            ]
            count = seen_counts.get(qual_type, 0) + 1
            seen_counts[qual_type] = count

            if count > 1:
                qualifier_context = getattr(wrapper, qualifier_accessor)()
                keyword_token = qualifier_context.start
                findings.append(
                    DuplicateQualifierFinding(
                        qual_type,
                        segment_line,
                        segment_column,
                        keyword_token.line,
                        keyword_token.column,
                    )
                )

    # Report in source order of the offending qualifier clauses so that
    # reviewers see the problems top-to-bottom even when nested groups are
    # involved.
    findings.sort(
        key=lambda finding: (
            finding.qualifier_line if finding.qualifier_line is not None else 0,
            finding.qualifier_column
            if finding.qualifier_column is not None
            else 0,
            finding.segment_line,
            finding.segment_column,
        )
    )

    return findings


def duplicate_qualifier_error_strings(tree):
    """
    Return ready-to-append validator error strings for all duplicates.

    Each string keeps the historical ``FAIL: Duplicate qualifier type
    encountered: <CATEGORY>`` wording that downstream audit scripts match
    on, and appends the location of the affected observation segment.
    """
    return ["FAIL: " + finding.message for finding in find_duplicate_qualifiers(tree)]
