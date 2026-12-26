import { act } from 'react'
import { fireEvent, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LessonApprovals from '../pages/LessonApprovals'
import { renderWithRouter } from './testUtils'

const hooks = vi.hoisted(() => ({
  member: vi.fn(),
  approvals: vi.fn(),
  decide: vi.fn(),
  decidePending: false,
  toastSuccess: vi.fn(),
}))

vi.mock('react-hot-toast', () => ({ toast: { success: hooks.toastSuccess, error: vi.fn() } }))

vi.mock('../features/members/data', () => ({ useCurrentMember: () => ({ data: hooks.member() }) }))

vi.mock('../features/operations/data', () => ({
  useLessonApprovals: () => hooks.approvals(),
  useDecideLessonApprovals: () => ({ mutateAsync: hooks.decide, isPending: hooks.decidePending }),
}))

const pendingLessons = [
  {
    kind: 'lesson',
    id: 11,
    teacher_id: 7,
    teacher_name: 'Ana',
    date: '2026-10-19',
    start_time: '09:00',
    end_time: '10:00',
    subject_name: 'Programação',
    class_names: ['10.º TIS'],
    summary: 'Introdução às variáveis.',
    notes: '',
    submitted_at: '2026-10-19T10:05:00',
  },
  {
    kind: 'lesson',
    id: 12,
    teacher_id: 7,
    teacher_name: 'Ana',
    date: '2026-10-19',
    start_time: '10:00',
    end_time: '11:00',
    subject_name: 'Programação',
    class_names: ['10.º TIS', '10.º MKT'],
    summary: 'Ciclos.',
    notes: '',
    submitted_at: '2026-10-19T11:05:00',
  },
  {
    kind: 'operational_block',
    id: 21,
    teacher_id: 8,
    teacher_name: 'Bruno',
    date: '2026-10-20',
    start_time: '14:00',
    end_time: '15:00',
    subject_name: 'Matemática',
    class_names: ['10.º MKT'],
    summary: 'Funções.',
    notes: '',
    submitted_at: '2026-10-20T15:05:00',
  },
]

describe('LessonApprovals', () => {
  beforeEach(() => {
    hooks.member.mockReset().mockReturnValue({ lesson_logs_enabled: true, lesson_approval_enabled: true })
    hooks.approvals.mockReset().mockReturnValue({ data: pendingLessons, isLoading: false, isError: false })
    hooks.decide.mockReset().mockResolvedValue({ decided: 2 })
    hooks.decidePending = false
    hooks.toastSuccess.mockReset()
  })

  it.each([
    ['approval', { lesson_logs_enabled: true, lesson_approval_enabled: false }],
    ['lesson logs', { lesson_logs_enabled: false, lesson_approval_enabled: false }],
  ])('explains that the approval is off and links to the configuration when %s is off', (_name, member) => {
    hooks.member.mockReturnValue(member)
    renderWithRouter(<LessonApprovals />)

    expect(screen.getByText('A aprovação de aulas está desativada nesta escola.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Abrir a configuração' })).toHaveAttribute('href', '/config')
    expect(screen.queryByRole('button', { name: /Ana/ })).not.toBeInTheDocument()
  })

  it('lists each teacher with pending lessons and the number waiting', () => {
    renderWithRouter(<LessonApprovals />)

    expect(screen.getByRole('button', { name: /Ana/ })).toHaveTextContent('2')
    expect(screen.getByRole('button', { name: /Bruno/ })).toHaveTextContent('1')
  })

  it('approves every pending lesson of the selected teacher with one confirmed decision', async () => {
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Aprovar todas', exact: true }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Aprovar todas', exact: true }))

    expect(hooks.decide).toHaveBeenCalledTimes(1)
    expect(hooks.decide).toHaveBeenCalledWith({
      decision: 'APPROVE',
      reason: null,
      items: [{ kind: 'lesson', id: 11 }, { kind: 'lesson', id: 12 }],
    })
    expect(hooks.toastSuccess).toHaveBeenCalledWith('Aulas aprovadas.')
  })

  it('approves one lesson from its row without a reason', async () => {
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Aprovar aula de 19/10/2026 09:00' }))

    expect(hooks.decide).toHaveBeenCalledWith({
      decision: 'APPROVE',
      reason: null,
      items: [{ kind: 'lesson', id: 11 }],
    })
    expect(hooks.toastSuccess).toHaveBeenCalledWith('Aula aprovada.')
  })

  it('requires a rejection reason before rejecting one lesson', async () => {
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Rejeitar aula de 19/10/2026 09:00' }))
    const dialog = screen.getByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: 'Confirmar rejeição', exact: true })
    expect(confirm).toBeDisabled()

    // The modal takes focus while it opens, so the reason is set directly instead of typed.
    fireEvent.change(within(dialog).getByLabelText('Motivo da rejeição'), { target: { value: '   ' } })
    expect(confirm).toBeDisabled()

    fireEvent.change(within(dialog).getByLabelText('Motivo da rejeição'), { target: { value: 'Falta o sumário completo.' } })
    await user.click(confirm)

    expect(hooks.decide).toHaveBeenCalledWith({
      decision: 'REJECT',
      reason: 'Falta o sumário completo.',
      items: [{ kind: 'lesson', id: 11 }],
    })
  })

  it('rejects every pending lesson of the selected teacher with the same reason', async () => {
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Rejeitar todas', exact: true }))
    // The modal takes focus while it opens, so the reason is set directly instead of typed.
    fireEvent.change(screen.getByLabelText('Motivo da rejeição'), { target: { value: 'Sumários por completar.' } })
    await user.click(screen.getByRole('button', { name: 'Confirmar rejeição', exact: true }))

    expect(hooks.decide).toHaveBeenCalledWith({
      decision: 'REJECT',
      reason: 'Sumários por completar.',
      items: [{ kind: 'lesson', id: 11 }, { kind: 'lesson', id: 12 }],
    })
  })

  it('keeps a failed rejection in the dialog so the administrator can retry', async () => {
    hooks.decide.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'lesson_not_pending', message: 'A aula já não está a aguardar aprovação.' } } } })
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Rejeitar aula de 19/10/2026 09:00' }))
    const dialog = screen.getByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Motivo da rejeição'), { target: { value: 'Sumário incompleto.' } })
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar rejeição', exact: true }))

    expect(await within(dialog).findByRole('alert')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(within(screen.getByRole('dialog')).getByLabelText('Motivo da rejeição')).toHaveValue('Sumário incompleto.')
  })

  it('shows an explicit empty state when no lesson waits for approval', () => {
    hooks.approvals.mockReturnValue({ data: [], isLoading: false, isError: false })
    renderWithRouter(<LessonApprovals />)

    expect(screen.getByText('Não há aulas a aguardar aprovação.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Aprovar todas', exact: true })).not.toBeInTheDocument()
  })

  it('keeps decisions out of read-only and tutorial views', () => {
    const { container } = renderWithRouter(<LessonApprovals readOnly />)

    expect(container.querySelector('[data-tutorial-target="lesson-approvals-workspace"]')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Aprovar todas', exact: true })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Aprovar aula de 19/10/2026 09:00' })).not.toBeInTheDocument()
  })

  it('does not offer decisions to a tutorial step that allows no actions', () => {
    renderWithRouter(<LessonApprovals allowedActions={[]} />)

    expect(screen.queryByRole('button', { name: 'Rejeitar todas', exact: true })).not.toBeInTheDocument()
    expect(hooks.decide).not.toHaveBeenCalled()
  })

  it('shows the selected teacher lessons with their time, classes, subject and summary', () => {
    renderWithRouter(<LessonApprovals />)
    const table = screen.getByRole('table', { name: 'Aulas a aguardar aprovação' })
    expect(table).toHaveClass('zen-table')
    expect(screen.getByRole('heading', { level: 2, name: 'Ana' })).toBeInTheDocument()

    expect(within(table).getByRole('columnheader', { name: 'Data' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Hora' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Turma(s)' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Disciplina' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Sumário' })).toBeInTheDocument()
    expect(within(table).getByText('10.º TIS, 10.º MKT')).toBeInTheDocument()
    expect(within(table).getByText('Introdução às variáveis.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Bruno/ }))
    expect(within(table).getByText('Funções.')).toBeInTheDocument()
  })

  describe('on a narrow screen', () => {
    beforeEach(() => {
      vi.stubGlobal('matchMedia', vi.fn((query) => ({
        matches: false,
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })))
    })
    afterEach(() => vi.unstubAllGlobals())

    it('shows each lesson as a block with its details and decisions instead of a table', async () => {
      const user = userEvent.setup()
      renderWithRouter(<LessonApprovals />)

      expect(screen.queryByRole('table')).not.toBeInTheDocument()
      const lessons = screen.getByRole('list', { name: 'Aulas a aguardar aprovação' })
      const second = within(lessons).getAllByRole('listitem')[1]
      expect(second).toHaveTextContent('19/10/2026')
      expect(second).toHaveTextContent('10:00 – 11:00')
      expect(second).toHaveTextContent('Programação · 10.º TIS, 10.º MKT')
      expect(second).toHaveTextContent('Ciclos.')

      await user.click(within(second).getByRole('button', { name: 'Aprovar aula de 19/10/2026 10:00' }))

      expect(hooks.decide).toHaveBeenCalledWith({
        decision: 'APPROVE',
        reason: null,
        items: [{ kind: 'lesson', id: 12 }],
      })
    })
  })

  it('keeps the approve-all confirmation modal open until the decision finishes', async () => {
    let resolveDecision
    hooks.decide.mockImplementationOnce(() => new Promise((resolve) => { resolveDecision = resolve }))
    const user = userEvent.setup()
    renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Aprovar todas', exact: true }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Aprovar todas', exact: true }))

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    await act(async () => { resolveDecision({ decided: 2 }) })
    await vi.waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('names the rejection modal via aria-labelledby and hides the close button while deciding', async () => {
    const user = userEvent.setup()
    const { rerender } = renderWithRouter(<LessonApprovals />)

    await user.click(screen.getByRole('button', { name: 'Rejeitar aula de 19/10/2026 09:00' }))
    const dialog = screen.getByRole('dialog', { name: 'Rejeitar aula' })
    expect(dialog).toHaveAttribute('aria-labelledby')

    hooks.decidePending = true
    rerender(<MemoryRouter><LessonApprovals /></MemoryRouter>)
    const updatedDialog = screen.getByRole('dialog', { name: 'Rejeitar aula' })
    expect(updatedDialog.querySelector('.btn-close')).toBeNull()
    expect(within(updatedDialog).getByRole('button', { name: 'Cancelar' })).toBeDisabled()
    await user.keyboard('{Escape}')
    expect(screen.getByRole('dialog', { name: 'Rejeitar aula' })).toBeInTheDocument()
  })
})
