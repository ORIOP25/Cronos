import assert from 'node:assert/strict'
import test from 'node:test'
import { BUDGETS, budgetFailure } from './ci-budget.mjs'

test('a job over its budget fails with the real and allowed minutes', () => {
  assert.equal(
    budgetFailure({ job: 'e2e-browser', elapsedSeconds: 432, budgets: { 'e2e-browser': 6 } }),
    'Orçamento de e2e-browser: 7,2 min de 6 min. Acelere o passo mais lento ou mova o teste para a execução noturna; nunca suba o orçamento.',
  )
})

test('a job within its budget passes', () => {
  assert.equal(budgetFailure({ job: 'backend', elapsedSeconds: 360, budgets: { backend: 6 } }), null)
})

test('a job without a budget is a failure, so every guarded job must declare one', () => {
  assert.match(budgetFailure({ job: 'unknown', elapsedSeconds: 1, budgets: {} }), /sem orçamento/)
})

test('every pull request job has a budget', () => {
  for (const job of ['backend', 'frontend', 'e2e-runtime', 'e2e-browser']) assert.ok(BUDGETS[job] > 0, job)
})

test('deliberately red: proves that GitHub refuses this merge', () => { assert.fail('red on purpose') })
