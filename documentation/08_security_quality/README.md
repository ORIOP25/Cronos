# Security and Quality Index

This section documents tenant isolation mechanisms, security controls, testing frameworks, and CI/CD pipelines.

## Documents

- [SECURITY_AND_TENANT_ISOLATION.md](SECURITY_AND_TENANT_ISOLATION.md): Clerk authentication, forced PostgreSQL RLS, CORS, and security headers.
- [TESTING_AND_CI.md](TESTING_AND_CI.md): Pytest, Vitest, Playwright E2E testing, and GitHub Actions workflows.
- [CI_TEST_BUDGET_TECH_SPEC.md](CI_TEST_BUDGET_TECH_SPEC.md) and [CI_TEST_BUDGET_WBS.md](CI_TEST_BUDGET_WBS.md): plan to keep CI within 3 000 GitHub Actions minutes per month, with test selection by area and full runs outside the pull requests (weekly since 27 December 2026).
- [loc-baseline.json](loc-baseline.json): Measured line-of-code baseline consumed by `scripts/loc-report.mjs`.
