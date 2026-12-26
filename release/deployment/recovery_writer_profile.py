"""Immutable source material for the signed d3d25f59 Quote writer recovery review."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha1, sha256
import json
import lzma
from pathlib import Path
from types import MappingProxyType

SOURCE = "d3d25f5919c34efbe4a9c73385d8c7c984f0b363"
PROFILE_ID = "ship-staging13-d3d25f59-v1"
PACKET_PREFIX = b"REREPLY-ADOPT-STAGING-D3D25F59-V1\0"
NAMESPACE_QUERIES = (
    ("release/deployment", "release/staging", "frontend", "package.json", ".npmrc",
     "tsconfig.json", "jsconfig.json", ".github/workflows/ship.yml"),
    ("release/compat",),
    ("node_modules", "package-lock.json", "npm-shrinkwrap.json"),
)
MATERIAL_BYTES = 1765502
MANIFEST_SHA256 = "fd3e3e136606c238e310e592ff542fadc25b5c257011632765427425209ebf11"
CORPUS_SHA256 = "d173244508bd94928d6e015d7557e19d62abbe3a6a7d5901ef915489a5d4e4df"
_ROOT = Path(__file__).resolve().parent / "writer_profile"


class InvalidWriterProfile(ValueError):
    """The supplied material does not match the fixed source."""


def _require(condition):
    if not condition:
        raise InvalidWriterProfile("signed writer recovery profile differs")


@dataclass(frozen=True, slots=True)
class File:
    path: str
    mode: str
    size: int
    oid: str
    sha256: str

    def validate(self, raw):
        _require(type(raw) is bytes and len(raw) == self.size and sha256(raw).hexdigest() == self.sha256)
        git_header = b"blob " + str(len(raw)).encode("ascii") + b"\0"
        _require(sha1(git_header + raw).hexdigest() == self.oid)


def _fixed_file(path, size, digest):
    with path.open("rb") as fp:
        raw = fp.read(size + 1)
    _require(len(raw) == size and sha256(raw).hexdigest() == digest)
    return raw


@lru_cache(maxsize=1)
def _material():
    manifest = _fixed_file(_ROOT / "d3d25f59.json", 79894, MANIFEST_SHA256)
    value = json.loads(manifest)
    _require(set(value) == {"source", "files", "names"} and value["source"] == SOURCE)
    files = tuple(File(*row) for row in value["files"])
    _require(len(files) == len({f.path for f in files}) == len({f.sha256 for f in files}) == 78
             and all(f.mode == "100644" and 0 < f.size <= 4 * 1024 * 1024 for f in files)
             and sum(f.size for f in files) == MATERIAL_BYTES <= 8 * 1024 * 1024)
    names = value["names"]
    _require(tuple(map(len, names)) == (1088, 43, 0))
    paths = tuple(path for group in names for path in group)
    _require(len(set(paths)) == 1131 and {f.path for f in files} <= set(paths))
    listings = tuple(b"".join(path.encode("utf-8") + b"\0" for path in group) for group in names)
    _require(sum(map(len, listings)) == 56119 <= 65536)
    return files, listings


def _source(source):
    _require(type(source) is str and source == SOURCE)


def files(source):
    """Return the exact executable and configuration closure in its signed order."""
    _source(source)
    return _material()[0]


def validate(source, rows, namespaces):
    """Check both literal Git query results and original file bytes without executing them.

    Each caller supplies one capture. File rows carry (source, path, mode, bytes)
    and namespace rows carry (source, query operands, unmodified NUL-delimited bytes).
    """
    expected = files(source)
    _require(type(rows) is tuple and len(rows) == len(expected) and type(namespaces) is tuple and len(namespaces) == 3)
    for item, entry in zip(rows, expected, strict=True):
        _require(type(item) is tuple and len(item) == 4 and item[:3] == (SOURCE, entry.path, entry.mode))
        entry.validate(item[3])
    for item, operands, raw in zip(namespaces, NAMESPACE_QUERIES, _material()[1], strict=True):
        _require(type(item) is tuple and len(item) == 3 and type(item[0]) is str and item[0] == SOURCE
                 and type(item[1]) is tuple and item[1] == operands and type(item[2]) is bytes and item[2] == raw)


@lru_cache(maxsize=1)
def _originals():
    # The original files are inert bytes. Retain the bounded dictionary locally for
    # record replay even when the source repository or original job is unavailable.
    compressed = _fixed_file(_ROOT / "d3d25f59.xz", 332012, CORPUS_SHA256)
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 * 1024 * 1024)
    corpus = decoder.decompress(compressed, max_length=MATERIAL_BYTES + 1)
    _require(len(corpus) == MATERIAL_BYTES and decoder.eof and not decoder.unused_data)
    result, position = {}, 0
    for entry in files(SOURCE):
        raw = corpus[position:position + entry.size]
        entry.validate(raw)
        result[entry.sha256] = raw
        position += entry.size
    _require(position == len(corpus))
    return MappingProxyType(result)


def dictionary(source):
    _source(source)
    return _originals()
