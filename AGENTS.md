# kyushu-wx agent guide

This file contains the required rules to read before starting and links to the detailed procedures. Read the links relevant to the task before acting.

## Required rules

- Keep the user's chosen model and reasoning settings. That model does the work directly; do not delegate without an explicit request. For read-only independent review by a different model, follow the [review procedure](docs/agent_workflow.md#モデルの切り替えと独立レビュー).
- Stay within the request and acceptance criteria. Make the smallest fix that addresses a verified cause. Check past decisions and similar implementations against current code. Do not bundle unrelated fixes or changes to basic specifications.
- Implementers must not mark a review finding they are addressing as `Resolved` on their own. Resolve it only if the repository owner explicitly asks you to close that specific thread. Fixing, testing, and replying are separate from resolving the finding or approving the PR. See [handling review threads](docs/agent_workflow.md#レビュースレッドの扱い).
- Use only CodeRabbit's initial automatic review. Do not request another review by comment or manually, and do not incur charges. Preserve all applicable requirements for independent review, CI, approvals, and unresolved threads.
- Monitor only when explicitly asked. A request to check results means one check; updating a PR is not a reason to start monitoring. See [CI and external reviews](docs/agent_workflow.md#ci外部レビューの待機).
- Merging, production deployment, and publication outside a PR each require explicit authorization. Do not dismiss findings or weaken protection to get around a gate. See [completion and publication](docs/agent_workflow.md#完了と公開).
- Protect the user's changes. Do not perform a destructive operation without explicit authorization for the exact target. Do not reuse NavMate or MSM environments or deployment resources. See [workspaces and cleanup](docs/development_worktrees.md).

## Read by task

| Task | Source of truth |
| --- | --- |
| Investigation, validation, and PR completion | [Agent workflow](docs/agent_workflow.md), [test scope](docs/testing.md) |
| Weather values, timings, paper output, and display scope | [Weather product requirements](output/kyushu_weather_sector_requirements.md) |
| Adding, changing, moving, or reusing user-facing copy | [Copy review with Gemini](docs/ui_copy_review.md) |
| Acquisition, Workers, and Pages publication | [Production operations](production/README.md) |
| Writing PRs, issues, comments, or reports | [Writing standard and submission checklist](docs/writing-style.md) |
| Checking or updating reusable knowledge | [Knowledge index](docs/knowledge/INDEX.md), [recording procedure](docs/knowledge/README.md) |

When a repository's documentation and its existing code disagree, follow the conventions used in the existing code, and in your final reply point out each inconsistency you found between the documentation and the code.

Do not change specifications without approval.
