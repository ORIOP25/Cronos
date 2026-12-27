import { execFile } from 'node:child_process'
import { resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

// Takes one finished branch to production: push, pull request, CI, squash merge
// and Deploy check. Everything that is not proven green stops it. GitHub also
// refuses a red or direct push to `main` (branch protection). Run it again after a fix.
//
// It never decides for the coordinator: review findings, broad proofs, rebases,
// CI reruns and the judgement of a Sonar failure happen outside.

const PLANNED_JOBS = ['backend', 'e2e-runtime', 'e2e-browser']
const API = 'repos/{owner}/{repo}' // `gh` fills both from the repository of the worktree.
const MINUTE = 60_000
const POLL_MS = 30_000
const REGISTRATION_MS = 3 * MINUTE
const CI_DEADLINE_MS = 60 * MINUTE
const DEPLOY_DEADLINE_MS = 35 * MINUTE
const COMMAND_TIMEOUT_MS = 5 * MINUTE
const FAILED_LOG_LINES = 40

// The protected core changes only with the owner's approval in the conversation.
// `--owner-approval "<what the owner said>"` records it in the pull request.
export const PROTECTED_CORE = [
  'AGENTS.md', '.github/', 'documentation/00_getting_started/AGENT_PROCESS_SPEC.md',
  '.agents/skills/cronos-specify/', '.agents/skills/cronos-implement/', '.agents/skills/cronos-review/',
  '.agents/skills/cronos-planning/', '.agents/skills/cronos-plan-execution/',
  'scripts/deliver-pr.mjs', 'scripts/test-plan.mjs', 'scripts/ci-budget.mjs',
  // They hold the limits of the rules and of the screens.
  'scripts/agent-rules.test.mjs', 'scripts/ui-rules.test.mjs',
]
// These files also hold ordinary settings, so only their limits are protected.
const LIMIT_FILES = ['backend/pyproject.toml', 'backend/tests/critical_selection.py', 'frontend/vitest.config.js', 'scripts/test.mjs']
const LIMIT_LINE = /^[+-](?![+-]{2} ).*(fail_?under|coverage_min|\.py["'], *\d|(statements|branches|functions|lines): *\d)/i

export function protectedChanges(paths, limitDiff) {
  return [
    ...paths.filter((path) => PROTECTED_CORE.some((prefix) => path.startsWith(prefix))),
    ...limitDiff.split(/\r?\n/).filter((line) => LIMIT_LINE.test(line)),
  ]
}

export function parseArgs(argv) {
  const parsed = { worktree: null, branch: null, title: null, bodyFile: null, acceptSonar: false, ownerApproval: null }
  const options = { '--worktree': 'worktree', '--branch': 'branch', '--title': 'title', '--body-file': 'bodyFile', '--owner-approval': 'ownerApproval' }
  for (let index = 0; index < argv.length; index += 1) {
    const flag = argv[index]
    if (flag === '--accept-sonar') {
      parsed.acceptSonar = true
      continue
    }
    if (!Object.hasOwn(options, flag)) throw new Error(`Unknown argument: ${flag}`)
    const value = argv[index + 1]
    if (!value || value.startsWith('--')) throw new Error(`Missing value for ${flag}`)
    parsed[options[flag]] = value
    index += 1
  }
  if (!parsed.worktree) throw new Error('Required flag missing: --worktree <path>')
  if (!parsed.branch) throw new Error('Required flag missing: --branch <name>')
  return parsed
}

// Skipped jobs are green only when `frontend` succeeded: its plan step skips
// them. A draft pull request skips them all without any proof. Returns why a completed
// run proves too little, or null when it is green.
export function missingProof(run, jobs) {
  // The workflow skips `e2e-browser` for Dependabot, whatever the plan says.
  if (run.actor?.login === 'dependabot[bot]') return 'Dependabot runs have no browser proof'
  const conclusionOf = (name) => jobs.find((job) => job.name === name)?.conclusion ?? 'missing'
  const unproven = [
    ...(conclusionOf('frontend') === 'success' ? [] : ['frontend']),
    ...PLANNED_JOBS.filter((name) => !['success', 'skipped'].includes(conclusionOf(name))),
  ]
  if (unproven.length) return unproven.map((name) => `${name}: ${conclusionOf(name)}`).join(', ')
  return run.conclusion === 'success' ? null : `CI run ${run.conclusion}`
}

// A Sonar failure blocks only for a bug, vulnerability or hotspot, and only the
// coordinator can tell. `--accept-sonar` records that judgement.
export function judgeSonar(checkRuns, accepted) {
  const sonar = checkRuns.find((check) => check.name.startsWith('SonarCloud'))
  const result = sonar?.conclusion ?? sonar?.status ?? 'missing'
  return { blocks: result === 'failure' && !accepted, result }
}

export async function deliver({ worktree, branch, title, bodyFile, acceptSonar, ownerApproval }, { run, log, now, sleep }) {
  const git = (...args) => run('git', args, { cwd: worktree })
  const gh = (...args) => run('gh', args, { cwd: worktree })
  const api = async (path) => JSON.parse(await gh('api', `${API}/${path}`))
  const PR_FIELDS = 'number,state,headRefOid,isDraft,mergeCommit'

  // The worktree may move to the next slice during the wait, so every check
  // names the commit of this delivery and never the live HEAD.
  const requireCurrentMain = async (head) => {
    await git('fetch', 'origin', 'main')
    try {
      await git('merge-base', '--is-ancestor', 'origin/main', head)
    } catch {
      throw new Error('origin/main is not in this branch: merge it in, repeat the proofs of the area, and run again')
    }
  }

  // The most recent pull request of the branch that is open, or that ended at this commit.
  const findPullRequest = async (head) => {
    const found = JSON.parse(await gh('pr', 'list', '--base', 'main', '--head', branch, '--state', 'all', '--limit', '10', '--json', PR_FIELDS))
    return found.find((pr) => pr.state === 'OPEN') ?? found.find((pr) => pr.headRefOid === head)
  }

  const waitForRun = async ({ workflow, query, label, deadlineMs }) => {
    const startedAt = now()
    let lastError = null
    let registered = false
    for (;;) {
      try {
        const { workflow_runs: [latest] } = await api(`actions/workflows/${workflow}/runs?${query}&per_page=1`)
        lastError = null
        registered ||= Boolean(latest)
        if (latest?.status === 'completed') {
          const { jobs } = await api(`actions/runs/${latest.id}/jobs?per_page=100`)
          return { latest, jobs }
        }
      } catch (error) {
        lastError = error // A transient API error is unknown, never green.
      }
      const waited = now() - startedAt
      if (!registered && !lastError && waited >= REGISTRATION_MS) {
        throw new Error(`no ${label} run after ${REGISTRATION_MS / MINUTE} min: look for a conflict or a GitHub fault`)
      }
      if (waited >= deadlineMs) {
        throw new Error(`${label} deadline of ${deadlineMs / MINUTE} min reached${lastError ? `: ${lastError.message}` : ''}`)
      }
      await sleep(POLL_MS)
    }
  }

  const printFailedJobs = async (jobs) => {
    for (const job of jobs.filter((item) => item.conclusion === 'failure')) {
      // GitHub refuses to start a job without included minutes or after a failed payment.
      if (job.steps?.length === 0) {
        const notes = await api(`check-runs/${job.id}/annotations`)
        log(`--- ${job.name}: GitHub did not start this job. ${notes.map((note) => note.message).join(' ')}`)
        continue
      }
      const text = await gh('run', 'view', '--job', String(job.id), '--log-failed').catch((error) => error.message)
      log(`--- ${job.name} (last ${FAILED_LOG_LINES} lines)\n${text.trimEnd().split(/\r?\n/).slice(-FAILED_LOG_LINES).join('\n')}`)
    }
  }

  const requireOwnerApproval = async (head) => {
    const paths = (await git('diff', '--no-renames', '--name-only', `origin/main...${head}`)).split(/\r?\n/).filter(Boolean)
    const limits = await git('diff', '--unified=0', `origin/main...${head}`, '--', ...LIMIT_FILES)
    const changes = protectedChanges(paths, limits)
    if (changes.length && !ownerApproval?.trim()) {
      throw new Error(`this branch changes the protected core. Show the owner in plain Portuguese what changes, and run again with --owner-approval "<their words>" only after a yes:\n${changes.join('\n')}`)
    }
    return changes
  }

  // New conversations start in the main folder, so it follows every merge.
  const updateMainFolder = async () => {
    try {
      const [first] = (await git('worktree', 'list', '--porcelain')).split(/\r?\n\r?\n/)
      const folder = /^worktree (.+)$/m.exec(first)[1]
      if (!/^branch refs\/heads\/main$/m.test(first)) return log(`${folder} is not on main: new conversations read old rules`)
      await git('fetch', 'origin', 'main')
      await run('git', ['merge', '--ff-only', 'origin/main'], { cwd: folder })
    } catch (error) {
      log(`the main folder was not updated: ${error.message}`)
    }
  }

  const confirmDeployment = async (pullRequest) => {
    await updateMainFolder()
    const sha = pullRequest.mergeCommit.oid
    const { latest, jobs } = await waitForRun({
      workflow: 'deploy-check.yml', query: `head_sha=${sha}`, label: 'Deploy check', deadlineMs: DEPLOY_DEADLINE_MS,
    })
    if (latest.conclusion !== 'success') {
      await printFailedJobs(jobs)
      const result = latest.conclusion === 'cancelled' ? 'superseded by a later merge' : latest.conclusion
      throw new Error(`pull request ${pullRequest.number} is merged (${sha.slice(0, 8)}), but its Deploy check is not proven: ${result}`)
    }
    return `DELIVERED | pr=${pullRequest.number} | merge=${sha.slice(0, 8)} | deploy=success`
  }

  const dirty = (await git('status', '--porcelain')).trim()
  if (dirty) throw new Error(`the worktree has uncommitted files:\n${dirty}`)
  if (branch === 'main') throw new Error('main is never pushed: deliver the branch of the slice')
  const current = (await git('branch', '--show-current')).trim()
  if (current !== branch) throw new Error(`the worktree is on ${current || 'no branch'}, not on the branch ${branch}`)
  const head = (await git('rev-parse', 'HEAD')).trim()

  let pullRequest = await findPullRequest(head)
  if (pullRequest?.state === 'MERGED') return confirmDeployment(pullRequest)
  if (pullRequest?.state === 'CLOSED') throw new Error(`pull request ${pullRequest.number} was closed without a merge`)
  if (pullRequest?.isDraft) throw new Error(`pull request ${pullRequest.number} is a draft: CI runs no job`)
  if (!pullRequest && (!title || !bodyFile)) throw new Error('a new pull request needs --title and --body-file')

  await requireCurrentMain(head)
  const approvedChanges = await requireOwnerApproval(head)
  await git('push', '-u', 'origin', `${head}:refs/heads/${branch}`)
  if (!pullRequest) {
    await gh('pr', 'create', '--base', 'main', '--head', branch, '--title', title, '--body-file', bodyFile)
    pullRequest = await findPullRequest(head)
    if (!pullRequest) throw new Error('GitHub does not list the new pull request yet: run again')
  }
  if (approvedChanges.length) {
    await gh('pr', 'comment', String(pullRequest.number), '--body',
      `Núcleo protegido alterado em ${head.slice(0, 8)} com a aprovação do responsável: ${ownerApproval}\n\n${approvedChanges.map((change) => `- \`${change}\``).join('\n')}`)
  }
  log(`pull request ${pullRequest.number}: waiting for CI of ${head.slice(0, 8)}`)

  const { latest, jobs } = await waitForRun({
    workflow: 'ci.yml', query: `event=pull_request&head_sha=${head}`, label: 'CI', deadlineMs: CI_DEADLINE_MS,
  })
  const missing = missingProof(latest, jobs)
  if (missing) {
    await printFailedJobs(jobs)
    throw new Error(`pull request ${pullRequest.number} is not merged: ${missing}`)
  }

  const { check_runs: checkRuns } = await api(`commits/${head}/check-runs?per_page=100`)
  const sonar = judgeSonar(checkRuns, acceptSonar)
  log(`SonarCloud: ${sonar.result}`)
  if (sonar.blocks) {
    throw new Error(`pull request ${pullRequest.number} is not merged: SonarCloud failed. Without a bug, vulnerability or hotspot, run again with --accept-sonar`)
  }
  const otherFailures = checkRuns.filter((check) => check.conclusion === 'failure' && !check.name.startsWith('SonarCloud'))
  if (otherFailures.length) log(`Failed checks that are not required: ${otherFailures.map((check) => check.name).join(', ')}`)

  await requireCurrentMain(head)
  await gh('pr', 'merge', String(pullRequest.number), '--squash', '--match-head-commit', head)
  const result = JSON.parse(await gh('pr', 'view', String(pullRequest.number), '--json', PR_FIELDS))
  if (result.state !== 'MERGED') throw new Error(`pull request ${pullRequest.number} is ${result.state} after the merge command`)
  log(`pull request ${result.number}: merged, waiting for the Deploy check`)
  return confirmDeployment(result)
}

const execFileAsync = promisify(execFile)

async function runCommand(command, args, { cwd }) {
  try {
    const { stdout } = await execFileAsync(command, args, { cwd, timeout: COMMAND_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, windowsHide: true }) // NOSONAR - git and gh from PATH, as in the runner
    return stdout
  } catch (error) {
    throw new Error(`${command} ${args.slice(0, 2).join(' ')}: ${(error.stderr || error.message).trim()}`)
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    console.log(await deliver(parseArgs(process.argv.slice(2)), { run: runCommand, log: console.log, now: Date.now, sleep: delay }))
  } catch (error) {
    console.error(`STOPPED | ${error.message}`)
    process.exitCode = 1
  }
}
