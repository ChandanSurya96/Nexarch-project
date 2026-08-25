# Security Checklist

**Last verified: 2026-08-24**

**Purpose:** the per-change checks to run before merging anything that touches
auth, tokens, secrets, or user data. This document owns the **per-change**
question — "is this specific diff safe?". [security.md](./security.md) owns the
standing **posture**, and [operations.md](./operations.md) owns incident
runbooks.

Deliberately short. A checklist nobody finishes protects nothing.

---

## Always

- [ ] **No secret in the diff.** gitleaks runs in CI and pre-commit, but it
      matches known patterns — it cannot catch a credential that looks like
      ordinary text. Read your own diff.
- [ ] **No secret in a log line.** Request bodies here carry passwords and
      broker OAuth codes. Sentry is configured with `send_default_pii=False`
      plus a scrubber (ADR-041); a bare `print()` or `logger.info(payload)`
      bypasses both.
- [ ] **`.env` is not staged.** It is gitignored; `git add -f` defeats that.

## If the change touches authentication or sessions

- [ ] Access tokens stay in memory; refresh tokens stay in the httpOnly cookie.
      **Never `localStorage`** — an XSS bug then exfiltrates a long-lived
      credential (ADR-017).
- [ ] Refresh-token rotation and family-based reuse detection still hold
      (ADR-030). `tests/test_auth.py` covers this; if you changed the flow,
      confirm the tests still exercise what they claim.
- [ ] Login still performs exactly one bcrypt verification on every path.
      Short-circuiting for unknown emails reopens a **122x** account-enumeration
      oracle — `scripts/benchmark_login_timing.py` measures it.

## If the change touches broker tokens

- [ ] Tokens are decrypted only in the sync worker, at the moment of use.
      Never returned by an endpoint, never logged, never sent to the frontend.
- [ ] The stored value keeps its key-version prefix (`v{n}.…`). Dropping it
      makes the row unrotatable and, after the next rotation, undecryptable
      (ADR-044).
- [ ] Disconnecting a broker still **deletes** the token, not just marks the
      connection inactive.

## If the change touches authorization

- [ ] A non-owner requesting a private portfolio gets **404, not 403**. 403
      confirms the resource exists, which leaks the thing privacy-by-default
      exists to hide.
- [ ] New broker connections still default `is_public = false`. That default
      does not change without an explicit instruction — the broker
      data-vending question (ADR-011) is still open.

## If the change touches configuration

- [ ] Production still refuses to boot on unsafe config (ADR-039). If you added
      a required variable, add it to `app/config_validation.py` *and*
      `.env.example` — `.env.example` is the documented inventory of what the
      app reads.

## If the change touches product copy

- [ ] Copy about a portfolio's strategy or performance stays **descriptive and
      historical**. Never a recommendation, never a promise of returns. SEBI's
      finfluencer enforcement sits exactly on this line (security.md).
- [ ] No composite "trust score" — only labelled, separately-explained
      indicators (ADR-007).
- [ ] Nothing fabricated: no invented holdings, filings, registration numbers
      or testimonials, and nothing attributed to a real person or organisation.

---

**If a box can't be ticked, say so in the PR** rather than merging quietly. An
unticked box with a stated reason is a decision; an unticked box nobody
mentions is a gap.
