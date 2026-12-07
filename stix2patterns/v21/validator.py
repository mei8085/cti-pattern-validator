"""
Validates a user entered pattern against STIXPattern grammar.
"""

from antlr4 import CommonTokenStream, ParseTreeWalker

from . import object_validator
from ..exceptions import STIXPatternErrorListener
from ..qualifier_check import DuplicateQualifierTypeError, QualType, duplicate_qualifier_error_strings
from .grammars.STIXPatternLexer import STIXPatternLexer
from .grammars.STIXPatternListener import STIXPatternListener
from .grammars.STIXPatternParser import STIXPatternParser
from .inspector import InspectionListener


class ValidationListener(STIXPatternListener):
    """
    Legacy parse-tree listener for duplicate qualifier detection.

    This preserves the original, first-duplicate-only validation entry
    point for backward compatibility.  The validator itself uses
    :func:`stix2patterns.qualifier_check.find_duplicate_qualifiers`,
    which reports every duplicate on every observation unit together
    with the affected segment's position.
    """

    def __init__(self):
        self.__qual_types = None

    def __check_qualifier_type(self, qual_type):
        if self.__qual_types is not None:
            if qual_type in self.__qual_types:
                raise DuplicateQualifierTypeError(qual_type)
            else:
                self.__qual_types.add(qual_type)

    def exitObservationExpressionSimple(self, ctx):
        self.__qual_types = set()

    def exitObservationExpressionCompound(self, ctx):
        self.__qual_types = None

    def exitObservationExpressionWithin(self, ctx):
        self.__check_qualifier_type(QualType.WITHIN)

    def exitObservationExpressionRepeated(self, ctx):
        self.__check_qualifier_type(QualType.REPEATS)

    def exitObservationExpressionStartStop(self, ctx):
        self.__check_qualifier_type(QualType.STARTSTOP)


def run_validator(pattern):
    """
    Validates a pattern against the STIX Pattern grammar.  Error messages are
    returned in a list.  The test passed if the returned list is empty.
    """
    parseErrListener = STIXPatternErrorListener()

    lexer = STIXPatternLexer(pattern)
    # it always adds a console listener by default... remove it.
    lexer.removeErrorListeners()

    stream = CommonTokenStream(lexer)

    parser = STIXPatternParser(stream)

    # it always adds a console listener by default... remove it.
    parser.removeErrorListeners()
    parser.addErrorListener(parseErrListener)

    # To improve error messages, replace "<INVALID>" in the literal
    # names with symbolic names.  This is a hack, but seemed like
    # the simplest workaround.
    for i, lit_name in enumerate(parser.literalNames):
        if lit_name == u"<INVALID>":
            parser.literalNames[i] = parser.symbolicNames[i]

    tree = parser.pattern()

    # validate observed objects
    if len(parseErrListener.err_strings) == 0:
        inspection_listener = InspectionListener()
        ParseTreeWalker.DEFAULT.walk(inspection_listener, tree)
        patt_data = inspection_listener.pattern_data()

        # check objects
        obj_validator_results = object_validator.verify_object(patt_data)
        if obj_validator_results:
            parseErrListener.err_strings.extend(obj_validator_results)

        # check qualifiers.  Every duplicate on every observation unit is
        # reported (not just the first one), with the category and the
        # position of the affected observation segment.
        qual_errors = duplicate_qualifier_error_strings(tree)
        if qual_errors:
            parseErrListener.err_strings[0:0] = qual_errors

    return parseErrListener.err_strings
