"""Error-class taxonomy for virtualization attempts.

Seeded from titiler-cmr-compatibility's `IncompatibilityReason` plus hypotheses
for VirtualiZarr-specific failure modes. Refined after the 50-collection pilot
by reading raw `error_message` values under the `OTHER` bucket.
"""

from __future__ import annotations

import re
from enum import StrEnum


class Bucket(StrEnum):
    """Failure-class buckets used by the report's taxonomy table.

    Seeded from titiler-cmr-compatibility's `IncompatibilityReason` plus
    hypothesized VirtualiZarr-specific failure modes. Refined after a pilot
    run by reading raw error messages that land in `OTHER`.
    """

    SUCCESS = "SUCCESS"
    NO_PARSER = "NO_PARSER"
    TIMEOUT = "TIMEOUT"
    FORBIDDEN = "FORBIDDEN"
    CANT_OPEN_FILE = "CANT_OPEN_FILE"
    GROUP_STRUCTURE = "GROUP_STRUCTURE"
    DECODE_ERROR = "DECODE_ERROR"
    VARIABLE_CHUNKS = "VARIABLE_CHUNKS"
    UNSUPPORTED_CODEC = "UNSUPPORTED_CODEC"
    UNSUPPORTED_FILTER = "UNSUPPORTED_FILTER"
    SHARDING_UNSUPPORTED = "SHARDING_UNSUPPORTED"
    COMPOUND_DTYPE = "COMPOUND_DTYPE"
    STRING_DTYPE = "STRING_DTYPE"
    NETWORK_ERROR = "NETWORK_ERROR"
    SAMPLE_INVALID = "SAMPLE_INVALID"
    AUTH_UNAVAILABLE = "AUTH_UNAVAILABLE"
    NOT_PREFETCHED = "NOT_PREFETCHED"
    ARCHIVED = "ARCHIVED"
    AMBIGUOUS_ARRAY_TRUTH = "AMBIGUOUS_ARRAY_TRUTH"
    CONFLICTING_DIM_SIZES = "CONFLICTING_DIM_SIZES"
    UNDEFINED_FILL_VALUE = "UNDEFINED_FILL_VALUE"
    EMPTY_DATASET = "EMPTY_DATASET"
    NON_UTF8_TEXT = "NON_UTF8_TEXT"
    DIMENSION_NAMES_MISMATCH = "DIMENSION_NAMES_MISMATCH"
    MISSING_DATA_REFERENCES = "MISSING_DATA_REFERENCES"
    NON_NUMERIC_ATTRIBUTE = "NON_NUMERIC_ATTRIBUTE"
    PARSER_ASSERTION = "PARSER_ASSERTION"
    OTHER = "OTHER"


SKIPPED_BY_OVERRIDE = "SkippedByOverride"
"""Synthetic ``*_error_type`` recorded when a collection override skips a phase.

Distinguishes "phase not attempted because the operator said so"
(``success=None`` plus this marker) from "phase not attempted because parsing
failed" (``success=None``, ``error_type=None``). Not a failure: aggregation
excludes it from failure buckets.
"""


# Ordered rules: first match wins. Each is (error_type_regex, message_regex, bucket).
# Pass None for a field to skip matching it.
_RULES: list[tuple[re.Pattern | None, re.Pattern | None, Bucket]] = [
    (re.compile(r"AuthUnavailable"), None, Bucket.AUTH_UNAVAILABLE),
    (re.compile(r"NoParserAvailable"), None, Bucket.NO_PARSER),
    (re.compile(r"SampleInvalid"), None, Bucket.SAMPLE_INVALID),
    (re.compile(r"NotPrefetched"), None, Bucket.NOT_PREFETCHED),
    # An object in an S3 archive tier: found by the HEAD check before a read,
    # or reported by S3 when one is read anyway. Ahead of the 403 rule, since
    # S3 answers such a read with a 403.
    (re.compile(r"ArchivedObject"), None, Bucket.ARCHIVED),
    (
        None,
        re.compile(r"InvalidObjectState|not valid for the object's access tier", re.I),
        Bucket.ARCHIVED,
    ),
    (re.compile(r"TimeoutError"), None, Bucket.TIMEOUT),
    # Type-based network rule: transport-level exception types are decisive
    # regardless of message text (a `ConnectionError` saying only
    # "Connection aborted." must not fall through to OTHER). The
    # message-based network rule at the end catches wrapped errors whose
    # type is generic but whose text names the transport failure.
    (
        re.compile(
            r"Connection(Error|Reset|Aborted|Refused)|BrokenPipe"
            r"|RemoteDisconnected|IncompleteRead|ProtocolError"
        ),
        None,
        Bucket.NETWORK_ERROR,
    ),
    # "403" is only decisive next to HTTP-ish context — a bare `403` matched
    # anywhere would also hit URLs and filenames ("…/403.nc") and feed false
    # positives into the consecutive-forbidden abort in the attempt loop.
    (
        None,
        re.compile(
            r"\(403\)|(?:status|code|error|http)\D{0,3}403|403 client error"
            r"|Forbidden|Unauthorized|AccessDenied",
            re.I,
        ),
        Bucket.FORBIDDEN,
    ),
    (
        None,
        re.compile(r"truth value of an array .* is ambiguous", re.I),
        Bucket.AMBIGUOUS_ARRAY_TRUTH,
    ),
    (
        None,
        re.compile(r"conflicting sizes for dimension", re.I),
        Bucket.CONFLICTING_DIM_SIZES,
    ),
    (
        None,
        re.compile(r"can't get fill value|fill value is undefined", re.I),
        Bucket.UNDEFINED_FILL_VALUE,
    ),
    (
        None,
        re.compile(r"variable[- ]length chunks|variable chunks", re.I),
        Bucket.VARIABLE_CHUNKS,
    ),
    (
        None,
        re.compile(r"codec.*(not supported|unknown|unsupported)", re.I),
        Bucket.UNSUPPORTED_CODEC,
    ),
    (
        None,
        re.compile(
            r"filter.*(not supported|unknown|unsupported)|filter pipeline element not supported",
            re.I,
        ),
        Bucket.UNSUPPORTED_FILTER,
    ),
    (None, re.compile(r"sharding.*not supported", re.I), Bucket.SHARDING_UNSUPPORTED),
    (None, re.compile(r"compound.*dtype|compound type", re.I), Bucket.COMPOUND_DTYPE),
    (None, re.compile(r"string.*dtype|dtype.*string", re.I), Bucket.STRING_DTYPE),
    (
        None,
        re.compile(r"not aligned with its parents|group structure", re.I),
        Bucket.GROUP_STRUCTURE,
    ),
    (
        None,
        re.compile(
            r"not a valid netCDF|valid HDF5|signature of|file signature not found",
            re.I,
        ),
        Bucket.CANT_OPEN_FILE,
    ),
    # Shortfalls seen running the HDF4 parser over NASA HDF4 granules. They
    # sit above the catch-all decode rule, which a UnicodeDecodeError's
    # message would otherwise match.
    (re.compile(r"^Empty(Dataset|DataTree)$"), None, Bucket.EMPTY_DATASET),
    (re.compile(r"^UnicodeDecodeError$"), None, Bucket.NON_UTF8_TEXT),
    (
        None,
        re.compile(r"dimension_names.*shape.*same number of dimensions", re.I),
        Bucket.DIMENSION_NAMES_MISMATCH,
    ),
    (
        re.compile(r"^KeyError$"),
        re.compile(r"^'data'$"),
        Bucket.MISSING_DATA_REFERENCES,
    ),
    (
        None,
        re.compile(r"invalid literal for (int|float)\(\)", re.I),
        Bucket.NON_NUMERIC_ATTRIBUTE,
    ),
    (re.compile(r"^AssertionError$"), None, Bucket.PARSER_ASSERTION),
    (
        None,
        re.compile(r"decode|can only convert an array of size 1", re.I),
        Bucket.DECODE_ERROR,
    ),
    (
        None,
        re.compile(r"ConnectionError|RemoteDisconnected|timed out reading", re.I),
        Bucket.NETWORK_ERROR,
    ),
]


def classify(error_type: str | None, error_message: str | None) -> Bucket:
    """Classify an attempt into a bucket. None/None => SUCCESS."""
    if error_type is None and error_message is None:
        return Bucket.SUCCESS
    etype = error_type or ""
    emsg = error_message or ""
    for type_re, msg_re, bucket in _RULES:
        if type_re and not type_re.search(etype):
            continue
        if msg_re and not msg_re.search(emsg):
            continue
        return bucket
    return Bucket.OTHER
