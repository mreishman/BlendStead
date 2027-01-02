# BlendStead development roadmap

Approved planning direction: advanced local render farm, Blender production management and external AI automation. The 0.10.0 release-hardening milestone precedes the worker-visibility work. Baseline releases 0.12.0–0.25.0 are flexible; 0.11.0 preserves earlier Workers-page plans. All target features remain planned unless evidence is recorded. No release dates are promised.

Architecture: [BLUEPRINT.md](BLUEPRINT.md). Canonical tracking: [roadmap.json](roadmap.json). Search by stable ID in the [feature index](roadmap/FEATURE_INDEX.md).

## Release overview

| Version | Theme | Status | Feature groups |
|---|---|---|---:|
| 0.10.0 | [Per-job worker OS and release hardening](roadmap/0.10.0.md) | planned | 11 |
| 0.11.0 | [Worker visibility](roadmap/0.11.0.md) | planned | 4 |
| 0.12.0 | [Farm intelligence](roadmap/0.12.0.md) | planned | 11 |
| 0.13.0 | [Scheduling and job control](roadmap/0.13.0.md) | planned | 8 |
| 0.14.0 | [Worker availability and outage recovery](roadmap/0.14.0.md) | planned | 4 |
| 0.15.0 | [Hardware optimization and restart recovery](roadmap/0.15.0.md) | planned | 5 |
| 0.16.0 | [Security foundations](roadmap/0.16.0.md) | planned | 5 |
| 0.17.0 | [Centralized farm management](roadmap/0.17.0.md) | planned | 4 |
| 0.18.0 | [Power and energy management](roadmap/0.18.0.md) | planned | 2 |
| 0.19.0 | [Storage and assets](roadmap/0.19.0.md) | planned | 3 |
| 0.20.0 | [Projects and revisions](roadmap/0.20.0.md) | planned | 3 |
| 0.21.0 | [Production automation](roadmap/0.21.0.md) | planned | 3 |
| 0.22.0 | [Advanced rendering and post-processing](roadmap/0.22.0.md) | planned | 4 |
| 0.23.0 | [Visual quality assurance](roadmap/0.23.0.md) | planned | 2 |
| 0.24.0 | [Intelligent automation and optional local AI](roadmap/0.24.0.md) | planned | 3 |
| 0.25.0 | [Local production readiness](roadmap/0.25.0.md) | planned | 2 |
| 0.26.0 | [Private remote workers](roadmap/FUTURE.md) | deferred | 1 |
| 0.27.0 | [Managed GCP rendering](roadmap/FUTURE.md) | deferred | 1 |
| 0.28.0 | [Advanced cloud and additional providers](roadmap/FUTURE.md) | deferred | 1 |
| 0.29.0 | [Non-Blender compute feasibility](roadmap/FUTURE.md) | deferred | 1 |
| 0.30.0 | [Final stabilization](roadmap/FUTURE.md) | deferred | 1 |
| 1.0.0 | [Stable release](roadmap/FUTURE.md) | deferred | 1 |

## Development principles

- Local-first, mixed-OS Blender render farm; optional cloud, optional local AI, no mandatory internet/cloud account at runtime beyond explicitly requested external downloads.
- Functionality, responsiveness, reliability and data integrity outrank cosmetic appearance. Prioritize practical local rendering, production workflows, visual QA and MCP automation. GCP and multi-cloud are deferred and never gate local releases.
- Use stable feature IDs; move target versions rather than renumber IDs. Minor releases add functionality, patch releases fix bugs; use alpha/beta for high-risk work. No release dates are committed.
- All releases: maintain documented mixed-version compatibility, additive/defaulted API fields and safe database migrations with backup/restore; explicitly gate unsupported features rather than silently ignoring restrictions.
- All releases: API, CLI, MCP and Blender add-on parity where applicable, scoped permissions, local overrides, clear error messages, accessible functional UI, release docs and verified packages.
- All releases: unit/integration tests, OS CI, representative real-Blender tests where feasible, regression and fault-injection tests; document measured vs untested hardware and performance. Test security and data integrity before release.
- Preserve accepted validated frames, immutable provenance and job generations; never silently overwrite or lower fidelity. Retry only missing/invalid outputs unless explicit revision requested.
- Remote updates and power management are opt-in, drain and flush by default; local controls override coordinator automation. Optional AI is advisory unless separately authorized; never auto-change quality.
- Feasibility features require evidence and a go/no-go decision; an unsupported prototype is not a shipped capability. Multi-user studio accounts, native public internet exposure, multiple coordinators, commercial editions and visual workflow node editor are not committed.

## Release gates

- All targeted features have acceptance criteria and tests with evidence; deferred or split work has an updated target/status.
- No critical security, data-loss or render correctness regressions; migrations and compatibility tested.
- Update README/API/client docs and release notes; package versions and tested artifacts follow existing CI release policy.
- Record measured performance and known limitations, distinguish hardware-specific untested configurations.

## Updating this roadmap

Edit roadmap.json and its matching Markdown specifications/index/overview together. Use stable feature IDs, track dependencies and statuses; add new minor releases if scope grows. Mark done only after acceptance criteria are verified (link evidence in a feature evidence field if available). Run `uv run pytest tests/unit/test_roadmap.py` to validate the tracking files; CI's existing pytest suite runs the same test.

The original phases 1–12 remain in BLUEPRINT.md as historical architecture and baseline context. In case of differing future target versions, this roadmap takes precedence. The 0.10.0 milestone tracks release hardening; the original release branch is not modified by this planning change.

## GitHub development tracking

All feature groups have linked [GitHub issues](https://github.com/mreishman/BlendStead/issues). GitHub is authoritative for implementation discussion and live issue state; the JSON is authoritative for stable IDs, specifications and dependency planning. The roadmap status is a reviewed planning snapshot, not an automatic assertion of completion. See [tracking guide](roadmap/GITHUB_TRACKING.md) for milestone setup, synchronization and release procedures.
