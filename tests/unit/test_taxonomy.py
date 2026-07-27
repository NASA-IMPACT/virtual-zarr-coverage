import pytest

from vzc.core.taxonomy import Bucket, classify


@pytest.mark.parametrize(
    "error_type,error_message,expected",
    [
        (
            "NoParserAvailable",
            "No VirtualiZarr parser registered for HDF4",
            Bucket.NO_PARSER,
        ),
        ("TimeoutError", "timed out after 60s", Bucket.TIMEOUT),
        ("PermissionError", "403 Forbidden", Bucket.FORBIDDEN),
        ("ClientError", "Unauthorized", Bucket.FORBIDDEN),
        ("RuntimeError", "An error occurred (403)", Bucket.FORBIDDEN),
        ("RuntimeError", "Client error with status 403", Bucket.FORBIDDEN),
        # A bare "403" inside a URL or filename is NOT a forbidden signal.
        ("FileNotFoundError", "no such object: s3://b/path/403.nc", Bucket.OTHER),
        (
            "OSError",
            "Unable to open file (not a valid HDF5 file)",
            Bucket.CANT_OPEN_FILE,
        ),
        ("ValueError", "signature of a valid netCDF4 file", Bucket.CANT_OPEN_FILE),
        (
            "NotImplementedError",
            "variable length chunks not supported",
            Bucket.VARIABLE_CHUNKS,
        ),
        ("NotImplementedError", "codec X not supported", Bucket.UNSUPPORTED_CODEC),
        (
            "NotImplementedError",
            "filter pipeline element not supported",
            Bucket.UNSUPPORTED_FILTER,
        ),
        ("KeyError", "'compound' dtype", Bucket.COMPOUND_DTYPE),
        ("TypeError", "dtype not supported: string", Bucket.STRING_DTYPE),
        (
            "AuthUnavailable",
            "earthaccess returned no S3 credentials",
            Bucket.AUTH_UNAVAILABLE,
        ),
        (
            "NotPrefetched",
            "granule not in cache: https://x.example/foo.nc — run `vzc prefetch` first.",
            Bucket.NOT_PREFETCHED,
        ),
        # Type-based network rule: transport exception types are decisive even
        # when the message matches nothing.
        ("ConnectionError", "Connection aborted.", Bucket.NETWORK_ERROR),
        ("ConnectionResetError", "peer reset connection", Bucket.NETWORK_ERROR),
        ("BrokenPipeError", "[Errno 32] Broken pipe", Bucket.NETWORK_ERROR),
        # Message-based network rule still catches wrapped transport errors.
        (
            "RuntimeError",
            "RemoteDisconnected('Remote end closed connection without response')",
            Bucket.NETWORK_ERROR,
        ),
        ("Exception", "who knows", Bucket.OTHER),
        (None, None, Bucket.SUCCESS),
        (
            "ValueError",
            "The truth value of an array with more than one element is ambiguous. Use a.any() or a.all()",
            Bucket.AMBIGUOUS_ARRAY_TRUTH,
        ),
        (
            "ValueError",
            "conflicting sizes for dimension 'y': length 18557 on '1' and length 37114 on {'y': '0', 'x': '0'}",
            Bucket.CONFLICTING_DIM_SIZES,
        ),
        (
            "RuntimeError",
            "Can't get fill value (fill value is undefined)",
            Bucket.UNDEFINED_FILL_VALUE,
        ),
        # Seen running VirtualiZarr's HDF4 parser over NASA HDF4 granules.
        ("EmptyDataset", "the file opened with no variables", Bucket.EMPTY_DATASET),
        ("EmptyDataTree", "no group holds a variable", Bucket.EMPTY_DATASET),
        (
            "UnicodeDecodeError",
            "'utf-8' codec can't decode byte 0x90 in position 80: invalid start byte",
            Bucket.NON_UTF8_TEXT,
        ),
        (
            "ValueError",
            "`dimension_names` and `shape` need to have the same number of dimensions.",
            Bucket.DIMENSION_NAMES_MISMATCH,
        ),
        ("KeyError", "'data'", Bucket.MISSING_DATA_REFERENCES),
        (
            "ValueError",
            "invalid literal for int() with base 10: 'NA'",
            Bucket.NON_NUMERIC_ATTRIBUTE,
        ),
        ("AssertionError", "", Bucket.PARSER_ASSERTION),
        (
            "OSError",
            "Unable to synchronously open file (file signature not found)",
            Bucket.CANT_OPEN_FILE,
        ),
        (
            "ArchivedObject",
            "object is in the DEEP_ARCHIVE_ACCESS tier",
            Bucket.ARCHIVED,
        ),
        # What S3 answers when an archived object is read without the check.
        (
            "GenericError",
            "InvalidObjectState: The operation is not valid for the object's access tier",
            Bucket.ARCHIVED,
        ),
        # A KeyError for anything else stays unclassified.
        ("KeyError", "'science'", Bucket.OTHER),
    ],
)
def test_classify(error_type, error_message, expected):
    assert classify(error_type, error_message) is expected
