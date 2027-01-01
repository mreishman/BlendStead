BlendStead 0.10.0 (development)

Jobs can now require a worker running Windows, macOS, or Linux. Any OS remains the default. This option is available in the dashboard, Blender add-on, CLI, API, and MCP tools. The scheduler holds restricted jobs until a compatible worker is available, and the job page explains the wait.

Packages include Python wheels and source archives, the Blender extension, portable applications, and Windows MSI, macOS PKG, Linux DEB and RPM installers. SHA256SUMS covers the attached files.

Automated coverage includes tests on Windows, macOS and Linux, package installation and coordinator-worker registration on each platform, native installer checks, and a Linux Blender render and tile comparison.

Manual hardware coverage was not supplied for this release. GPU rendering on Windows NVIDIA, Linux AMD or NVIDIA, and macOS Apple Silicon remains untested in the release process.
