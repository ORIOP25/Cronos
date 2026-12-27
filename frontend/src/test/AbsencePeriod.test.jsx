import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLocation } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import { ApiClientProvider } from '../ApiClientContext'
import Occurrences from '../pages/Occurrences'
import { renderWithRouter } from './testUtils'
import { resetClerkState, setClerkState } from './setup'

const TEACHERS = [
  { id: 7, name: 'Helena Duarte' },
  { id: 8, name: 'Rui Salgado' },
]
const CANDIDATE = {
  teacher_id: 10,
  teacher_name: 'Rui Salgado',
  subject_id: 20,
  subject_name: 'Física',
  justification: 'A turma tem 14 h de Física em falta.',
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function lesson(overrides = {}) {
  return {
    lesson_id: 1,
    date: '2027-03-08',
    start_time: '08:30:00',
    end_time: '09:20:00',
    subject_name: 'Matemática',
    room_name: 'Sala 12',
    classes: [{ id: 1, name: '1.º TGPSI' }],
    state: 'NEW',
    decision: 'SUBSTITUTED',
    substitute_teacher_id: CANDIDATE.teacher_id,
    substitute_subject_id: CANDIDATE.subject_id,
    candidates: [CANDIDATE],
    choice_refused: false,
    ...overrides,
  }
}

function preview(overrides = {}) {
  const lessons = overrides.lessons ?? [lesson()]
  const counts = { substituted: 0, gaps: 0, pending: 0, kept: 0 }
  for (const item of lessons) {
    if (['KEPT_ABSENCE', 'KEPT_GIVEN', 'GROUP'].includes(item.state)) counts.kept += 1
    else if (item.decision === 'SUBSTITUTED') counts.substituted += 1
    else if (item.decision === 'GAP') counts.gaps += 1
    else counts.pending += 1
  }
  const { lessons: _lessons, ...rest } = overrides
  return {
    teacher_id: 7,
    teacher_name: 'Helena Duarte',
    date_from: '2027-03-08',
    date_to: '2027-03-12',
    class_days: 5,
    suggest_dated_rule: false,
    fingerprint: 'fp-1',
    ...counts,
    lessons,
    ...rest,
  }
}

function createApi({ previewHandler, saveHandler } = {}) {
  const calls = { preview: [], save: [] }
  const client = {
    get: vi.fn(async (url) => {
      if (url === '/teachers/') return TEACHERS
      if (url === '/classes/') return []
      if (url === '/subjects/') return []
      if (url === '/occurrences/') return { items: [], total: 0, limit: 100, offset: 0 }
      if (url === '/occurrences/debts') return { total_gaps: 0, total_hours_owed: 0, items: [] }
      return []
    }),
    post: vi.fn(async (url, body) => {
      if (url === '/occurrences/absence-period/preview') {
        const index = calls.preview.length
        calls.preview.push(body)
        if (previewHandler) return previewHandler(body, index)
        return preview()
      }
      if (url === '/occurrences/absence-period') {
        const index = calls.save.length
        calls.save.push(body)
        if (saveHandler) return saveHandler(body, index)
        return preview()
      }
      throw new Error(`Unexpected POST ${url}`)
    }),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  }
  return { client, calls }
}

function changedError() {
  return {
    response: {
      status: 409,
      data: { detail: { code: 'absence_period_changed', message: 'A lista mudou.' } },
    },
  }
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-probe">{location.pathname}{location.search}</output>
}

function renderRegister({ api, url = '/absences?register=1' } = {}) {
  const view = renderWithRouter(
    <ApiClientProvider client={api.client}>
      <Occurrences />
      <LocationProbe />
    </ApiClientProvider>,
    { initialEntries: [url] },
  )
  return { ...view, api }
}

function locationParams() {
  const text = screen.getByTestId('location-probe').textContent
  return new URLSearchParams(text.split('?')[1] ?? '')
}

function changeSelect(name, value) {
  fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } })
}

function dateField(label, value) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

let successToast

beforeEach(() => {
  resetClerkState()
  setClerkState({ orgId: 1 })
  successToast = vi.spyOn(toast, 'success').mockImplementation(() => 'toast-id')
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('absence period screen', () => {
  it('previews after the teacher and both days, filling the last day and refining it', async () => {
    const api = createApi()
    renderRegister({ api })

    expect(screen.getByLabelText('Professor')).toHaveFocus()
    expect(api.calls.preview).toHaveLength(0)

    await screen.findByRole('option', { name: 'Helena Duarte' })
    changeSelect('Professor', '7')
    expect(api.calls.preview).toHaveLength(0)

    dateField('Primeiro dia', '08/03/2027')
    await waitFor(() => expect(screen.getByLabelText('Último dia')).toHaveValue('08/03/2027'))
    await waitFor(() => expect(api.calls.preview).toHaveLength(1))
    expect(api.calls.preview[0]).toMatchObject({
      teacher_id: 7,
      date_from: '2027-03-08',
      date_to: '2027-03-08',
      start_time: null,
      end_time: null,
      without_choice: 'SUGGESTED',
      choices: [],
    })

    dateField('Primeiro dia', '09/03/2027')
    await waitFor(() => expect(screen.getByLabelText('Último dia')).toHaveValue('09/03/2027'))
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))
    expect(api.calls.preview[1]).toMatchObject({ date_from: '2027-03-09', date_to: '2027-03-09' })

    dateField('Último dia', '12/03/2027')
    await waitFor(() => expect(api.calls.preview).toHaveLength(3))
    expect(api.calls.preview[2]).toMatchObject({ date_from: '2027-03-09', date_to: '2027-03-12' })
    expect(locationParams().get('teacher_id')).toBe('7')
    expect(locationParams().get('from')).toBe('2027-03-09')
    expect(locationParams().get('to')).toBe('2027-03-12')
    expect(locationParams().get('register')).toBe('1')
  })

  it('groups the lessons by day and shows the kept and group states as text', async () => {
    const lessons = [
      lesson({ lesson_id: 1 }),
      lesson({ lesson_id: 2, date: '2027-03-08', state: 'KEPT_ABSENCE', decision: null, candidates: [] }),
      lesson({ lesson_id: 3, date: '2027-03-08', state: 'KEPT_GIVEN', decision: null, candidates: [] }),
      lesson({
        lesson_id: 4,
        date: '2027-03-09',
        start_time: '10:30:00',
        end_time: '11:20:00',
        state: 'GROUP',
        decision: null,
        candidates: [],
      }),
      lesson({
        lesson_id: 5,
        date: '2027-03-09',
        start_time: '11:30:00',
        end_time: '12:20:00',
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
        candidates: [],
      }),
    ]
    const api = createApi({ previewHandler: () => preview({ lessons, class_days: 2 }) })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-09' })

    expect(await screen.findByRole('heading', { name: 'Segunda, 8 de março' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Terça, 9 de março' })).toBeInTheDocument()
    expect(screen.getByText('Falta já registada')).toBeInTheDocument()
    expect(screen.getByText('Aula já dada')).toBeInTheDocument()
    expect(screen.getByText('Aula de grupo, sem registo de falta')).toBeInTheDocument()
    expect(screen.getAllByRole('combobox')).toHaveLength(3)
    expect(screen.getByText('Sem substituto livre.')).toBeInTheDocument()
    expect(screen.getByText('5 aulas em 2 dias')).toBeInTheDocument()
    expect(screen.getByText('1 com substituto, 1 por repor')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Registar 2 faltas' })).toBeInTheDocument()
    expect(screen.queryByText('As aulas por decidir impedem gerar o horário até haver decisão.')).not.toBeInTheDocument()
    expect(screen.queryByText(/Para uma ausência longa e conhecida/)).not.toBeInTheDocument()
  })

  it('sends every hand choice to the next preview and shows the chosen value while it waits', async () => {
    const firstRefresh = deferred()
    const secondRefresh = deferred()
    const lessons = [
      lesson({
        lesson_id: 1,
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }),
      lesson({
        lesson_id: 2,
        start_time: '09:30:00',
        end_time: '10:20:00',
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }),
    ]
    const api = createApi({
      previewHandler: (_body, index) => {
        if (index === 0) return preview({ lessons })
        if (index === 1) return firstRefresh.promise
        if (index === 2) return secondRefresh.promise
        throw new Error(`Unexpected preview ${index}`)
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    const firstSelect = await screen.findByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })
    const secondSelect = screen.getByRole('combobox', { name: '09:30 a 10:20, 1.º TGPSI' })
    expect(firstSelect).toHaveValue('gap')

    changeSelect('08:30 a 09:20, 1.º TGPSI', 'sub:10:20')
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))
    expect(api.calls.preview[1].choices).toEqual([{
      lesson_id: 1,
      decision: 'SUBSTITUTED',
      substitute_teacher_id: 10,
      substitute_subject_id: 20,
    }])
    expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('sub:10:20')
    expect(screen.getByRole('heading', { name: 'Segunda, 8 de março' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Registar 2 faltas' })).toBeDisabled()

    await act(async () => {
      firstRefresh.resolve(preview({
        fingerprint: 'fp-2',
        lessons: [
          lesson({ lesson_id: 1 }),
          lesson({
            lesson_id: 2,
            start_time: '09:30:00',
            end_time: '10:20:00',
            decision: 'GAP',
            substitute_teacher_id: null,
            substitute_subject_id: null,
          }),
        ],
      }))
    })
    await waitFor(() => expect(screen.getByText('1 com substituto, 1 por repor')).toBeInTheDocument())

    changeSelect('09:30 a 10:20, 1.º TGPSI', 'pending')
    await waitFor(() => expect(api.calls.preview).toHaveLength(3))
    expect(api.calls.preview[2].choices).toEqual([
      {
        lesson_id: 1,
        decision: 'SUBSTITUTED',
        substitute_teacher_id: 10,
        substitute_subject_id: 20,
      },
      {
        lesson_id: 2,
        decision: 'PENDING',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      },
    ])
    expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('sub:10:20')
    expect(screen.getByRole('combobox', { name: '09:30 a 10:20, 1.º TGPSI' })).toHaveValue('pending')
    expect(screen.getByRole('button', { name: 'Registar 2 faltas' })).toBeDisabled()

    await act(async () => {
      secondRefresh.resolve(preview({
        fingerprint: 'fp-3',
        lessons: [
          lesson({ lesson_id: 1 }),
          lesson({
            lesson_id: 2,
            start_time: '09:30:00',
            end_time: '10:20:00',
            decision: 'PENDING',
            substitute_teacher_id: null,
            substitute_subject_id: null,
          }),
        ],
      }))
    })
    await waitFor(() => expect(screen.getByText('1 com substituto, 0 por repor, 1 por decidir')).toBeInTheDocument())
    expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('sub:10:20')
    expect(screen.getByRole('combobox', { name: '09:30 a 10:20, 1.º TGPSI' })).toHaveValue('pending')
    expect(screen.getByRole('button', { name: 'Registar 2 faltas' })).toBeEnabled()
    expect(secondSelect).toBeInTheDocument()
  })

  it('sends GAP and clears the hand choices when Todas por repor is pressed', async () => {
    const initial = lesson({
      decision: 'GAP',
      substitute_teacher_id: null,
      substitute_subject_id: null,
    })
    const api = createApi({
      previewHandler: (body, index) => {
        if (index === 0) return preview({ lessons: [initial] })
        if (body.without_choice === 'GAP') {
          return preview({ fingerprint: 'fp-gap', lessons: [initial] })
        }
        return preview({ fingerprint: `fp-${index}` })
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    const select = await screen.findByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })
    expect(select).toHaveValue('gap')
    expect(screen.getByRole('button', { name: 'Aceitar sugestões' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Todas por repor' })).toHaveAttribute('aria-pressed', 'false')

    changeSelect('08:30 a 09:20, 1.º TGPSI', 'pending')
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))

    fireEvent.click(screen.getByRole('button', { name: 'Todas por repor' }))
    await waitFor(() => expect(api.calls.preview).toHaveLength(3))
    expect(api.calls.preview[2]).toMatchObject({ without_choice: 'GAP', choices: [] })
    expect(screen.getByRole('button', { name: 'Todas por repor' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Aceitar sugestões' })).toHaveAttribute('aria-pressed', 'false')
    await waitFor(() => expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('gap'))

    fireEvent.click(screen.getByRole('button', { name: 'Aceitar sugestões' }))
    await waitFor(() => expect(api.calls.preview).toHaveLength(4))
    expect(api.calls.preview[3]).toMatchObject({ without_choice: 'SUGGESTED', choices: [] })
    expect(screen.getByRole('button', { name: 'Aceitar sugestões' })).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() => expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('sub:10:20'))
  })

  it('saves the fingerprint and hand choices, toasts and returns to the pending list with the shared invalidations', async () => {
    const initialLessons = [
      lesson({
        lesson_id: 1,
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }),
      lesson({
        lesson_id: 2,
        start_time: '09:30:00',
        end_time: '10:20:00',
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }),
    ]
    const api = createApi({
      previewHandler: (_body, index) => {
        if (index === 0) return preview({ lessons: initialLessons })
        return preview({
          fingerprint: 'fp-save',
          lessons: [
            lesson({
              lesson_id: 1,
              decision: 'PENDING',
              substitute_teacher_id: null,
              substitute_subject_id: null,
            }),
            initialLessons[1],
          ],
        })
      },
      saveHandler: () => ({ ok: true }),
    })
    const view = renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })
    await screen.findByRole('heading', { name: 'Segunda, 8 de março' })
    const invalidate = vi.spyOn(view.queryClient, 'invalidateQueries')

    changeSelect('08:30 a 09:20, 1.º TGPSI', 'pending')
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))
    const saveButton = await screen.findByRole('button', { name: 'Registar 2 faltas' })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    await waitFor(() => expect(api.calls.save).toHaveLength(1))
    expect(api.calls.save[0]).toEqual({
      teacher_id: 7,
      date_from: '2027-03-08',
      date_to: '2027-03-12',
      start_time: null,
      end_time: null,
      without_choice: 'SUGGESTED',
      choices: [{
        lesson_id: 1,
        decision: 'PENDING',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }],
      fingerprint: 'fp-save',
    })
    await waitFor(() => expect(successToast).toHaveBeenCalledWith('Faltas registadas.'))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Faltas e Ocorrências' })).toBeInTheDocument())
    expect(screen.getByTestId('location-probe').textContent).toBe('/absences')
    await waitFor(() => {
      const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
      expect(keys).toEqual(expect.arrayContaining([
        ['occurrences', 1],
        ['debts', 1],
        ['weekSchedule', 1],
        ['classes', 1],
        ['substitute-recommendations', 1],
        ['substitute-diagnostics', 1],
        ['dashboard', 1],
        ['teacher-progress', 1],
      ]))
    })
  })

  it('shows the stale message after 409, asks for a new preview and keeps the choices that still exist', async () => {
    const first = lesson({
      lesson_id: 1,
      decision: 'SUBSTITUTED',
    })
    const second = lesson({
      lesson_id: 2,
      start_time: '09:30:00',
      end_time: '10:20:00',
      decision: 'SUBSTITUTED',
    })
    const api = createApi({
      previewHandler: (body, index) => {
        if (index === 0) return preview({ lessons: [first, second] })
        if (index === 1) {
          return preview({
            fingerprint: 'fp-2',
            lessons: [
              lesson({
                lesson_id: 1,
                decision: 'GAP',
                substitute_teacher_id: null,
                substitute_subject_id: null,
              }),
              second,
            ],
          })
        }
        if (index === 2) {
          return preview({
            fingerprint: 'fp-3',
            lessons: [
              lesson({
                lesson_id: 1,
                decision: 'GAP',
                substitute_teacher_id: null,
                substitute_subject_id: null,
              }),
              lesson({
                lesson_id: 2,
                start_time: '09:30:00',
                end_time: '10:20:00',
                decision: 'PENDING',
                substitute_teacher_id: null,
                substitute_subject_id: null,
              }),
            ],
          })
        }
        // Somebody else registered lesson 2: the server refuses a choice for it.
        if (body.choices.some((choice) => choice.lesson_id === 2)) throw changedError()
        const chosen = body.choices.length === 1
        return preview({
          fingerprint: chosen ? 'fp-new' : 'fp-plain',
          lessons: [
            chosen
              ? lesson({ lesson_id: 1, decision: 'GAP', substitute_teacher_id: null, substitute_subject_id: null })
              : first,
            { ...second, state: 'KEPT_ABSENCE', decision: null, candidates: [] },
          ],
        })
      },
      saveHandler: (_body, index) => {
        if (index === 0) throw changedError()
        return { ok: true }
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })
    await screen.findByRole('heading', { name: 'Segunda, 8 de março' })

    changeSelect('08:30 a 09:20, 1.º TGPSI', 'gap')
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))
    changeSelect('09:30 a 10:20, 1.º TGPSI', 'pending')
    await waitFor(() => expect(api.calls.preview).toHaveLength(3))

    const saveButton = await screen.findByRole('button', { name: 'Registar 2 faltas' })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)

    expect(await screen.findByText('A lista de aulas mudou. Veja a lista atualizada.')).toBeInTheDocument()
    expect(await screen.findByText('Falta já registada')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('combobox', { name: '09:30 a 10:20, 1.º TGPSI' })).not.toBeInTheDocument())
    expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveValue('gap')
    expect(screen.getByText('A lista de aulas mudou. Veja a lista atualizada.')).toBeInTheDocument()

    const nextSave = await screen.findByRole('button', { name: 'Registar 1 falta' })
    await waitFor(() => expect(nextSave).toBeEnabled())
    fireEvent.click(nextSave)
    await waitFor(() => expect(api.calls.save).toHaveLength(2))
    expect(api.calls.save[1]).toEqual({
      teacher_id: 7,
      date_from: '2027-03-08',
      date_to: '2027-03-12',
      start_time: null,
      end_time: null,
      without_choice: 'SUGGESTED',
      choices: [{
        lesson_id: 1,
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }],
      fingerprint: 'fp-new',
    })
  })

  it('counts the days that it shows and hides the decision buttons when nothing is left to decide', async () => {
    const group = lesson({ state: 'GROUP', decision: null, candidates: [] })
    const api = createApi({ previewHandler: () => preview({ lessons: [group], class_days: 0 }) })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    expect(await screen.findByText('1 aula em 1 dia')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Aceitar sugestões' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Todas por repor' })).not.toBeInTheDocument()
  })

  it('never lets an older answer replace a newer one and shows one loading state while waiting', async () => {
    const firstRequest = deferred()
    const secondRequest = deferred()
    const api = createApi({
      previewHandler: (_body, index) => {
        if (index === 0) return firstRequest.promise
        if (index === 1) return secondRequest.promise
        throw new Error(`Unexpected preview ${index}`)
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    await waitFor(() => expect(api.calls.preview).toHaveLength(1))
    expect(screen.getByText('A carregar…')).toBeInTheDocument()

    dateField('Primeiro dia', '09/03/2027')
    await waitFor(() => expect(api.calls.preview).toHaveLength(2))
    expect(api.calls.preview[1]).toMatchObject({ date_from: '2027-03-09', date_to: '2027-03-12' })

    await act(async () => {
      secondRequest.resolve(preview({
        fingerprint: 'fp-newer',
        lessons: [lesson({ lesson_id: 1, subject_name: 'Nova', date: '2027-03-09' })],
      }))
    })
    expect(await screen.findByText('Nova, Sala 12')).toBeInTheDocument()

    await act(async () => {
      firstRequest.resolve(preview({
        fingerprint: 'fp-older',
        lessons: [lesson({ lesson_id: 9, subject_name: 'Antiga', date: '2027-03-08' })],
      }))
    })
    await waitFor(() => expect(screen.queryByText('Antiga, Sala 12')).not.toBeInTheDocument())
    expect(screen.getByText('Nova, Sala 12')).toBeInTheDocument()
  })

  it('shows the empty message and no bar when there are no lessons', async () => {
    const api = createApi({
      previewHandler: () => preview({ lessons: [], class_days: 0, fingerprint: 'fp-empty' }),
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    expect(await screen.findByText('Não há aulas nesses dias.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Registar \d+ falta/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/com substituto,/)).not.toBeInTheDocument()
  })

  it('refuses 32 days next to the last day without making a request', async () => {
    const api = createApi({
      previewHandler: () => {
        throw new Error('32 days must not request a preview')
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-01&to=2027-04-01' })

    expect(await screen.findByText('Uma falta tem no máximo 31 dias.')).toBeInTheDocument()
    expect(screen.getByLabelText('Último dia')).toHaveAccessibleDescription('Uma falta tem no máximo 31 dias.')
    expect(api.calls.preview).toHaveLength(0)
  })

  it('refuses a last day before the first without making a request', async () => {
    const api = createApi({
      previewHandler: () => {
        throw new Error('an inverted period must not request a preview')
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-12&to=2027-03-08' })

    expect(await screen.findByText('O último dia não pode ser antes do primeiro.')).toBeInTheDocument()
    expect(api.calls.preview).toHaveLength(0)
  })

  it('shows the dated rule shortcut above the list for a long absence', async () => {
    const api = createApi({
      previewHandler: () => preview({ class_days: 6, suggest_dated_rule: true }),
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-15' })

    const ruleText = 'Para uma ausência longa e conhecida, crie antes uma regra com datas: a falta precisa de substituto em cada aula, a regra refaz o horário.'
    const ruleSentence = await screen.findByText(ruleText)
    expect(ruleSentence).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Criar regra' })).toHaveAttribute('href', '/school-rules')
    const banner = ruleSentence.closest('[role="status"]')
    expect(within(banner).getByRole('link', { name: 'Criar regra' })).toBeInTheDocument()
    expect(screen.queryByText('As aulas por decidir impedem gerar o horário até haver decisão.')).not.toBeInTheDocument()
  })

  it('shows the hours and the class names in the row and its accessible name', async () => {
    const api = createApi({
      previewHandler: () => preview({
        lessons: [lesson({
          classes: [
            { id: 2, name: '2.º TAS' },
            { id: 3, name: '2.º TCP' },
          ],
        })],
      }),
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    const select = await screen.findByRole('combobox', { name: '08:30 a 09:20, 2.º TAS + 2.º TCP' })
    expect(select).toBeInTheDocument()
    expect(screen.getByText('08:30 a 09:20')).toBeInTheDocument()
    expect(screen.getByText('2.º TAS + 2.º TCP')).toBeInTheDocument()
    expect(screen.getByText('Matemática, Sala 12')).toBeInTheDocument()
  })

  it('shows the pending sentence and count when lessons remain to decide', async () => {
    const api = createApi({
      previewHandler: () => preview({
        lessons: [lesson({
          decision: 'PENDING',
          substitute_teacher_id: null,
          substitute_subject_id: null,
        })],
      }),
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    expect(await screen.findByText(
      'As aulas por decidir impedem gerar o horário até haver decisão.',
    )).toBeInTheDocument()
    expect(screen.getByText('0 com substituto, 0 por repor, 1 por decidir')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Registar 1 falta' })).toBeInTheDocument()
  })

  it('shows the refused substitute in the error style under its select', async () => {
    const api = createApi({
      previewHandler: () => preview({
        lessons: [lesson({ choice_refused: true })],
      }),
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    const message = await screen.findByText('O substituto escolhido deixou de estar livre. Escolha outro.')
    expect(message).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('combobox', { name: '08:30 a 09:20, 1.º TGPSI' })).toHaveAttribute('aria-invalid', 'true')
  })

  it('shows the Portuguese message of a 422 preview error', async () => {
    const api = createApi({
      previewHandler: () => {
        throw {
          response: {
            status: 422,
            data: { detail: 'A data final não pode estar no passado.' },
          },
        }
      },
    })
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })

    expect(await screen.findByText('A data final não pode estar no passado.')).toBeInTheDocument()
  })

  it('opens part of the day, sends both times and clears them with Dia inteiro', async () => {
    const api = createApi()
    renderRegister({ api, url: '/absences?register=1&teacher_id=7&from=2027-03-08&to=2027-03-12' })
    await screen.findByRole('heading', { name: 'Segunda, 8 de março' })
    expect(api.calls.preview[0]).toMatchObject({ start_time: null, end_time: null })

    fireEvent.click(screen.getByRole('button', { name: 'Só parte do dia' }))
    expect(screen.getByLabelText('Falta a partir das')).toBeInTheDocument()
    expect(screen.getByLabelText('Falta até às')).toBeInTheDocument()
    expect(locationParams().has('from_time')).toBe(true)
    expect(locationParams().has('to_time')).toBe(true)

    fireEvent.change(screen.getByLabelText('Falta a partir das'), { target: { value: '09:00' } })
    fireEvent.change(screen.getByLabelText('Falta até às'), { target: { value: '12:30' } })
    await waitFor(() => expect(api.calls.preview.at(-1)).toMatchObject({
      start_time: '09:00',
      end_time: '12:30',
    }))
    expect(locationParams().get('from_time')).toBe('09:00')
    expect(locationParams().get('to_time')).toBe('12:30')

    const callsBeforeClear = api.calls.preview.length
    fireEvent.click(screen.getByRole('button', { name: 'Dia inteiro' }))
    await waitFor(() => expect(api.calls.preview.length).toBeGreaterThan(callsBeforeClear))
    expect(api.calls.preview.at(-1)).toMatchObject({ start_time: null, end_time: null })
    expect(screen.queryByLabelText('Falta a partir das')).not.toBeInTheDocument()
    expect(locationParams().has('from_time')).toBe(false)
    expect(locationParams().has('to_time')).toBe(false)
  })
})
