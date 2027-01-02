# Feature index

Stable IDs are independent of release numbers. Source: [roadmap.json](../roadmap.json).

| ID | Feature | Target | Priority | Status | Dependencies |
|---|---|---|---|---|---|
| BS-066 | [Preserve documentation and synchronize the 0.10.0 branch](0.10.0.md) | 0.10.0 | high | planned | — |
| BS-067 | [Coordinator capability detection and safe mixed-version OS submission](0.10.0.md) | 0.10.0 | critical | planned | — |
| BS-068 | [OS-specific wait reasons for render, merge and encoding tasks](0.10.0.md) | 0.10.0 | high | planned | — |
| BS-069 | [Document render consistency limits of operating-system restrictions](0.10.0.md) | 0.10.0 | high | planned | — |
| BS-070 | [OS restriction regression and submission interface coverage](0.10.0.md) | 0.10.0 | high | planned | BS-067, BS-068 |
| BS-071 | [Verify upgrade from 0.9.0 to 0.10.0](0.10.0.md) | 0.10.0 | high | planned | BS-067 |
| BS-072 | [Validate documented TrueNAS SCALE coordinator deployment](0.10.0.md) | 0.10.0 | medium | planned | BS-066 |
| BS-073 | [Complete five-package PyPI publishing](0.10.0.md) | 0.10.0 | high | planned | — |
| BS-074 | [Release qualification and automated readiness checks](0.10.0.md) | 0.10.0 | high | planned | BS-066, BS-070, BS-071, BS-072, BS-073, BS-075, BS-076 |
| BS-075 | [Normalize line endings in the 0.10.0 changes](0.10.0.md) | 0.10.0 | low | planned | — |
| BS-076 | [Finalize 0.10.0 release notes and pull request evidence](0.10.0.md) | 0.10.0 | medium | planned | BS-066, BS-069 |
| BS-001 | [Worker BlendStead version](0.11.0.md) | 0.11.0 | high | planned | — |
| BS-002 | [Worker benchmarks and history](0.11.0.md) | 0.11.0 | high | planned | — |
| BS-003 | [Live worker telemetry](0.11.0.md) | 0.11.0 | high | planned | — |
| BS-077 | [Worker OS filters and job queue OS indicators](0.11.0.md) | 0.11.0 | medium | planned | — |
| BS-004 | [Frame provenance and durable statistics](0.12.0.md) | 0.12.0 | critical | planned | — |
| BS-005 | [Farm Statistics and queue forecast](0.12.0.md) | 0.12.0 | critical | planned | BS-002, BS-004 |
| BS-006 | [Dashboard responsiveness](0.12.0.md) | 0.12.0 | critical | planned | — |
| BS-007 | [Basic output validation](0.12.0.md) | 0.12.0 | critical | planned | BS-004 |
| BS-008 | [Worker compatibility warnings](0.12.0.md) | 0.12.0 | high | planned | BS-001 |
| BS-009 | [Storage and farm health overview](0.12.0.md) | 0.12.0 | high | planned | BS-004 |
| BS-010 | [Submission preflight](0.12.0.md) | 0.12.0 | high | planned | BS-005, BS-008, BS-009 |
| BS-060 | [MCP LAN discovery and connection resilience](0.12.0.md) | 0.12.0 | high | planned | BS-001 |
| BS-061 | [MCP live resources and bounded log access](0.12.0.md) | 0.12.0 | high | planned | BS-006, BS-060 |
| BS-078 | [Eligible worker preview during job submission](0.12.0.md) | 0.12.0 | high | planned | BS-010, BS-067, BS-068 |
| BS-079 | [Platform-specific project inspection feasibility](0.12.0.md) | 0.12.0 | medium | planned | — |
| BS-081 | [Multiple-file drag-and-drop uploads](0.12.0.md) | 0.12.0 | high | planned | BS-006 |
| BS-082 | [Background project downloads and worker cache prefetch](0.12.0.md) | 0.12.0 | high | planned | BS-006, BS-009 |
| BS-083 | [Progressive upload validation and early project preparation](0.12.0.md) | 0.12.0 | high | planned | BS-006, BS-082 |
| BS-086 | [Centralized Blender build download deduplication](0.12.0.md) | 0.12.0 | high | planned | BS-006, BS-009 |
| BS-087 | [Blender version management and download progress dashboard](0.12.0.md) | 0.12.0 | high | planned | BS-001, BS-003, BS-009, BS-086 |
| BS-011 | [Non-contiguous frames and scene selection](0.13.0.md) | 0.13.0 | critical | planned | BS-007 |
| BS-012 | [Editable jobs and configuration cloning foundation](0.13.0.md) | 0.13.0 | high | planned | BS-011, BS-004 |
| BS-013 | [Worker groups and assignment](0.13.0.md) | 0.13.0 | high | planned | BS-008 |
| BS-014 | [Performance-aware scheduling](0.13.0.md) | 0.13.0 | high | planned | BS-002, BS-005, BS-013 |
| BS-015 | [Failure diagnostics and bounded retry](0.13.0.md) | 0.13.0 | critical | planned | BS-007, BS-008, BS-013 |
| BS-062 | [MCP idempotent mutations and dry-run submissions](0.13.0.md) | 0.13.0 | critical | planned | BS-010, BS-012, BS-060 |
| BS-063 | [MCP bounded frame and tile preview payloads](0.13.0.md) | 0.13.0 | medium | planned | BS-007, BS-061 |
| BS-080 | [Detailed worker eligibility diagnostics](0.13.0.md) | 0.13.0 | medium | planned | BS-068, BS-078, BS-013 |
| BS-084 | [Concurrent background Blender scene inspection](0.13.0.md) | 0.13.0 | high | planned | BS-082, BS-083, BS-079 |
| BS-016 | [Worker profiles and recurring availability](0.14.0.md) | 0.14.0 | high | planned | BS-013 |
| BS-017 | [Idle, application and resource policies](0.14.0.md) | 0.14.0 | high | planned | BS-003, BS-016 |
| BS-018 | [Desktop tray controls](0.14.0.md) | 0.14.0 | medium | planned | BS-016, BS-017 |
| BS-019 | [Worker outage recovery and output spool](0.14.0.md) | 0.14.0 | critical | planned | BS-004, BS-007, BS-015 |
| BS-085 | [Resource-aware background project preparation policies](0.14.0.md) | 0.14.0 | high | planned | BS-082, BS-084, BS-016, BS-017, BS-086 |
| BS-020 | [Multi-GPU device allocation](0.15.0.md) | 0.15.0 | high | planned | BS-003, BS-013, BS-017 |
| BS-021 | [Memory-aware scheduling and configuration benchmarks](0.15.0.md) | 0.15.0 | high | planned | BS-014, BS-015, BS-020 |
| BS-022 | [Cross-platform reference rendering](0.15.0.md) | 0.15.0 | high | planned | BS-004, BS-007, BS-020 |
| BS-023 | [Coordinator restart and output reconciliation](0.15.0.md) | 0.15.0 | critical | planned | BS-019 |
| BS-024 | [Caching and bandwidth controls](0.15.0.md) | 0.15.0 | high | planned | BS-019, BS-014, BS-082, BS-085, BS-086, BS-087 |
| BS-025 | [Individual worker authentication](0.16.0.md) | 0.16.0 | critical | planned | BS-008 |
| BS-026 | [Granular API and MCP permissions](0.16.0.md) | 0.16.0 | critical | planned | BS-025 |
| BS-027 | [Audit history and secure command protocol](0.16.0.md) | 0.16.0 | critical | planned | BS-025, BS-026 |
| BS-064 | [MCP Streamable HTTP transport and scoped tool gating](0.16.0.md) | 0.16.0 | high | planned | BS-025, BS-026, BS-060 |
| BS-065 | [MCP structured contract suite and workflow prompts](0.16.0.md) | 0.16.0 | medium | planned | BS-061, BS-062, BS-064 |
| BS-088 | [Authenticated worker-to-worker artifact transfer foundation](0.16.0.md) | 0.16.0 | high | planned | BS-024, BS-025, BS-026, BS-027 |
| BS-028 | [Remote worker updates and rollback](0.17.0.md) | 0.17.0 | high | planned | BS-027, BS-023 |
| BS-029 | [Centralized configuration and diagnostics](0.17.0.md) | 0.17.0 | high | planned | BS-027, BS-016 |
| BS-030 | [Docker and TrueNAS deployment](0.17.0.md) | 0.17.0 | high | planned | BS-025 |
| BS-031 | [Backup, job snapshots and restoration](0.17.0.md) | 0.17.0 | critical | planned | BS-023, BS-027 |
| BS-089 | [Optional peer-assisted Blender and project archive distribution](0.17.0.md) | 0.17.0 | medium | planned | BS-082, BS-086, BS-087, BS-024, BS-088 |
| BS-032 | [Wake, sleep and shutdown](0.18.0.md) | 0.18.0 | high | planned | BS-016, BS-027 |
| BS-033 | [Energy-aware scheduling and estimates](0.18.0.md) | 0.18.0 | medium | planned | BS-014, BS-032, BS-004 |
| BS-034 | [Optional shared NAS transport](0.19.0.md) | 0.19.0 | high | planned | BS-024, BS-025, BS-031, BS-086, BS-087 |
| BS-035 | [Content-addressed assets and incremental uploads](0.19.0.md) | 0.19.0 | high | planned | BS-004, BS-024, BS-031 |
| BS-036 | [Project archive and storage lifecycle](0.19.0.md) | 0.19.0 | high | planned | BS-031, BS-035 |
| BS-037 | [Project collections and revisions](0.20.0.md) | 0.20.0 | high | planned | BS-004, BS-035, BS-036 |
| BS-038 | [Selective re-render and merged output revisions](0.20.0.md) | 0.20.0 | critical | planned | BS-011, BS-012, BS-037, BS-007 |
| BS-039 | [Presets, templates and batch submissions](0.20.0.md) | 0.20.0 | high | planned | BS-010, BS-012, BS-037 |
| BS-040 | [Job dependencies and production workflows](0.21.0.md) | 0.21.0 | high | planned | BS-037, BS-039, BS-023 |
| BS-041 | [Progressive render workflow](0.21.0.md) | 0.21.0 | high | planned | BS-040, BS-021 |
| BS-042 | [Simulation and baking feasibility](0.21.0.md) | 0.21.0 | medium | planned | BS-040, BS-035 |
| BS-043 | [Render passes, view layers and cameras](0.22.0.md) | 0.22.0 | high | planned | BS-038, BS-040 |
| BS-044 | [Distributed compositing feasibility](0.22.0.md) | 0.22.0 | medium | planned | BS-043, BS-040 |
| BS-045 | [Distributed sample rendering feasibility](0.22.0.md) | 0.22.0 | medium | planned | BS-022, BS-043 |
| BS-046 | [Advanced video and shot assembly](0.22.0.md) | 0.22.0 | high | planned | BS-038, BS-040 |
| BS-047 | [Visual and temporal quality checks](0.23.0.md) | 0.23.0 | high | planned | BS-007, BS-022, BS-038 |
| BS-048 | [Visual comparison and cross-worker review](0.23.0.md) | 0.23.0 | high | planned | BS-047, BS-022 |
| BS-049 | [Advanced diagnostics and safe recovery policies](0.24.0.md) | 0.24.0 | high | planned | BS-015, BS-023, BS-047, BS-026 |
| BS-050 | [Optional local AI and visual assistance](0.24.0.md) | 0.24.0 | medium | planned | BS-048, BS-049 |
| BS-051 | [Automation interface parity audit](0.24.0.md) | 0.24.0 | high | planned | BS-026, BS-040, BS-049 |
| BS-052 | [Scale, resilience and production readiness](0.25.0.md) | 0.25.0 | critical | planned | BS-006, BS-023, BS-031, BS-036, BS-049 |
| BS-053 | [Functional monitoring and mobile UI](0.25.0.md) | 0.25.0 | medium | planned | BS-005, BS-006, BS-009, BS-048 |
| BS-054 | [Private VPN and location-aware remote workers](FUTURE.md) | 0.26.0 | low | deferred | BS-025, BS-027, BS-024, BS-022 |
| BS-055 | [Managed GCP cloud bursting](FUTURE.md) | 0.27.0 | low | deferred | BS-054, BS-031, BS-049 |
| BS-056 | [Multi-cloud and advanced autoscaling](FUTURE.md) | 0.28.0 | low | deferred | BS-055, BS-014, BS-033 |
| BS-057 | [Non-Blender compute extension research](FUTURE.md) | 0.29.0 | low | deferred | BS-040, BS-026, BS-027 |
| BS-058 | [Optional final stabilization milestone](FUTURE.md) | 0.30.0 | low | deferred | BS-052 |
| BS-059 | [Stable release readiness review](FUTURE.md) | 1.0.0 | low | deferred | BS-052 |

## GitHub issue cross-reference

| Feature ID | Issue | Target milestone |
|---|---|---|
| BS-001 | [#4](https://github.com/mreishman/BlendStead/issues/4) | 0.11.0 |
| BS-002 | [#5](https://github.com/mreishman/BlendStead/issues/5) | 0.11.0 |
| BS-003 | [#6](https://github.com/mreishman/BlendStead/issues/6) | 0.11.0 |
| BS-004 | [#7](https://github.com/mreishman/BlendStead/issues/7) | 0.12.0 |
| BS-005 | [#8](https://github.com/mreishman/BlendStead/issues/8) | 0.12.0 |
| BS-006 | [#9](https://github.com/mreishman/BlendStead/issues/9) | 0.12.0 |
| BS-007 | [#10](https://github.com/mreishman/BlendStead/issues/10) | 0.12.0 |
| BS-008 | [#11](https://github.com/mreishman/BlendStead/issues/11) | 0.12.0 |
| BS-009 | [#12](https://github.com/mreishman/BlendStead/issues/12) | 0.12.0 |
| BS-010 | [#13](https://github.com/mreishman/BlendStead/issues/13) | 0.12.0 |
| BS-011 | [#14](https://github.com/mreishman/BlendStead/issues/14) | 0.13.0 |
| BS-012 | [#15](https://github.com/mreishman/BlendStead/issues/15) | 0.13.0 |
| BS-013 | [#16](https://github.com/mreishman/BlendStead/issues/16) | 0.13.0 |
| BS-014 | [#17](https://github.com/mreishman/BlendStead/issues/17) | 0.13.0 |
| BS-015 | [#18](https://github.com/mreishman/BlendStead/issues/18) | 0.13.0 |
| BS-016 | [#19](https://github.com/mreishman/BlendStead/issues/19) | 0.14.0 |
| BS-017 | [#20](https://github.com/mreishman/BlendStead/issues/20) | 0.14.0 |
| BS-018 | [#21](https://github.com/mreishman/BlendStead/issues/21) | 0.14.0 |
| BS-019 | [#22](https://github.com/mreishman/BlendStead/issues/22) | 0.14.0 |
| BS-020 | [#23](https://github.com/mreishman/BlendStead/issues/23) | 0.15.0 |
| BS-021 | [#24](https://github.com/mreishman/BlendStead/issues/24) | 0.15.0 |
| BS-022 | [#25](https://github.com/mreishman/BlendStead/issues/25) | 0.15.0 |
| BS-023 | [#26](https://github.com/mreishman/BlendStead/issues/26) | 0.15.0 |
| BS-024 | [#27](https://github.com/mreishman/BlendStead/issues/27) | 0.15.0 |
| BS-025 | [#28](https://github.com/mreishman/BlendStead/issues/28) | 0.16.0 |
| BS-026 | [#29](https://github.com/mreishman/BlendStead/issues/29) | 0.16.0 |
| BS-027 | [#30](https://github.com/mreishman/BlendStead/issues/30) | 0.16.0 |
| BS-028 | [#31](https://github.com/mreishman/BlendStead/issues/31) | 0.17.0 |
| BS-029 | [#32](https://github.com/mreishman/BlendStead/issues/32) | 0.17.0 |
| BS-030 | [#33](https://github.com/mreishman/BlendStead/issues/33) | 0.17.0 |
| BS-031 | [#34](https://github.com/mreishman/BlendStead/issues/34) | 0.17.0 |
| BS-032 | [#35](https://github.com/mreishman/BlendStead/issues/35) | 0.18.0 |
| BS-033 | [#36](https://github.com/mreishman/BlendStead/issues/36) | 0.18.0 |
| BS-034 | [#37](https://github.com/mreishman/BlendStead/issues/37) | 0.19.0 |
| BS-035 | [#38](https://github.com/mreishman/BlendStead/issues/38) | 0.19.0 |
| BS-036 | [#39](https://github.com/mreishman/BlendStead/issues/39) | 0.19.0 |
| BS-037 | [#40](https://github.com/mreishman/BlendStead/issues/40) | 0.20.0 |
| BS-038 | [#41](https://github.com/mreishman/BlendStead/issues/41) | 0.20.0 |
| BS-039 | [#42](https://github.com/mreishman/BlendStead/issues/42) | 0.20.0 |
| BS-040 | [#43](https://github.com/mreishman/BlendStead/issues/43) | 0.21.0 |
| BS-041 | [#44](https://github.com/mreishman/BlendStead/issues/44) | 0.21.0 |
| BS-042 | [#45](https://github.com/mreishman/BlendStead/issues/45) | 0.21.0 |
| BS-043 | [#46](https://github.com/mreishman/BlendStead/issues/46) | 0.22.0 |
| BS-044 | [#47](https://github.com/mreishman/BlendStead/issues/47) | 0.22.0 |
| BS-045 | [#48](https://github.com/mreishman/BlendStead/issues/48) | 0.22.0 |
| BS-046 | [#49](https://github.com/mreishman/BlendStead/issues/49) | 0.22.0 |
| BS-047 | [#50](https://github.com/mreishman/BlendStead/issues/50) | 0.23.0 |
| BS-048 | [#51](https://github.com/mreishman/BlendStead/issues/51) | 0.23.0 |
| BS-049 | [#52](https://github.com/mreishman/BlendStead/issues/52) | 0.24.0 |
| BS-050 | [#53](https://github.com/mreishman/BlendStead/issues/53) | 0.24.0 |
| BS-051 | [#54](https://github.com/mreishman/BlendStead/issues/54) | 0.24.0 |
| BS-052 | [#55](https://github.com/mreishman/BlendStead/issues/55) | 0.25.0 |
| BS-053 | [#56](https://github.com/mreishman/BlendStead/issues/56) | 0.25.0 |
| BS-054 | [#57](https://github.com/mreishman/BlendStead/issues/57) | Future / Backlog |
| BS-055 | [#58](https://github.com/mreishman/BlendStead/issues/58) | Future / Backlog |
| BS-056 | [#59](https://github.com/mreishman/BlendStead/issues/59) | Future / Backlog |
| BS-057 | [#60](https://github.com/mreishman/BlendStead/issues/60) | Future / Backlog |
| BS-058 | [#61](https://github.com/mreishman/BlendStead/issues/61) | Future / Backlog |
| BS-059 | [#62](https://github.com/mreishman/BlendStead/issues/62) | Future / Backlog |
| BS-060 | [#64](https://github.com/mreishman/BlendStead/issues/64) | 0.12.0 |
| BS-061 | [#65](https://github.com/mreishman/BlendStead/issues/65) | 0.12.0 |
| BS-062 | [#66](https://github.com/mreishman/BlendStead/issues/66) | 0.13.0 |
| BS-063 | [#67](https://github.com/mreishman/BlendStead/issues/67) | 0.13.0 |
| BS-064 | [#68](https://github.com/mreishman/BlendStead/issues/68) | 0.16.0 |
| BS-065 | [#69](https://github.com/mreishman/BlendStead/issues/69) | 0.16.0 |
| BS-066 | [#70](https://github.com/mreishman/BlendStead/issues/70) | 0.10.0 |
| BS-067 | [#71](https://github.com/mreishman/BlendStead/issues/71) | 0.10.0 |
| BS-068 | [#72](https://github.com/mreishman/BlendStead/issues/72) | 0.10.0 |
| BS-069 | [#73](https://github.com/mreishman/BlendStead/issues/73) | 0.10.0 |
| BS-070 | [#74](https://github.com/mreishman/BlendStead/issues/74) | 0.10.0 |
| BS-071 | [#75](https://github.com/mreishman/BlendStead/issues/75) | 0.10.0 |
| BS-072 | [#76](https://github.com/mreishman/BlendStead/issues/76) | 0.10.0 |
| BS-073 | [#77](https://github.com/mreishman/BlendStead/issues/77) | 0.10.0 |
| BS-074 | [#80](https://github.com/mreishman/BlendStead/issues/80) | 0.10.0 |
| BS-075 | [#78](https://github.com/mreishman/BlendStead/issues/78) | 0.10.0 |
| BS-076 | [#79](https://github.com/mreishman/BlendStead/issues/79) | 0.10.0 |
| BS-077 | [#81](https://github.com/mreishman/BlendStead/issues/81) | 0.11.0 |
| BS-078 | [#82](https://github.com/mreishman/BlendStead/issues/82) | 0.12.0 |
| BS-079 | [#83](https://github.com/mreishman/BlendStead/issues/83) | 0.12.0 |
| BS-080 | [#84](https://github.com/mreishman/BlendStead/issues/84) | 0.13.0 |
| BS-081 | [#85](https://github.com/mreishman/BlendStead/issues/85) | 0.12.0 |
| BS-082 | [#86](https://github.com/mreishman/BlendStead/issues/86) | 0.12.0 |
| BS-083 | [#87](https://github.com/mreishman/BlendStead/issues/87) | 0.12.0 |
| BS-084 | [#88](https://github.com/mreishman/BlendStead/issues/88) | 0.13.0 |
| BS-085 | [#89](https://github.com/mreishman/BlendStead/issues/89) | 0.14.0 |
| BS-086 | [#90](https://github.com/mreishman/BlendStead/issues/90) | 0.12.0 |
| BS-087 | [#91](https://github.com/mreishman/BlendStead/issues/91) | 0.12.0 |
| BS-088 | [#92](https://github.com/mreishman/BlendStead/issues/92) | 0.16.0 |
| BS-089 | [#93](https://github.com/mreishman/BlendStead/issues/93) | 0.17.0 |
