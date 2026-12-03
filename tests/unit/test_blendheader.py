import gzip

import pytest

from blendstead_core.blendheader import (
    BlendHeaderError,
    parse_header,
    read_header,
    read_header_bytes,
)

BODY = b"\x00" * 200  # stand-in for the rest of the file


def zstd_compress(data: bytes) -> bytes:
    try:
        from compression import zstd

        return zstd.compress(data)
    except ImportError:
        import zstandard

        return zstandard.ZstdCompressor().compress(data)


@pytest.mark.parametrize(
    ("raw", "version", "pointer", "little"),
    [
        (b"BLENDER-v405", "4.5", 8, True),
        (b"BLENDER-v279", "2.79", 8, True),
        (b"BLENDER_v300", "3.0", 4, True),
        (b"BLENDER-V402", "4.2", 8, False),  # big-endian; 4.2 is written as 402
        (b"BLENDER-v410", "4.10", 8, True),
    ],
)
def test_legacy_header(raw, version, pointer, little):
    h = parse_header(raw + BODY)
    assert h.layout == "legacy"
    assert h.version == version
    assert h.pointer_size == pointer
    assert h.little_endian is little
    assert h.header_size == 12
    assert h.file_format_version is None


def test_large_header_blender_5():
    h = parse_header(b"BLENDER17-01v0500" + BODY)
    assert h.layout == "large"
    assert (h.major, h.minor) == (5, 0)
    assert h.version == "5.0"
    assert h.pointer_size == 8
    assert h.header_size == 17
    assert h.file_format_version == 1


def test_large_header_future_minor():
    assert parse_header(b"BLENDER17-01v0512" + BODY).version == "5.12"


@pytest.mark.parametrize("raw", [b"", b"PK\x03\x04hello", b"NOTBLEND-v405"])
def test_not_a_blend(raw):
    with pytest.raises(BlendHeaderError, match="not a .blend"):
        parse_header(raw)


def test_unknown_layout():
    with pytest.raises(BlendHeaderError, match="unrecognised"):
        parse_header(b"BLENDER??garbage")


@pytest.mark.parametrize("header", [b"BLENDER-v405", b"BLENDER17-01v0500"])
def test_zstd_compressed(header):
    h = read_header_bytes(zstd_compress(header + BODY * 50))
    assert h.compression == "zstd"
    assert h.version in ("4.5", "5.0")


def test_gzip_compressed():
    h = read_header_bytes(gzip.compress(b"BLENDER-v279" + BODY))
    assert h.compression == "gzip"
    assert h.version == "2.79"


def test_uncompressed_reports_none():
    assert read_header_bytes(b"BLENDER-v405" + BODY).compression == "none"


def test_corrupt_zstd():
    data = zstd_compress(b"BLENDER-v405" + BODY)
    with pytest.raises(BlendHeaderError, match="decompress"):
        read_header_bytes(data[:6] + b"\xff" * 20)


def test_read_header_from_file(tmp_path):
    path = tmp_path / "scene.blend"
    path.write_bytes(zstd_compress(b"BLENDER17-01v0500" + BODY))
    assert read_header(path).version == "5.0"
