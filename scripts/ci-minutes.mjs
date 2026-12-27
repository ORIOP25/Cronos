import { execFileSync } from 'node:child_process'
import { appendFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// GitHub Pro includes 3 000 minutes a month for private repositories. The
// scheduled runs stop growing above this pace, so pull requests keep a reserve.
export const MONTHLY_LIMIT = 3000
export const THROTTLE_AT = 2700
const API = 'https://api.github.com'
// Far below the GitHub limit of 100 concurrent requests.
const PARALLEL_REQUESTS = 8

// GitHub rounds each job up to the whole minute; a skipped job costs nothing.
export function billedMinutes({ conclusion, started_at: startedAt, completed_at: completedAt }) {
  if (conclusion === 'skipped' || !startedAt || !completedAt) return 0
  const seconds = (Date.parse(completedAt) - Date.parse(startedAt)) / 1000
  return seconds > 0 ? Math.ceil(seconds / 60) : 0
}

// A rerun lists the jobs of every attempt, and copies into each new attempt the
// jobs that it did not run again. A copy keeps its times, so it bills once.
export function runMinutes(jobs) {
  const unique = new Map(jobs.map((item) => [`${item.name}|${item.started_at}|${item.completed_at}`, item]))
  return [...unique.values()].reduce((sum, item) => sum + billedMinutes(item), 0)
}

// Dependabot's own update jobs do not use the included minutes on standard runners:
// https://docs.github.com/en/code-security/concepts/supply-chain-security/dependabot-on-actions
export function isBilled({ path }) {
  return !path?.startsWith('dynamic/dependabot/')
}

export function forecast({ minutes, now }) {
  const day = now.getUTCDate()
  const daysInMonth = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 0)).getUTCDate()
  return {
    minutes,
    day,
    daysInMonth,
    perDay: Math.round(minutes / day),
    projected: Math.round((minutes / day) * daysInMonth),
  }
}

// Standard runners are free for public repositories, so only a private one throttles.
export function shouldThrottle({ projected, isPrivate }) {
  return isPrivate && projected > THROTTLE_AT
}

// Workflow names come from the API. The report only prints these fixed labels.
const WORKFLOWS = ['CI', 'Deploy check', 'Weekly', 'Nightly']
export function workflowLabel({ name, path }) {
  if (path?.startsWith('dynamic/dependabot/')) return 'Dependabot'
  return WORKFLOWS.find((known) => known === name) ?? 'Outro'
}

async function github(fetchImpl, token, path) {
  const response = await fetchImpl(`${API}${path}`, {
    headers: { authorization: `Bearer ${token}`, accept: 'application/vnd.github+json' },
  })
  if (!response.ok) throw new Error(`GitHub answered ${response.status} for ${path}`)
  return response.json()
}

export async function collectMonth({ repo, token, now = new Date(), fetchImpl = fetch }) {
  const monthStart = `${now.toISOString().slice(0, 7)}-01`
  const { private: isPrivate } = await github(fetchImpl, token, `/repos/${repo}`)
  const runs = []
  for (let page = 1; ; page += 1) {
    const created = encodeURIComponent(`>=${monthStart}`)
    const { workflow_runs: batch } = await github(fetchImpl, token,
      `/repos/${repo}/actions/runs?created=${created}&per_page=100&page=${page}`)
    if (!batch.length) break
    runs.push(...batch)
  }
  const byWorkflow = {}
  let minutes = 0
  const billedRuns = runs.filter(isBilled)
  for (let start = 0; start < billedRuns.length; start += PARALLEL_REQUESTS) {
    await Promise.all(billedRuns.slice(start, start + PARALLEL_REQUESTS).map(async (run) => {
      const { jobs } = await github(fetchImpl, token, `/repos/${repo}/actions/runs/${run.id}/jobs?filter=all&per_page=100`)
      const billed = runMinutes(jobs)
      const label = workflowLabel(run)
      byWorkflow[label] = (byWorkflow[label] ?? 0) + billed
      minutes += billed
    }))
  }
  const query = encodeURIComponent(`repo:${repo} is:pr is:merged merged:>=${monthStart}`)
  const { total_count: mergedPullRequests } = await github(fetchImpl, token, `/search/issues?q=${query}&per_page=1`)
  return { isPrivate: Boolean(isPrivate), minutes, runs: runs.length, byWorkflow, mergedPullRequests: Number(mergedPullRequests) }
}

function localToken() {
  return process.env.GITHUB_TOKEN || process.env.GH_TOKEN
    || execFileSync('gh', ['auth', 'token'], { encoding: 'utf8' }).trim() // NOSONAR - gh from PATH, as in the runner
}

function localRepository() {
  if (process.env.GITHUB_REPOSITORY) return process.env.GITHUB_REPOSITORY
  const origin = execFileSync('git', ['remote', 'get-url', 'origin'], { encoding: 'utf8' }).trim() // NOSONAR - git from PATH, as in the runner
  return origin.replace(/^.*github\.com[:/]/, '').replace(/\.git$/, '')
}

function report(month, outlook, throttle) {
  const brake = throttle ? 'ativo' : 'inativo'
  const lines = [
    `Minutos do GitHub Actions em ${new Date().toISOString().slice(0, 7)}: ${month.minutes} de ${MONTHLY_LIMIT}`,
    `Dia ${outlook.day} de ${outlook.daysInMonth}: ${outlook.perDay} min/dia, previsão ${outlook.projected} min`,
    `Execuções: ${month.runs}; PRs fundidos: ${month.mergedPullRequests}`,
    ...Object.entries(month.byWorkflow).sort((a, b) => b[1] - a[1]).map(([name, value]) => `  ${name}: ${value} min`),
    month.isPrivate ? `Travão: ${brake} (acima de ${THROTTLE_AT} min previstos)` : 'Repositório público: minutos gratuitos, sem travão',
  ]
  return lines.join('\n')
}

// `--decide` writes `throttle=true|false` for the scheduled workflow.
async function main(argv) {
  const month = await collectMonth({ repo: localRepository(), token: localToken() })
  const outlook = forecast({ minutes: month.minutes, now: new Date() })
  const throttle = shouldThrottle({ projected: outlook.projected, isPrivate: month.isPrivate })
  const text = report(month, outlook, throttle)
  console.log(text)
  if (argv.includes('--decide')) {
    if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `throttle=${throttle}\n`)
    if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `\`\`\`\n${text}\n\`\`\`\n`)
  }
  return 0
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = await main(process.argv.slice(2))
  } catch (error) {
    console.error(error.message)
    process.exitCode = 1
  }
}
