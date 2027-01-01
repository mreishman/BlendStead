# Deferred / future releases

Not scheduled commitments. GCP, multi-cloud and non-Blender tasks are lower priority than local functionality; none are prerequisites for local readiness.

## 0.26.0 — Private remote workers

Extend the local farm over private networks without public exposure.

### BS-054 — Private VPN and location-aware remote workers

- Status: `deferred` | Priority: `low` | Type: `implementation`
- Dependencies: `BS-025`, `BS-027`, `BS-024`, `BS-022`
- Interfaces: Coordinator, worker, dashboard, API, docs

**Implementation requirements**
- Support explicit URLs over existing private VPNs such as WireGuard/Tailscale, worker locations, latency and transfer-aware scheduling, optional site-local caches.
- Manually provision remote/cloud VM as normal worker; require encrypted/authenticated transport, no public coordinator exposure or mandatory cloud dependencies.

**Acceptance criteria**
- An authorized remote worker can render and disconnect safely; unauthorized worker cannot enroll; local-only installation works unchanged.

**Testing**
- Private-network integration, latency/loss, auth and mixed-location tests.

## 0.27.0 — Managed GCP rendering

Optional manually approved cloud bursting; not a local-release dependency.

### BS-055 — Managed GCP cloud bursting

- Status: `deferred` | Priority: `low` | Type: `implementation`
- Dependencies: `BS-054`, `BS-031`, `BS-049`
- Interfaces: Optional provider module, dashboard, API, CLI/MCP

**Implementation requirements**
- Opt-in provider interface and GCP implementation for approved VM/GPU/region profiles, manually authorized provisioning, secure enrollment, quota/capacity handling and Spot interruption recovery.
- Estimate/report compute, network, disk and other costs; enforce instance/time/spend guardrails with explicit uncertainty, local-first job permissions, idle termination and emergency stop; reconcile orphan resources and clean up disks/IPs where owned.
- Use least-privilege cloud identity; no secrets in logs; benchmark reference outputs and real transfer costs before enabling.

**Acceptance criteria**
- A manually approved temporary VM renders eligible frames and is cleaned up after validated upload; failed provision and budget threshold stop new provisioning; no claim of guaranteed hard cloud spending cap.

**Testing**
- Mock provider lifecycle, quota, preemption, cost/cleanup and opt-in real GCP smoke tests.

## 0.28.0 — Advanced cloud and additional providers

Explore budget-aware autoscaling and provider portability.

### BS-056 — Multi-cloud and advanced autoscaling

- Status: `deferred` | Priority: `low` | Type: `feasibility`
- Dependencies: `BS-055`, `BS-014`, `BS-033`
- Interfaces: Optional provider module, API, dashboard

**Implementation requirements**
- Consider additional providers and automatic deadline/queue/budget-aware scaling only after GCP validation; preserve local-first opt-in and approved resource limits.
- Include startup/transfer time, cost and quality compatibility in provider choice; reconcile external changes.

**Acceptance criteria**
- Provider adapter tests prove interchangeable lifecycle; autoscaling cannot bypass explicit project budget or worker policies.

**Testing**
- Mock provider matrix, budget/race and capacity tests.

## 0.29.0 — Non-Blender compute feasibility

Research controlled task extensions without committing to arbitrary code execution.

### BS-057 — Non-Blender compute extension research

- Status: `deferred` | Priority: `low` | Type: `feasibility`
- Dependencies: `BS-040`, `BS-026`, `BS-027`
- Interfaces: Research

**Implementation requirements**
- Evaluate allowlisted, sandboxed upscaling, interpolation and image processing task adapters with explicit inputs/outputs and resource limits; do not expose arbitrary shell execution.
- Keep Blender as core product; decide separately whether implementation is worthwhile.

**Acceptance criteria**
- Threat model, isolated proof of concept and explicit go/no-go decision documented.

**Testing**
- Sandbox, resource and authorization prototype tests.

## 0.30.0 — Final stabilization

Optional additional stabilization milestone before 1.0.

### BS-058 — Optional final stabilization milestone

- Status: `deferred` | Priority: `low` | Type: `implementation`
- Dependencies: `BS-052`
- Interfaces: CI, docs

**Implementation requirements**
- Reassess unresolved compatibility, scale, UX and operational gaps; split releases as necessary rather than promising a date.

**Acceptance criteria**
- Document remaining gaps and evidence for 1.0 review.

**Testing**
- Regression and manual hardware matrix as applicable.

## 1.0.0 — Stable release

Consider after explicit production-readiness review; not a promised date.

### BS-059 — Stable release readiness review

- Status: `deferred` | Priority: `low` | Type: `implementation`
- Dependencies: `BS-052`
- Interfaces: CI, docs

**Implementation requirements**
- Review local reliability, installation, API contracts, upgrade/restore, documentation, security and supported OS/device matrix; define stable interfaces and migration policy.
- Cloud and non-Blender features are optional and not prerequisites for a stable local product.

**Acceptance criteria**
- Explicit maintainer approval with passing release criteria and documented limitations.

**Testing**
- Full release qualification matrix.

