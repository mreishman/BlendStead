import pytest

from blendstead_coordinator.db import make_engine
from blendstead_coordinator.manifest import (
    BlenderManifest,
    ManifestError,
    parse_listing,
    parse_sha256_file,
)
from conftest import (
    LISTING_45,
    MIRROR_A,
    MIRROR_B,
    PRIMARY,
    SHA_459,
    FakeClock,
    FakeWeb,
)


def manifest(web, sources):
    return BlenderManifest(make_engine(":memory:"), sources=sources, fetch=web, clock=FakeClock())


def test_parse_listing_with_sizes():
    builds = {b[0]: b for b in parse_listing(LISTING_45)}
    assert builds["blender-4.5.9-windows-x64.zip"] == (
        "blender-4.5.9-windows-x64.zip", "4.5.9", "windows", "x64", 399051129,
    )
    assert len(builds) == 4  # the .sha256 link is not a build


def test_parse_sha256_file():
    assert parse_sha256_file(f"{SHA_459}  blender-4.5.9-windows-x64.zip\n")[
        "blender-4.5.9-windows-x64.zip"
    ] == SHA_459


def test_pick_newest_patch_and_exact():
    m = manifest(FakeWeb([PRIMARY]), [PRIMARY])
    assert m.pick_version("4.5") == "4.5.9"
    assert m.pick_version("4.5.8") == "4.5.8"
    with pytest.raises(ManifestError, match="not in the release folder"):
        m.pick_version("4.5.1")


def test_resolve_from_blender_org_is_trusted():
    web = FakeWeb([PRIMARY])
    build = manifest(web, [PRIMARY, MIRROR_A]).resolve("4.5", "windows", "x64")
    assert build.version == "4.5.9"
    assert build.sha256 == SHA_459
    assert build.size == 399051129
    assert build.urls[0] == PRIMARY + "Blender4.5/blender-4.5.9-windows-x64.zip"
    assert not any(MIRROR_A in u for u in web.requests)


def test_falls_back_to_mirror_and_requires_second_mirror():
    web = FakeWeb([MIRROR_A, MIRROR_B])  # blender.org unreachable
    build = manifest(web, [PRIMARY, MIRROR_A, MIRROR_B]).resolve("4.5", "windows", "x64")
    assert build.sha256 == SHA_459
    assert build.urls[0].startswith(MIRROR_A)
    assert any(u.startswith(MIRROR_B) and u.endswith(".sha256") for u in web.requests)


def test_single_mirror_cannot_confirm_checksum():
    web = FakeWeb([MIRROR_A])
    with pytest.raises(ManifestError, match="no second mirror"):
        manifest(web, [PRIMARY, MIRROR_A, MIRROR_B]).resolve("4.5", "windows", "x64")


def test_mirrors_disagreeing_is_an_error():
    web = FakeWeb([MIRROR_A])
    web.add(MIRROR_B, sha_file=f"{'c' * 64}  blender-4.5.9-windows-x64.zip\n")
    with pytest.raises(ManifestError, match="disagree"):
        manifest(web, [PRIMARY, MIRROR_A, MIRROR_B]).resolve("4.5", "windows", "x64")


def test_missing_platform():
    m = manifest(FakeWeb([PRIMARY]), [PRIMARY])
    with pytest.raises(ManifestError, match="no macos-x64 build"):
        m.resolve("4.5", "macos", "x64")


def test_listing_is_cached():
    web = FakeWeb([PRIMARY])
    m = manifest(web, [PRIMARY])
    m.pick_version("4.5")
    m.pick_version("4.5")
    assert web.requests.count(PRIMARY + "Blender4.5/") == 1
