import { appendFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Minutes each pull request job may take, from its first step to this check.
// A complete plan must fit: a smaller selection always does. Lower a budget
// when runs get faster; never raise one. A slow test moves to the nightly run.
// ponytail: provisional values, about twice the complete-plan times on the
// public 4-core runners of 1 November 2026 (backend 1.5, frontend 0.9,
// e2e-runtime 2.9 and e2e-browser 9.3 minutes), because private runners have
// 2 cores. Recalibrate them, only downwards, after 10 private runs.
export const BUDGETS = {
  backend: 4,
  frontend: 3,
  'e2e-runtime': 6,
  'e2e-browser': 18,
}

const minutes = (seconds) => (seconds / 60).toLocaleString('pt-PT', { maximumFractionDigits: 1 })

export function budgetFailure({ job, elapsedSeconds, budgets = BUDGETS }) {
  const budget = budgets[job]
  if (!budget) return `O job ${job} está sem orçamento em scripts/ci-budget.mjs.`
  if (elapsedSeconds <= budget * 60) return null
  return `Orçamento de ${job}: ${minutes(elapsedSeconds)} min de ${budget} min. `
    + 'Acelere o passo mais lento ou mova o teste para a execução noturna; nunca suba o orçamento.'
}

// `node scripts/ci-budget.mjs <job>` with `JOB_STARTED_AT` (Unix seconds) set by the first step.
function main([job]) {
  const startedAt = Number(process.env.JOB_STARTED_AT)
  if (!job || !Number.isFinite(startedAt) || startedAt <= 0) throw new Error('Usage: JOB_STARTED_AT=<seconds> node scripts/ci-budget.mjs <job>')
  const elapsedSeconds = Date.now() / 1000 - startedAt
  const failure = budgetFailure({ job, elapsedSeconds })
  const line = failure ?? `Orçamento de ${job}: ${minutes(elapsedSeconds)} min de ${BUDGETS[job]} min.`
  console.log(failure ? `::error::${failure}` : line)
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${line}\n`)
  return failure ? 1 : 0
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = main(process.argv.slice(2))
  } catch (error) {
    console.error(error.message)
    process.exitCode = 1
  }
}
