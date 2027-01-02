"""Idempotent GitHub roadmap setup and read-only status reports (requires gh)."""
import argparse
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "mreishman/BlendStead"
BASE = f"repos/{REPO}"


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, encoding="utf-8")


def api(path, *args):
    return json.loads(gh("api", path, *args))


def pages(path):
    return [item for page in api(path, "--paginate", "--slurp") for item in page]


def load():
    return json.loads((ROOT / "roadmap.json").read_text(encoding="utf-8"))


def target(feature):
    return "Future / Backlog" if feature["status"] == "deferred" else feature["target_version"]


def milestones():
    return {m["title"]: m for m in pages(BASE + "/milestones?state=all&per_page=100")}


def setup(data, version=None):
    labels = json.loads((ROOT / "roadmap/github-labels.json").read_text(encoding="utf-8"))
    for name, style in labels.items():
        gh("label", "create", name, "--repo", REPO, "--force",
           "--color", style["color"], "--description", style["description"])
    existing = milestones()
    wanted = {r["version"]: r["title"] for r in data["releases"] if r["status"] != "deferred"}
    wanted["Future / Backlog"] = "Deferred features; no local release dependency."
    if version is not None:
        if version not in wanted:
            raise ValueError(f"Unknown milestone: {version}")
        wanted = {version: wanted[version]}
    scoped = [f for f in data["features"] if target(f) in wanted]
    for title, description in wanted.items():
        if title not in existing:
            existing[title] = api(BASE + "/milestones", "-X", "POST",
                                  "-f", f"title={title}", "-f", f"description={description}")
    for f in scoped:
        issue = api(f'{BASE}/issues/{f["github_issue"]}')
        if f'<!-- blendstead-roadmap: {f["id"]} -->' not in (issue.get("body") or ""):
            raise ValueError(f'Mismatched issue for {f["id"]}')
        desired = existing[target(f)]["number"]
        if (issue.get("milestone") or {}).get("number") != desired:
            api(f'{BASE}/issues/{f["github_issue"]}', "-X", "PATCH", "-F", f"milestone={desired}")
    print(f"Configured {len(wanted)} milestones for {len(scoped)} issues.")


def snapshot(data):
    issues = {i["number"]: i for i in pages(BASE + "/issues?state=all&per_page=100")
              if "pull_request" not in i}
    records = []
    for f in data["features"]:
        i = issues[f["github_issue"]]
        if f'<!-- blendstead-roadmap: {f["id"]} -->' not in (i.get("body") or ""):
            raise ValueError(f'Mismatched issue for {f["id"]}')
        records.append({"id": f["id"], "issue": i["number"], "state": i["state"],
                        "state_reason": i.get("state_reason"), "milestone": (i.get("milestone") or {}).get("title"),
                        "expected_milestone": target(f), "url": i["html_url"]})
    return records


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["setup", "snapshot", "readiness", "notes"])
    p.add_argument("version", nargs="?")
    args = p.parse_args()
    data = load()
    if args.command == "setup":
        setup(data, args.version)
        return
    records = snapshot(data)
    if args.command == "snapshot":
        print(json.dumps(records, indent=2))
        return
    if not args.version:
        p.error("version required")
    scoped = [r for r in records if r["expected_milestone"] == args.version]
    if not scoped:
        p.error("unknown or empty release")
    by_id = {f["id"]: f for f in data["features"]}
    if args.command == "notes":
        for r in scoped:
            if r["state"] == "closed" and r["state_reason"] == "completed":
                print(f'- {by_id[r["id"]]["title"]} (#{r["issue"]})')
        return
    outstanding = [r for r in scoped if r["state"] != "closed" or
                   r["state_reason"] != "completed" or r["milestone"] != args.version]
    for r in outstanding:
        print(f'Outstanding: {r["id"]} #{r["issue"]} ({r["state"]}; milestone={r["milestone"]})')
    print(f"{len(outstanding)} outstanding of {len(scoped)}; acceptance evidence requires review.")
    raise SystemExit(bool(outstanding))


if __name__ == "__main__":
    main()
