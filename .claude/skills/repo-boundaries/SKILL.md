---
name: repo-boundaries
description: "Trigger: editing, committing, building, deploying or running write commands in any repo other than downloader (crud_bonds, reca, mcp_postgres, any path outside /home/jmt/dev/downloader). Hard rule on which repos may be touched."
license: MIT
metadata:
  author: "jmtruffa"
  version: "1.0"
---

## Activation Contract

Load BEFORE any action that would modify a repository other than `/home/jmt/dev/downloader`: editing or creating files, `git` commands that change state (checkout, commit, stash, reset, push), builds, deploys, migrations, or scripts that write inside that repo.

## Hard Rules

1. **`/home/jmt/dev/crud_bonds` is OFF LIMITS. Never modify it.** Not with approval-by-implication, not "just a comment", not to fix a bug found while diagnosing an ETL. Reading it to diagnose is fine. If a change is needed there, write it up as text (file, line, before/after, why) and hand it to the owner.
2. **Any repo other than `downloader` requires explicit, prior approval from the user for that specific change.** Ask first, name the repo and the files, then STOP and wait. Approval for one change does not cover the next one, and approval for one repo does not cover another.
3. **Diagnosing is not approval.** "Look at X", "launch agents to check X" or "fix ETL Y" never authorizes writes in another repo, even when the fix lives there.
4. Sub-agents inherit these rules: every delegated prompt that may reach another repo must say "read-only outside downloader".

## Why

On 2026-11-02 an assistant edited `crud_bonds` (the admin panel's health rules) while following up an ETL alert, without being asked. The user had to order an immediate revert. The panel is production and has its own owner and release process (`bump.sh` / `deploy.sh`).

## Allowed without asking

- Reading any repo (Read, `rg`, `git log`, `git diff`) to diagnose.
- Writing inside `/home/jmt/dev/downloader`, within the normal workflow of that repo.
