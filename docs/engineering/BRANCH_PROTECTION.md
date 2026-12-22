# Branch protection (Wave 3 process integrity)

Green CI is enforced on merge targets. Do not merge without required jobs.
Do not weaken protection. Do not add `continue-on-error` to required jobs.

## Protected branches

| Branch | Role |
|--------|------|
| `vibe/dent-mvp-a7e03e` | Default branch; PREVIEW PR base |
| `main` | Secondary merge target |

Settings applied (admin API, account `mirmhameedi-beep`):

- Required status checks: **strict** (branch must be up to date before merge)
- Dismiss stale pull request reviews: **on**
- Force pushes: **disabled**
- Branch deletions: **disabled**
- Enforce for admins: **on**
- Required approving review count: **0** (status checks are the gate; raise if desired)

## Required status check names

These match GitHub check names from `.github/workflows/ci.yml` (workflow name `CI`). Names are case-sensitive. Most required names match job IDs; `launch-slo` reports as `launch-slo (per-tool p95<15ms hard gate)`.

PR-blocking jobs (required):

1. `backend`
2. `physics-fast-core`
3. `backend-pr-correctness`
4. `durable-e2e`
5. `web-preview`
6. `container`
7. `web`
8. `app`
9. `launch-slo (per-tool p95<15ms hard gate)`

Not required (intentionally):

- `backend-slow` — schedule / `workflow_dispatch` only; must not block PRs

## Latest successful PR #11 check names (before Wave 2 land)

Observed on the latest successful CI run for `preview/physical-rock-web` → `vibe/dent-mvp-a7e03e`:

- Passed: `app`, `backend`, `container`, `web`, `web-preview`
- Skipped: `backend-slow`

Wave 2 jobs (`physics-fast-core`, `backend-pr-correctness`, `durable-e2e`) are required in protection and defined in local `ci.yml`; they bind to GitHub Actions (`app_id`) once they have run at least once on the repo.

## Re-apply / verify with `gh`

```bash
gh auth switch --user mirmhameedi-beep

# Inspect
gh api repos/mirmhameedi-beep/dent/branches/vibe/dent-mvp-a7e03e/protection
gh api repos/mirmhameedi-beep/dent/branches/main/protection

# Re-apply (never drop contexts already required)
gh api -X PUT repos/mirmhameedi-beep/dent/branches/vibe/dent-mvp-a7e03e/protection --input - <<'EOF'
{
  "required_status_checks": {
    "strict": true,
    "contexts": [
      "backend",
      "physics-fast-core",
      "backend-pr-correctness",
      "durable-e2e",
      "web-preview",
      "container",
      "web",
      "app",
      "launch-slo (per-tool p95<15ms hard gate)"
    ]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "dismiss_stale_reviews": true,
    "require_code_owner_reviews": false,
    "required_approving_review_count": 0
  },
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
EOF
```

Repeat the same payload for `main` if needed.

## UI path (founder)

1. GitHub → `mirmhameedi-beep/dent` → **Settings** → **Branches**
2. Edit rule for `vibe/dent-mvp-a7e03e` (and `main`)
3. Enable **Require status checks to pass before merging** and **Require branches to be up to date**
4. Add every name listed under “Required status check names” above
5. Enable **Dismiss stale pull request approvals when new commits are pushed**
6. Leave **Allow force pushes** and **Allow deletions** off
7. Prefer **Do not allow bypassing the above settings** (enforce admins)
)
