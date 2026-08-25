## What and why

<!-- What changed, and the problem it solves. Link the ADR if this introduced a
     real decision (docs/decisions.md). -->

## Verification

<!-- What you actually ran, and what it printed. "Should work" is not
     verification — this project has spent three slices removing claims that
     were never measured. -->

- [ ] `docker compose up -d` (the backend suite needs Redis)
- [ ] Backend: `pytest`, `ruff check app/`, `black --check app/`
- [ ] Frontend: `npm run lint`, `npm run type-check`, `npm test`, `npm run build`
- [ ] Docs updated in this PR — including `docs/CURRENT_STATE.md` if status,
      blockers, or a test/CI result moved

## Security

- [ ] Ran through [docs/SECURITY-CHECKLIST.md](../docs/SECURITY-CHECKLIST.md)
      for the sections this diff touches
- [ ] No secret, token, or credential in the diff or in a log line

## Fresh-context review

<!-- Re-read the diff as though someone else wrote it. -->

- [ ] Would a reviewer understand *why*, not just *what*, from the comments?
- [ ] Any accidental scope expansion — files changed that this PR didn't need?
- [ ] Anything left that only works because of local state (a running
      container, a stale `.next`, an uncommitted file)?

## Anything not done

<!-- Blocked, deferred, or unverifiable items. State them here rather than
     letting them be discovered later. Mark anything needing real
     infrastructure or broker credentials as "requires production
     verification". -->
