# GitHub tracking

All feature groups have an issue linked in roadmap.json and FEATURE_INDEX.md. Keep BS IDs stable even if target versions change. GitHub issues carry implementation checklists, acceptance criteria, test requirements, dependency references and priority/type/component labels. Types are labels (native issue types are not assumed available).

## Initial setup

The issues are created. To create any missing release milestones, reconcile milestone assignments or update label configuration, use GitHub CLI access with repository write permission. Run from the repository root after authenticating with `gh auth login`:

```sh
python scripts/github_roadmap.py setup
```

The command is idempotent: it creates missing milestones (0.10.0 through 0.25.0 plus Future / Backlog), updates configured custom labels, and assigns each existing roadmap issue to its planned milestone. It does not create duplicate issues or close any issue. No due dates are assumed. To create and assign only the new 0.10.0 milestone, run `python scripts/github_roadmap.py setup 0.10.0`. Verify the result at [milestones](https://github.com/mreishman/BlendStead/milestones).

## Live tracking

- Work on an issue in the current release milestone only after its dependencies are complete or explicitly waived with a reason.
- Use sub-issues for larger epics as implementation approaches; link them back to the roadmap issue. Do not close the parent until all acceptance criteria and tests have evidence.
- Link PRs to the issue; use `Closes #N` only when the entire issue is completed. Use `Refs #N` for partial changes.
- Use GitHub state for live status. A closed issue is not automatically proof of verified completion: record evidence and update the reviewed roadmap snapshot and matching Markdown together.
- To export a live status snapshot (without modifying the reviewed roadmap), run `python scripts/github_roadmap.py snapshot`. To check a milestone for remaining open issues, run `python scripts/github_roadmap.py readiness 0.12.0`.
- For release notes, use `python scripts/github_roadmap.py notes 0.12.0` as a draft and review before publishing.
- Change a feature's target version in the canonical roadmap and matching specifications/index, then run setup to reconcile milestone assignments. Deferred cloud work belongs to Future / Backlog; it never gates local releases.
- Optional GitHub Projects board: create a board from GitHub's Projects UI, add the repository issues and configure Backlog, Ready, In progress, Testing and Done views. The CLI setup does not create a Projects board.

Run the existing roadmap pytest validation after edits. Do not expose GitHub credentials in roadmap files or logs.
