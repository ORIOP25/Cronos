// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'

vi.mock('@playwright/test', () => {
  const poll = (fn, options = {}) => ({
    toBe: async (expected) => {
      const value = await fn()
      if (value !== expected) {
        throw new Error(`${options.message || 'poll failed'}: expected ${expected}, got ${value}`)
      }
    },
  })
  const expectFn = Object.assign(() => ({ toBeTruthy: () => {} }), { poll })
  return { expect: expectFn }
})

vi.mock('../../e2e/utils/clerk-helpers.js', () => ({
  allowApiFailure: vi.fn(),
  expectRouteReady: vi.fn(),
  goTo: vi.fn(),
}))

import {
  collectBlockingAlerts,
  describeScheduleGenerationBlocker,
  describeTerminalJobFailure,
  generateAndApproveThroughUi,
  waitForEnabledOrFail,
} from '../../e2e/utils/scheduler-fixtures.js'

describe('scheduler-fixtures fail-fast helpers', () => {
  describe('describeTerminalJobFailure', () => {
    it.each(['FAILED', 'STALE', 'CANCELLED', 'CANCELED', 'INFEASIBLE', 'INCONCLUSIVE'])(
      'includes status and real error details for terminal status %s',
      (status) => {
        const message = describeTerminalJobFailure({
          id: 42,
          status,
          error_code: 'SOLVER_CRASH',
          error_message: 'Worker exited unexpectedly',
          failure_reason: 'Out of memory',
          detail: 'CP-SAT aborted',
        })
        expect(message).toContain('42')
        expect(message).toContain(status)
        expect(message).toContain('SOLVER_CRASH')
        expect(message).toContain('Worker exited unexpectedly')
        expect(message).toContain('Out of memory')
        expect(message).toContain('CP-SAT aborted')
      },
    )

    it('handles object detail and missing optional fields cleanly', () => {
      const message = describeTerminalJobFailure({
        id: 7,
        status: 'FAILED',
        detail: { code: 'INVALID_INPUT', count: 2 },
      })
      expect(message).toContain('7')
      expect(message).toContain('FAILED')
      expect(message).toContain('INVALID_INPUT')
    })
  })

  describe('describeScheduleGenerationBlocker', () => {
    it('returns null when school year and eligibility allow generation and no alerts exist', () => {
      expect(describeScheduleGenerationBlocker({
        status: {
          eligibility: { can_generate: true, blocker: null },
          school_year: { preferred_end_date: '2026-06-30' },
        },
        alertTexts: [],
      })).toBeNull()
    })

    it('reports PENDING_REVIEWS blocker with UI alert text', () => {
      const blocker = describeScheduleGenerationBlocker({
        status: {
          eligibility: { can_generate: false, blocker: 'PENDING_REVIEWS' },
          school_year: { preferred_end_date: '2026-06-30' },
        },
        alertTexts: ['Existem aulas ou faltas por rever.'],
      })
      expect(blocker).toContain('PENDING_REVIEWS')
      expect(blocker).toContain('Existem aulas ou faltas por rever.')
    })

    it('reports ACTIVE_JOB blocker', () => {
      const blocker = describeScheduleGenerationBlocker({
        status: {
          eligibility: { can_generate: false, blocker: 'ACTIVE_JOB' },
          school_year: { preferred_end_date: '2026-06-30' },
        },
      })
      expect(blocker).toContain('ACTIVE_JOB')
    })

    it('reports missing preferred_end_date', () => {
      const blocker = describeScheduleGenerationBlocker({
        status: {
          eligibility: { can_generate: true },
          school_year: { preferred_end_date: null },
        },
      })
      expect(blocker).toContain('preferred_end_date')
    })

    it('reports UI danger alert text even when status is not passed', () => {
      const blocker = describeScheduleGenerationBlocker({
        alertTexts: ['Geração bloqueada antes de começar: Turma sem sala'],
      })
      expect(blocker).toContain('Geração bloqueada antes de começar: Turma sem sala')
    })
  })

  describe('collectBlockingAlerts & stale-proposal gating', () => {
    it('omits stale-proposal-warning by default and includes it only when requested', async () => {
      const seenSelectors = []
      const page = {
        evaluate: async (_fn, selector) => {
          seenSelectors.push(selector)
          return selector.includes('[data-testid="stale-proposal-warning"]')
            ? ['Proposta desatualizada devido a alterações mais recentes']
            : []
        },
      }

      expect(await collectBlockingAlerts(page)).toEqual([])
      expect(seenSelectors[0]).not.toContain('stale-proposal-warning')

      expect(await collectBlockingAlerts(page, { includeStaleProposal: true })).toEqual([
        'Proposta desatualizada devido a alterações mais recentes',
      ])
      expect(seenSelectors[1]).toContain('[data-testid="stale-proposal-warning"]')
    })

    it('waitForEnabledOrFail ignores stale-proposal-warning by default and catches it when includeStaleProposal is true', async () => {
      const page = {
        evaluate: async (_fn, selector) => (
          selector.includes('[data-testid="stale-proposal-warning"]')
            ? ['Proposta desatualizada']
            : []
        ),
      }
      const locator = {
        isVisible: async () => true,
        isEnabled: async () => true,
      }

      await expect(waitForEnabledOrFail(page, locator, 'button ready')).resolves.toBeUndefined()
      await expect(
        waitForEnabledOrFail(page, locator, 'approve ready', { includeStaleProposal: true }),
      ).rejects.toThrow(/Proposta desatualizada/)
    })

    it('generateAndApproveThroughUi ignores stale-proposal-warning before and during generation, and catches it on approval', async () => {
      const createPage = ({ staleOnApprove }) => {
        let phase = 'before-generate'
        const makeButton = (onClick) => ({
          isVisible: async () => true,
          isEnabled: async () => true,
          click: async () => { onClick?.() },
        })
        return {
          evaluate: async (fnOrArg, selector) => {
            if (typeof selector === 'string') {
              if (!selector.includes('[data-testid="stale-proposal-warning"]')) return []
              if (phase === 'before-generate' || phase === 'waiting-ready' || staleOnApprove) {
                return ['Proposta desatualizada devido a alterações mais recentes']
              }
              return []
            }
            // apiRequest calls
            if (fnOrArg && typeof fnOrArg === 'function') {
              const arg = selector
              if (arg?.path === '/scheduler/status') {
                return {
                  eligibility: { can_generate: true, blocker: null },
                  school_year: { preferred_end_date: '2026-06-30' },
                }
              }
              if (arg?.path?.startsWith('/scheduler/jobs/')) {
                return { id: 10, status: 'SUCCEEDED' }
              }
            }
            return null
          },
          getByRole: (_role, { name }) => {
            if (/Gerar/.test(name.source)) {
              return makeButton(() => { phase = 'confirm' })
            }
            if (/Iniciar gera/.test(name.source)) {
              return makeButton(() => { phase = 'waiting-ready' })
            }
            if (/Aprovar/.test(name.source)) {
              phase = 'approving'
              return makeButton(() => {})
            }
            return makeButton()
          },
          getByText: () => ({
            isVisible: async () => true,
          }),
          waitForResponse: () => Promise.resolve({
            ok: () => true,
            status: () => 200,
            text: async () => JSON.stringify({ job: { id: 10 } }),
          }),
        }
      }

      const job = await generateAndApproveThroughUi(createPage({ staleOnApprove: false }))
      expect(job).toEqual({ id: 10, status: 'SUCCEEDED' })

      await expect(
        generateAndApproveThroughUi(createPage({ staleOnApprove: true })),
      ).rejects.toThrow(/Proposta desatualizada/)
    })
  })
})
