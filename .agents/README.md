# Cronos AI Agent Suite

This directory holds the agent skills for Cronos. [AGENTS.md](../AGENTS.md) defines when to load them.

## Layout

- `.agents/skills/<name>/SKILL.md` is the source of every skill. Codex and other agents read it here.
- `.claude/skills/<name>/SKILL.md` is a thin adapter so Claude Code discovers the same skill. It repeats the source frontmatter and points to the source. Change both in the same commit.
- `.claude/agents/` holds two profiles: `cronos-worker` (light, one closed brief) and `cronos-reviewer` (pro, no editing tools). `scripts/delegate-opencode.mjs` gives the first one to DeepSeek.
- [PROCESS_LOG.md](PROCESS_LOG.md) holds measurements and discoveries.

`node --test scripts/agent-rules.test.mjs` checks the word limits, the links, the paths, and the adapters.

## Imported Skills

Imported skills are protected. Do not modify them.
Git ignores every imported skill, so a clean clone does not contain them.

`skills-lock.json` lists the Clerk skills from the GitHub source `clerk/skills`, with the path and hash of each.
Cronos uses React with React Router, a Python backend, organizations, webhooks, and Clerk test users.
Install this subset for Cronos work:

| Skill | Why |
| :--- | :--- |
| `clerk` | Core Clerk concepts |
| `clerk-setup` | Keys, instances, environment variables |
| `clerk-react-patterns` | `@clerk/react` hooks and components |
| `clerk-react-router-patterns` | Routing with React Router |
| `clerk-custom-ui` | Customized sign-in and sign-up screens |
| `clerk-orgs` | Organizations, roles, invitations |
| `clerk-webhooks` | Svix-signed membership webhooks |
| `clerk-backend-api` | Backend API calls from `backend/app/services/clerk_access_service.py` |
| `clerk-testing` | Clerk test users for E2E |

The other lockfile entries (mobile, Next.js, Nuxt, Vue, Astro, TanStack, Chrome extension, billing) do not apply to Cronos.

To install a skill, copy the directory named by its `skillPath` in `clerk/skills` to `.agents/skills/<name>/`.
Compare its `SKILL.md` with the `computedHash` in `skills-lock.json` before you rely on it.
The optional local skill `design-taste-frontend` is not in the lockfile.
