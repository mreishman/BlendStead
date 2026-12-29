"""Package the same frozen directory that passed portable verification."""
import hashlib
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

BUNDLE = Path("build/frozen/blendstead")
OUT = Path("artifacts")


def windows(version):
    subprocess.run([".tools/wix.exe", "build", "ci/windows.wxs", "-arch", "x64",
                    "-d", f"Version={version}", "-d", f"BundleDir={BUNDLE.resolve()}",
                    "-wx8601", "-pdbtype", "none",
                    "-o", OUT / f"blendstead-{version}-x64.msi"], check=True)


def mac(version):
    subprocess.run(["pkgbuild", "--root", BUNDLE, "--identifier", "org.blendstead.suite",
                    "--version", version, "--install-location", "/opt/blendstead",
                    OUT / f"blendstead-{version}-{platform.machine()}.pkg"], check=True)


def linux(version):
    deb = Path("build/deb")
    shutil.copytree(BUNDLE, deb / "opt/blendstead", symlinks=True)
    (deb / "DEBIAN").mkdir()
    (deb / "DEBIAN/control").write_text(f"""Package: blendstead
Version: {version}
Architecture: amd64
Maintainer: BlendStead
Description: BlendStead local render farm
""")
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", deb,
                    OUT / f"blendstead-{version}-amd64.deb"], check=True)
    top = Path("build/rpm").resolve()
    top.mkdir()
    spec = top / "blendstead.spec"
    spec.write_text(f"""%global __os_install_post %{{nil}}
Name: blendstead
Version: {version}
Release: 1
Summary: BlendStead local render farm
License: GPL-3.0-or-later
AutoReqProv: no
%description
BlendStead coordinator, worker, CLI and MCP server.
%install
mkdir -p "%{{buildroot}}/opt"
cp -a "{BUNDLE.resolve()}" "%{{buildroot}}/opt/blendstead"
%files
/opt/blendstead
""")
    subprocess.run(["rpmbuild", "--define", f"_topdir {top}", "-bb", spec], check=True)
    rpm, = (top / "RPMS").rglob("*.rpm")
    shutil.copy2(rpm, OUT)


if __name__ == "__main__":
    {"win32": windows, "linux": linux, "darwin": mac}[sys.platform](os.environ["VERSION"])
    with (OUT / "SHA256SUMS").open("w", encoding="utf-8") as manifest:
        for file in sorted(OUT.iterdir()):
            if file.name != "SHA256SUMS":
                with file.open("rb") as stream:
                    print(hashlib.file_digest(stream, "sha256").hexdigest(), file.name, sep="  ", file=manifest)
