"""Ensure the machine-readable roadmap and human-readable specs agree."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _feature_section(feature):
    deps = ", ".join(f"`{d}`" for d in feature["dependencies"]) or "None"
    return "\n".join([
        f'### {feature["id"]} — {feature["title"]}', "",
        f'- Status: `{feature["status"]}` | Priority: `{feature["priority"]}` | Type: `{feature["kind"]}`',
        f"- Dependencies: {deps}", f'- Interfaces: {feature["interfaces"]}', "",
        "**Implementation requirements**", *["- " + s for s in feature["requirements"]], "",
        "**Acceptance criteria**", *["- " + s for s in feature["acceptance_criteria"]], "",
        "**Testing**", *["- " + s for s in feature["testing"]], "",
    ])


def test_roadmap_tracking():
    data = json.loads((ROOT / "roadmap.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    releases = data["releases"]
    features = data["features"]
    order = {r["version"]: i for i, r in enumerate(releases)}
    assert len(order) == len(releases)
    by_id = {f["id"]: f for f in features}
    assert len(by_id) == len(features)
    visiting, visited = set(), set()

    def visit(fid):
        assert fid not in visiting, f"Dependency cycle at {fid}"
        if fid in visited:
            return
        visiting.add(fid)
        for dep in by_id[fid]["dependencies"]:
            assert dep in by_id, f"Unknown dependency {dep}"
            assert order[by_id[dep]["target_version"]] <= order[by_id[fid]["target_version"]]
            visit(dep)
        visiting.remove(fid)
        visited.add(fid)

    for f in features:
        assert re.fullmatch(r"BS-\d{3,}", f["id"])
        assert f["target_version"] in order
        assert f["status"] in data["statuses"]
        assert f["priority"] in data["priorities"]
        assert f["kind"] in {"implementation", "feasibility"}
        assert f["requirements"] and f["acceptance_criteria"] and f["testing"] and f["interfaces"]
        assert all(isinstance(s, str) and s.strip() for key in ("requirements", "acceptance_criteria", "testing") for s in f[key])
        if f["status"] == "done":
            assert f.get("evidence"), f'{f["id"]} requires completion evidence'
        visit(f["id"])

    docs = ROOT / "roadmap"
    master = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    index = (docs / "FEATURE_INDEX.md").read_text(encoding="utf-8")
    expected_master, expected_index, seen = [], [], []
    future = (docs / "FUTURE.md").read_text(encoding="utf-8")
    for r in releases:
        version = r["version"]
        assert re.fullmatch(r"\d+\.\d+\.\d+", version)
        assert r["status"] in data["statuses"]
        deferred = r["status"] == "deferred"
        filename = "FUTURE.md" if deferred else version + ".md"
        doc = future if deferred else (docs / filename).read_text(encoding="utf-8")
        assert f'{version} — {r["title"]}' in doc
        assert r["objective"] in doc
        if not deferred:
            assert f'Status: `{r["status"]}`.' in doc
        scoped = [f for f in features if f["target_version"] == version]
        expected_master.append(f'| {version} | [{r["title"]}](roadmap/{filename}) | {r["status"]} | {len(scoped)} |')
        for f in scoped:
            assert _feature_section(f) in doc, f'Spec mismatch: {f["id"]}'
            seen.append(f["id"])
            deps = ", ".join(f["dependencies"]) or "—"
            expected_index.append(f'| {f["id"]} | [{f["title"]}]({filename}) | {version} | {f["priority"]} | {f["status"]} | {deps} |')
    assert [line for line in master.splitlines() if re.match(r"\| \d+\.\d+\.\d+ \|", line)] == expected_master
    feature_index, heading, _ = index.partition("\n## GitHub issue cross-reference\n")
    assert heading, "Missing GitHub issue cross-reference section"
    assert [line for line in feature_index.splitlines() if line.startswith("| BS-")] == expected_index
    actual = []
    for path in docs.glob("*.md"):
        actual.extend(re.findall(r"^### (BS-\d+) —", path.read_text(encoding="utf-8"), re.MULTILINE))
    assert sorted(actual) == sorted(seen)
    for section in ("principles", "release_gate"):
        for item in data[section]:
            assert "- " + item in master


def test_github_issue_references():
    data = json.loads((ROOT / "roadmap.json").read_text(encoding="utf-8"))
    features = data["features"]
    numbers = [f["github_issue"] for f in features]
    assert all(isinstance(n, int) and n > 0 for n in numbers)
    assert len(set(numbers)) == len(numbers)
    index = (ROOT / "roadmap/FEATURE_INDEX.md").read_text(encoding="utf-8")
    _, heading, cross_reference = index.partition("\n## GitHub issue cross-reference\n")
    assert heading, "Missing GitHub issue cross-reference section"
    expected_rows = []
    for f in features:
        n = f["github_issue"]
        assert f["github_issue_url"] == f"https://github.com/mreishman/BlendStead/issues/{n}"
        assert f["issue_type"] in {
            "feature", "research", "bug", "task", "epic", "documentation",
            "technical-debt", "security", "testing", "enhancement",
        }
        assert f'type: {f["issue_type"]}' in f["github_labels"]
        assert f'priority: {f["priority"]}' in f["github_labels"]
        expected = "Future / Backlog" if f["status"] == "deferred" else f["target_version"]
        assert f["github_milestone_target"] == expected
        expected_rows.append(f'| {f["id"]} | [#{n}]({f["github_issue_url"]}) | {expected} |')
    assert [line for line in cross_reference.splitlines() if line.startswith("| BS-")] == expected_rows
