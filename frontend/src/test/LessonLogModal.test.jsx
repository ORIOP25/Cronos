import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LessonLogModal from '../components/LessonLogModal'
import { renderWithProviders } from './testUtils'

const mutations = vi.hoisted(() => ({
  upsert: vi.fn(),
  isPending: false,
}))

vi.mock('../features/operations/data', () => ({
  useUpsertLessonLog: () => ({ isPending: mutations.isPending, mutateAsync: mutations.upsert }),
}))

const pendingSlot = {
  date: '2025-09-16',
  lesson_log_status: 'PENDING',
  timeslot: { end_time: '09:00:00' },
  scheduler_lesson_id: 2,
  is_past: true,
}

const slotWithStatus = (lessonLogStatus, extra = {}) => ({
  ...pendingSlot,
  lesson_log_status: lessonLogStatus,
  lesson_log_summary: 'Sumário registado',
  lesson_log_notes: 'Notas da aula',
  ...extra,
})

describe('LessonLogModal permissions', () => {
  beforeEach(() => {
    mutations.upsert.mockReset()
    mutations.isPending = false
  })

  it('reports a transient save failure as a single toast and keeps the modal', async () => {
    mutations.upsert.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: 'service_unavailable' } } } })
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={pendingSlot} />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: /aula dada/i }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(/tente novamente dentro de instantes/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /aula dada/i })).toBeEnabled()
    expect(screen.queryByText(/tente novamente dentro de instantes/i, { selector: '.alert' })).not.toBeInTheDocument()
  })

  it('keeps a server block in context without a toast', async () => {
    mutations.upsert.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'conflict' } } } })
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={pendingSlot} />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: /aula dada/i }))

    expect(await screen.findByText(/atualize a página e tente novamente/i)).toBeInTheDocument()
    expect(document.querySelector('[data-rht-toaster]')).toBeEmptyDOMElement()
  })

  it('shows an approved lesson as read-only for the teacher', () => {
    render(<LessonLogModal onClose={vi.fn()} slot={slotWithStatus('COMPLETED')} />)

    expect(screen.getByText('Aula aprovada.')).toBeInTheDocument()
    expect(screen.getByLabelText('Sumário')).toBeDisabled()
    expect(screen.getByLabelText('Notas opcionais')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Guardar alterações' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /aula dada/i })).not.toBeInTheDocument()
    expect(mutations.upsert).not.toHaveBeenCalled()
  })

  it('with the lesson logs off offers no Aula dada and no summary, only the absence', () => {
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={pendingSlot} lessonLogsEnabled={false} />)

    expect(screen.getByText('Os sumários estão desligados nesta escola. Só pode comunicar uma falta.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /aula dada/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Sumário')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /criar ocorrência/i })).toBeEnabled()
  })

  it('with the lesson logs off hides the joint present classes', () => {
    const jointSlot = {
      ...pendingSlot,
      class_infos: [{ id: 11, name: '10.º MKT' }, { id: 12, name: '10.º MAS' }],
    }
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={jointSlot} lessonLogsEnabled={false} />)

    expect(screen.queryByText('Turmas presentes')).not.toBeInTheDocument()
  })

  it.each([
    ['a completed lesson', slotWithStatus('COMPLETED')],
    ['a substitute block', { ...pendingSlot, operational_block_id: 5 }],
    ['an existing occurrence', slotWithStatus('OCCURRENCE')],
  ])('with the lesson logs off does not offer an absence report for %s', (_, slot) => {
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={slot} lessonLogsEnabled={false} />)

    expect(screen.queryByText(/Só pode comunicar uma falta/)).not.toBeInTheDocument()
  })

  it('with the lesson logs off keeps an existing summary visible and read-only', () => {
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={slotWithStatus('COMPLETED')} lessonLogsEnabled={false} />)

    expect(screen.getByLabelText('Sumário')).toHaveValue('Sumário registado')
    expect(screen.getByLabelText('Sumário')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Guardar alterações' })).not.toBeInTheDocument()
  })

  it('with approval off the teacher lesson is saved at once and never said to wait', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={pendingSlot} lessonApprovalEnabled={false} />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: /aula dada/i }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText('Registo guardado.')).toBeInTheDocument()
    expect(screen.queryByText('Aula enviada para aprovação.')).not.toBeInTheDocument()
  })

  it('with approval off a given lesson is shown as registered, not approved', () => {
    render(<LessonLogModal onClose={vi.fn()} slot={slotWithStatus('COMPLETED')} lessonApprovalEnabled={false} />)

    expect(screen.getByText('Aula registada.')).toBeInTheDocument()
    expect(screen.queryByText('Aula aprovada.')).not.toBeInTheDocument()
  })

  it('shows a submitted lesson as waiting for approval and keeps it editable for the teacher', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(<LessonLogModal onClose={vi.fn()} slot={slotWithStatus('SUBMITTED')} />, { withToaster: true })

    expect(screen.getByText('A aguardar aprovação do administrador.')).toBeInTheDocument()
    expect(screen.getByLabelText('Sumário')).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    await waitFor(() => expect(mutations.upsert).toHaveBeenCalledWith(expect.objectContaining({
      schedulerLessonId: 2,
      payload: expect.objectContaining({ status: 'COMPLETED' }),
    })))
  })

  it('shows the rejection reason and lets the teacher send a rejected lesson again', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(
      <LessonLogModal
        onClose={vi.fn()}
        slot={slotWithStatus('REJECTED', { rejection_reason: 'Falta o sumário completo.' })}
      />,
      { withToaster: true },
    )

    expect(screen.getByText('Rejeitada pelo administrador: Falta o sumário completo.')).toBeInTheDocument()
    const sendButton = screen.getByRole('button', { name: /aula dada/i })
    expect(sendButton).toBeEnabled()

    fireEvent.click(sendButton)

    await waitFor(() => expect(mutations.upsert).toHaveBeenCalledWith(expect.objectContaining({
      payload: expect.objectContaining({ status: 'COMPLETED' }),
    })))
    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText('Aula enviada para aprovação.')).toBeInTheDocument()
  })

  it('lets the administrator approve a submitted lesson with Aula dada', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(<LessonLogModal isAdmin onClose={vi.fn()} slot={slotWithStatus('SUBMITTED')} />, { withToaster: true })

    expect(screen.queryByRole('button', { name: 'Guardar alterações' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /aula dada/i }))

    await waitFor(() => expect(mutations.upsert).toHaveBeenCalledWith(expect.objectContaining({
      payload: expect.objectContaining({ status: 'COMPLETED' }),
    })))
  })

  it('shows the joint present classes and sends absent_class_ids', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(
      <LessonLogModal
        onClose={vi.fn()}
        slot={{
          date: '2025-09-16',
          lesson_log_status: 'PENDING',
          timeslot: { end_time: '09:00:00' },
          scheduler_lesson_id: 2,
          is_past: true,
          class_infos: [
            { id: 11, name: '10.º MKT', lesson_log_status: 'COMPLETED', lesson_db_id: 101 },
            { id: 12, name: '10.º MAS', lesson_log_status: 'OCCURRENCE', lesson_db_id: 102 },
          ],
        }}
      />,
      { withToaster: true },
    )

    const mkt = screen.getByLabelText('10.º MKT')
    const mas = screen.getByLabelText('10.º MAS')
    expect(mkt).toBeChecked()
    expect(mas).not.toBeChecked()
    expect(screen.getByText(/ocorrência pendente/i)).toBeInTheDocument()

    // The last present class cannot be unchecked.
    fireEvent.click(mkt)
    expect(mkt).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: /aula dada/i }))

    await waitFor(() => expect(mutations.upsert).toHaveBeenCalledWith(expect.objectContaining({
      schedulerLessonId: 2,
      payload: expect.objectContaining({ status: 'COMPLETED', absent_class_ids: [12] }),
    })))
  })

  it('preserves the absent sibling when an administrator reopens a completed joint lesson', async () => {
    mutations.upsert.mockResolvedValueOnce({})
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        slot={{
          date: '2025-09-16',
          lesson_log_status: 'COMPLETED',
          timeslot: { end_time: '09:00:00' },
          scheduler_lesson_id: 2,
          is_past: true,
          class_infos: [
            { id: 11, name: '10.º MKT', lesson_log_status: 'COMPLETED', lesson_db_id: 101 },
            { id: 12, name: '10.º MAS', lesson_log_status: 'OCCURRENCE', lesson_db_id: 102 },
          ],
        }}
      />,
      { withToaster: true },
    )

    expect(screen.getByLabelText('10.º MKT')).toBeChecked()
    expect(screen.getByLabelText('10.º MAS')).not.toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: /guardar altera/i }))

    await waitFor(() => expect(mutations.upsert).toHaveBeenCalledWith(expect.objectContaining({
      payload: expect.objectContaining({ status: 'COMPLETED', absent_class_ids: [12] }),
    })))
  })

  it('omits the default Planeado badge, uses semantic button variants, and places the privacy note outside the label/textarea pair', () => {
    render(<LessonLogModal onClose={vi.fn()} slot={pendingSlot} />)

    expect(screen.queryByText('Planeado')).not.toBeInTheDocument()

    const givenBtn = screen.getByRole('button', { name: /aula dada/i })
    expect(givenBtn).toHaveClass('btn-primary')
    expect(givenBtn.style.backgroundColor).toBe('')

    const occurrenceBtn = screen.getByRole('button', { name: /criar ocorrência/i })
    expect(occurrenceBtn).toHaveClass('btn-outline-danger')
    expect(occurrenceBtn.style.backgroundColor).toBe('')

    fireEvent.click(occurrenceBtn)
    expect(screen.getByRole('button', { name: 'Sim, criar ocorrência' })).toHaveClass('btn-danger')

    const summaryLabel = screen.getByText('Sumário')
    const summaryField = screen.getByLabelText('Sumário')
    expect(summaryLabel.nextElementSibling).toBe(summaryField)
    expect(summaryField).toHaveAttribute('aria-describedby', 'lesson-log-privacy-note')
  })

  it('guards modal close and disables Cancel while a mutation is pending', () => {
    const onClose = vi.fn()
    const { rerender } = render(<LessonLogModal onClose={onClose} slot={pendingSlot} />)

    mutations.isPending = true
    rerender(<LessonLogModal onClose={onClose} slot={pendingSlot} />)

    const dialog = screen.getByRole('dialog')
    expect(dialog.querySelector('.btn-close')).toBeNull()
    expect(screen.getByRole('button', { name: 'Cancelar' })).toBeDisabled()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })
})

describe('LessonLogModal move entry', () => {
  const referenceDate = new Date('2026-09-14T09:00:00Z').getTime()
  const futureSlot = {
    date: '2026-09-16',
    lesson_log_status: 'PENDING',
    block_source: 'planned',
    timeslot: { start_time: '10:00:00', end_time: '11:00:00' },
    scheduler_lesson_id: 2,
    starts_at: '2026-09-16T10:00:00+00:00',
    ends_at: '2026-09-16T11:00:00+00:00',
    is_past: false,
  }

  beforeEach(() => {
    mutations.upsert.mockReset()
    mutations.isPending = false
  })

  it('offers Mover aula for a future PENDING lesson of the direction and opens it instead of keeping the modal', () => {
    const onClose = vi.fn()
    const onMove = vi.fn()
    render(
      <LessonLogModal
        isAdmin
        onClose={onClose}
        onMove={onMove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    const move = screen.getByRole('button', { name: 'Mover aula' })
    expect(move).toHaveClass('btn-outline-secondary')
    fireEvent.click(move)

    expect(onMove).toHaveBeenCalledWith(futureSlot)
    expect(onClose).toHaveBeenCalled()
  })

  it.each([
    ['without onMove', {}, undefined],
    ['for a past lesson', { starts_at: '2026-09-10T10:00:00+00:00', ends_at: '2026-09-10T11:00:00+00:00' }, vi.fn()],
    ['recorded, even if reverted', { occurrence_id: 8, occurrence_status: 'REVOKED' }, vi.fn()],
    ['substituted', { block_source: 'operational', operational_block_id: 3 }, vi.fn()],
    ['completed', { lesson_log_status: 'COMPLETED' }, vi.fn()],
  ])('does not offer Mover aula %s', (_label, overrides, onMove) => {
    render(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        {...(onMove ? { onMove } : {})}
        slot={{ ...futureSlot, ...overrides }}
        referenceDate={referenceDate}
      />,
    )

    expect(screen.queryByRole('button', { name: 'Mover aula' })).not.toBeInTheDocument()
  })

  it('does not offer Mover aula to a teacher', () => {
    render(
      <LessonLogModal
        onClose={vi.fn()}
        onMove={vi.fn()}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    expect(screen.queryByRole('button', { name: 'Mover aula' })).not.toBeInTheDocument()
  })
})

describe('LessonLogModal remove entry', () => {
  const referenceDate = new Date('2026-09-14T09:00:00Z').getTime()
  const futureSlot = {
    date: '2026-09-16',
    lesson_log_status: 'PENDING',
    block_source: 'planned',
    timeslot: { start_time: '10:00:00', end_time: '11:00:00' },
    scheduler_lesson_id: 2,
    starts_at: '2026-09-16T10:00:00+00:00',
    ends_at: '2026-09-16T11:00:00+00:00',
    room: { id: 3, name: 'Sala A' },
    is_past: false,
  }

  beforeEach(() => {
    mutations.upsert.mockReset()
    mutations.isPending = false
  })

  it('asks first inline and sends nothing until Remover aula is confirmed', async () => {
    const onRemove = vi.fn().mockResolvedValueOnce({ edit_id: 5, lesson: null, notices: [] })
    const onClose = vi.fn()
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={onClose}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
      { withToaster: true },
    )

    const trigger = screen.getByRole('button', { name: 'Remover aula' })
    expect(trigger).toHaveClass('btn-outline-danger')
    fireEvent.click(trigger)

    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    expect(banner).toHaveTextContent('Remover esta aula? As horas voltam a ficar por colocar e a próxima geração dá-lhes lugar.')
    expect(onRemove).not.toHaveBeenCalled()
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Remover aula' })).toBe(
      within(banner).getByRole('button', { name: 'Remover aula' }),
    )

    fireEvent.click(within(banner).getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByText(/Remover esta aula\?/)).not.toBeInTheDocument()
    expect(onRemove).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    const confirm = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remover aula' }))

    await waitFor(() => expect(onRemove).toHaveBeenCalledWith(futureSlot))
    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText('Aula removida. As horas ficaram por colocar.')).toBeInTheDocument()
    expect(onClose).toHaveBeenCalled()
  })

  it('adds the short day sentence when the answer has the SHORT_DAY notice', async () => {
    const onRemove = vi.fn().mockResolvedValueOnce({ edit_id: 5, lesson: null, notices: ['SHORT_DAY'] })
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
      { withToaster: true },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    fireEvent.click(within(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .getByRole('button', { name: 'Remover aula' }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(
      'Aula removida. As horas ficaram por colocar. Deixa um dia curto.',
    )).toBeInTheDocument()
  })

  it('writes every notice of the answer in the removal toast', async () => {
    const onRemove = vi.fn().mockResolvedValueOnce({
      edit_id: 5,
      lesson: null,
      notices: ['CLASS_GAP', 'SHORT_DAY'],
    })
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
      { withToaster: true },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    fireEvent.click(within(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .getByRole('button', { name: 'Remover aula' }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(
      'Aula removida. As horas ficaram por colocar. Abre um tempo livre na turma, deixa um dia curto.',
    )).toBeInTheDocument()
  })

  it('shows lesson_changed on removal as a toast and closes the dialog', async () => {
    const onRemove = vi.fn().mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: { code: 'lesson_changed', message: 'Mudou.', context: { current: null } },
        },
      },
    })
    const onClose = vi.fn()
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={onClose}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
      { withToaster: true },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    fireEvent.click(within(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .getByRole('button', { name: 'Remover aula' }))

    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText(
      'Esta aula mudou entretanto. O horário foi atualizado.',
    )).toBeInTheDocument()
    expect(onClose).toHaveBeenCalled()
    expect(screen.queryByText(
      'Esta aula mudou entretanto. O horário foi atualizado.',
      { selector: '.alert' },
    )).not.toBeInTheDocument()
  })

  it('moves focus to the remove confirmation and back to the button on Cancelar', () => {
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onRemove={vi.fn()}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    const trigger = screen.getByRole('button', { name: 'Remover aula' })
    trigger.focus()
    expect(trigger).toHaveFocus()
    fireEvent.click(trigger)

    expect(screen.getAllByRole('button', { name: 'Remover aula' })).toHaveLength(1)
    expect(document.activeElement).toHaveAttribute('tabindex', '-1')
    expect(document.activeElement).toHaveTextContent('Remover esta aula?')

    const banner = screen.getByText(/Remover esta aula\?/).closest('.feedback-banner')
    fireEvent.click(within(banner).getByRole('button', { name: 'Cancelar' }))
    expect(screen.getByRole('button', { name: 'Remover aula' })).toHaveFocus()
  })

  it('names every class when removing a joint lesson', () => {
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onRemove={vi.fn()}
        slot={{
          ...futureSlot,
          class_infos: [
            { id: 11, name: '10.º MKT', lesson_log_status: 'PENDING' },
            { id: 12, name: '10.º MAS', lesson_log_status: 'PENDING' },
          ],
        }}
        referenceDate={referenceDate}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))

    expect(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .toHaveTextContent('Sai do horário de todas as turmas: 10.º MKT, 10.º MAS.')
  })

  it('keeps a refusal inside the dialog', async () => {
    const onRemove = vi.fn().mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'lesson_edit_locked', message: 'Esta aula não pode ser mudada à mão.', context: { lock: 'RECORDED' } } },
      },
    })
    const onClose = vi.fn()
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={onClose}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    fireEvent.click(within(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .getByRole('button', { name: 'Remover aula' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Esta aula já tem registo.')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('says that the refused removal could not be removed, with its reason', async () => {
    const onRemove = vi.fn().mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'lesson_edit_refused',
            message: 'The edit breaks: CLASS_BUSY',
            context: { reasons: ['CLASS_BUSY'] },
          },
        },
      },
    })
    renderWithProviders(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onRemove={onRemove}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Remover aula' }))
    fireEvent.click(within(screen.getByText(/Remover esta aula\?/).closest('.feedback-banner'))
      .getByRole('button', { name: 'Remover aula' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'A aula não pode ser removida: turma ocupada. Nada foi mudado.',
    )
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it.each([
    ['without onRemove', {}, undefined],
    ['for a past lesson', { starts_at: '2026-09-10T10:00:00+00:00', ends_at: '2026-09-10T11:00:00+00:00' }, vi.fn()],
    ['recorded, even if reverted', { occurrence_id: 8, occurrence_status: 'REVOKED' }, vi.fn()],
    ['substituted', { block_source: 'operational', operational_block_id: 3 }, vi.fn()],
    ['completed', { lesson_log_status: 'COMPLETED' }, vi.fn()],
  ])('does not offer Remover aula %s', (_label, overrides, onRemove) => {
    render(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        {...(onRemove ? { onRemove } : {})}
        slot={{ ...futureSlot, ...overrides }}
        referenceDate={referenceDate}
      />,
    )

    expect(screen.queryByRole('button', { name: 'Remover aula' })).not.toBeInTheDocument()
  })

  it('does not offer Remover aula to a teacher', () => {
    render(
      <LessonLogModal
        onClose={vi.fn()}
        onRemove={vi.fn()}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    expect(screen.queryByRole('button', { name: 'Remover aula' })).not.toBeInTheDocument()
  })

  it('wraps the footer when move and remove are offered', () => {
    render(
      <LessonLogModal
        isAdmin
        onClose={vi.fn()}
        onMove={vi.fn()}
        onRemove={vi.fn()}
        slot={futureSlot}
        referenceDate={referenceDate}
      />,
    )

    const footer = document.querySelector('.modal-footer')
    expect(footer).toHaveClass('lesson-log-modal__footer')
    expect(screen.getByRole('button', { name: 'Mover aula' })).toBeInTheDocument()
  })
})
