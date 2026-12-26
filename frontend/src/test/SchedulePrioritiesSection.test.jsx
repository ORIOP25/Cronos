import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SchoolConfig from '../pages/SchoolConfig'
import { renderWithRouter } from './testUtils'

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    put: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

import apiClient from '../apiClient'

const DEFAULTS = {
  teacher_gaps: 2,
  class_gaps: 2,
  teacher_single_lessons: 2,
  class_single_lessons: 2,
  teacher_preferences: 3,
  class_preferences: 2,
  class_same_room: 2,
  weekly_stability: 2,
  subject_pace: 3,
  update_stability: 3,
  subject_together: 2,
}

const WARNINGS = {
  'Evitar tempos livres dos professores': 'Atenção: Em Prioridade máxima, muitos mais professores podem vir à escola para uma só aula.',
  'Respeitar Aulas e Adicionais dos professores': 'Atenção: Numa escola com o horário muito cheio, Muito importante e Prioridade máxima podem dar o mesmo horário.',
  'Manter o horário igual de semana para semana': 'Atenção: Em Prioridade máxima, os tempos livres dos professores podem duplicar, os das turmas aumentam, e o ano acaba mais tarde.',
  'Avançar as disciplinas ao mesmo ritmo': 'Atenção: Em Ignorar, o horário tende a piorar noutros critérios: mais tempos livres e mais blocos Adicionais dos professores, e o ano acaba mais tarde.',
}

const INTRO =
  'Escolha a importância de cada critério. O Cronos equilibra-os segundo estes valores. As regras obrigatórias (blocos em branco, presença mínima, almoço, tipo de sala e datas do ano letivo) nunca se quebram. O Cronos acaba sempre os módulos o mais cedo possível, para deixar margem para recuperar faltas e ocorrências. Os critérios abaixo decidem como, e alguns podem atrasar o fim do ano.'

const CRITERIA = [
  'Evitar tempos livres dos professores',
  'Evitar tempos livres das turmas',
  'Evitar que um professor venha à escola para uma só aula',
  'Evitar que uma turma venha à escola para uma só aula',
  'Respeitar Aulas e Adicionais dos professores',
  'Respeitar Aulas e Adicionais das turmas',
  'Manter a turma na mesma sala',
  'Manter o horário igual de semana para semana',
  'Avançar as disciplinas ao mesmo ritmo',
  'Reduzir alterações ao horário publicado',
  'Juntar as aulas da mesma disciplina',
]

const PRIORITIES_RESPONSE = { levels: DEFAULTS, defaults: DEFAULTS }

describe('Schedule priorities configuration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiClient.get.mockImplementation((url) => {
      if (url === '/school/settings/') {
        return Promise.resolve({
          school_start_date: '2026-09-15',
          school_hard_end_date: '2027-07-31',
          repair_stability_window_days: 14,
        })
      }
      if (url === '/school/settings/schedule-priorities') {
        return Promise.resolve(PRIORITIES_RESPONSE)
      }
      return Promise.resolve([])
    })
    apiClient.put.mockImplementation((_url, payload) => Promise.resolve({
      levels: payload.levels,
      defaults: DEFAULTS,
    }))
  })

  it('shows each criterion with five accessible levels and the exact guidance', async () => {
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))

    expect(await screen.findByText(INTRO)).toBeInTheDocument()

    expect(screen.queryByText('Acabar os módulos o mais cedo possível.')).not.toBeInTheDocument()
    expect(screen.getAllByRole('radiogroup')).toHaveLength(11)
    for (const criterion of CRITERIA) {
      const fieldset = screen.getByText(criterion).closest('fieldset')
      expect(fieldset).not.toBeNull()
      expect(within(fieldset).getAllByRole('radio')).toHaveLength(5)
    }
    expect(screen.getAllByRole('radio')).toHaveLength(55)
    expect(screen.getByText('No mesmo dia, as aulas de uma disciplina ficam seguidas e no mesmo turno (manhã ou tarde).')).toBeInTheDocument()
    expect(screen.getByText(/O professor pode ficar com muitas horas vazias entre aulas/)).toBeInTheDocument()
    expect(screen.getByText(/O Cronos só usa um bloco Adicionais quando o horário não caberia de outra forma/)).toBeInTheDocument()
    expect(screen.getAllByText(/^Nível recomendado: /)).toHaveLength(11)
    expect(within(screen.getByText(CRITERIA[0]).closest('fieldset')).getByText('Nível recomendado: Importante'))
      .toBeInTheDocument()
    // Criteria 4 and 5 count whole days with a single lesson (owner, 21 Oct 2026).
    expect(screen.getByText(/^Dias em que o professor tem uma única aula/)).toBeInTheDocument()
    expect(screen.getByText(/^Dias em que a turma tem uma única aula/)).toBeInTheDocument()
    expect(screen.queryByText(/Turnos \(manhã ou tarde\)/)).not.toBeInTheDocument()
  })

  it('keeps levels visible while the detailed impacts are collapsed', async () => {
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))
    const fieldset = (await screen.findByText(CRITERIA[0])).closest('fieldset')
    const explanation = within(fieldset).getByText('O que muda?').closest('details')
    expect(explanation).not.toHaveAttribute('open')
    expect(within(fieldset).getByRole('radio', { name: 'Importante' })).toBeChecked()
    fireEvent.click(within(fieldset).getByText('O que muda?'))
    expect(explanation).toHaveAttribute('open')
  })

  it('groups reset and save at the end of the form, with save last', async () => {
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))
    const actions = await screen.findByRole('group', { name: 'Ações das prioridades' })
    expect(within(actions).getAllByRole('button').map((button) => button.textContent.trim())).toEqual(['Repor valores recomendados', 'Guardar prioridades'])
    expect(actions).toHaveClass('justify-content-end')
  })

  it('shows the warnings as discreet secondary text after the impact lines, only where they exist', async () => {
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))

    await screen.findByText(CRITERIA[0])
    expect(screen.getAllByText(/^Atenção: /)).toHaveLength(Object.keys(WARNINGS).length)
    for (const criterion of CRITERIA) {
      const fieldset = screen.getByText(criterion).closest('fieldset')
      const warningText = WARNINGS[criterion]
      if (!warningText) {
        expect(within(fieldset).queryByText(/^Atenção: /)).not.toBeInTheDocument()
        continue
      }
      const warning = within(fieldset).getByText(warningText)
      const highest = within(fieldset).getByText(/^Prioridade máxima:/)
      const recommended = within(fieldset).getByText(/^Nível recomendado:/)
      expect(warning.tagName).toBe('P')
      expect(warning).toHaveClass('small', 'text-body-secondary')
      expect(warning.closest('.alert')).toBeNull()
      expect(highest.compareDocumentPosition(warning) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(warning.compareDocumentPosition(recommended) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it('saves the selected level and resets the draft from server defaults without saving', async () => {
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))

    const classGaps = await screen.findByText('Evitar tempos livres das turmas')
    const fieldset = classGaps.closest('fieldset')
    const veryImportant = within(fieldset).getByRole('radio', { name: 'Muito importante' })
    fireEvent.click(veryImportant)
    expect(veryImportant).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Guardar prioridades' }))
    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/school/settings/schedule-priorities',
      { levels: { ...DEFAULTS, class_gaps: 3 } },
    ))
    expect(await screen.findByText(
      'Prioridades guardadas. A próxima geração ou atualização usa estes valores.',
    )).toBeInTheDocument()

    fireEvent.click(within(fieldset).getByRole('radio', { name: 'Importante' }))
    fireEvent.click(screen.getByRole('button', { name: 'Repor valores recomendados' }))
    expect(within(fieldset).getByRole('radio', { name: 'Importante' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(apiClient.put).toHaveBeenCalledTimes(1)
  })

  it('keeps the submitted draft locked until its save finishes', async () => {
    const finishRequests = []
    apiClient.put.mockImplementation((_url, payload) => new Promise((resolve) => {
      finishRequests.push(() => resolve({ levels: payload.levels, defaults: DEFAULTS }))
    }))

    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))

    const fieldset = (await screen.findByText('Evitar tempos livres das turmas')).closest('fieldset')
    const veryImportant = within(fieldset).getByRole('radio', { name: 'Muito importante' })
    fireEvent.click(within(fieldset).getByText('Muito importante', { exact: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Guardar prioridades' }))
    await waitFor(() => expect(apiClient.put).toHaveBeenCalledTimes(1))

    try {
      const pendingSave = screen.getByRole('button', { name: /A guardar…/ })
      expect(pendingSave).toBeDisabled()
      expect(pendingSave.querySelector('.spinner-border')).toBeInTheDocument()
      fireEvent.click(within(fieldset).getByText('Prioridade máxima', { exact: true }))
      fireEvent.click(screen.getByRole('button', { name: 'Repor valores recomendados' }))
      fireEvent.click(pendingSave)

      expect(apiClient.put).toHaveBeenCalledTimes(1)
      expect(veryImportant).toBeChecked()
      expect(screen.getByRole('button', { name: 'Repor valores recomendados' })).toBeDisabled()
    } finally {
      for (const finishRequest of finishRequests) finishRequest()
    }

    expect(await screen.findByText(
      'Prioridades guardadas. A próxima geração ou atualização usa estes valores.',
    )).toBeInTheDocument()
    fireEvent.click(within(fieldset).getByText('Prioridade máxima', { exact: true }))
    expect(within(fieldset).getByRole('radio', { name: 'Prioridade máxima' })).toBeChecked()
  })

  it('shows the shared loading state while the priorities load', async () => {
    apiClient.get.mockImplementation(() => new Promise(() => {}))
    renderWithRouter(<SchoolConfig />, { initialEntries: ['/config?tab=priorities'] })

    expect(await screen.findByRole('heading', { name: 'A carregar as prioridades' })).toBeInTheDocument()
    expect(document.querySelector('.state-panel--loading')).toBeInTheDocument()
  })

  it('uses FeedbackBanner instead of raw alert boxes for load error, save success, and save error', async () => {
    apiClient.get.mockImplementation((url) => {
      if (url === '/school/settings/schedule-priorities') {
        return Promise.reject({ response: { status: 500 } })
      }
      return Promise.resolve({})
    })
    const first = renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))
    const loadAlert = await screen.findByRole('alert')
    expect(loadAlert).toHaveClass('feedback-banner--danger')
    expect(loadAlert).not.toHaveClass('alert')
    first.unmount()

    apiClient.get.mockImplementation((url) => (
      url === '/school/settings/schedule-priorities' ? Promise.resolve(PRIORITIES_RESPONSE) : Promise.resolve({})
    ))
    apiClient.put.mockRejectedValueOnce({ response: { status: 400 } })
    renderWithRouter(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Prioridades do horário' }))
    await screen.findByText(CRITERIA[0])

    fireEvent.click(screen.getByRole('button', { name: 'Guardar prioridades' }))
    const saveError = await screen.findByRole('alert')
    expect(saveError).toHaveClass('feedback-banner--danger')
    expect(saveError).not.toHaveClass('alert')

    apiClient.put.mockResolvedValueOnce(PRIORITIES_RESPONSE)
    fireEvent.click(screen.getByRole('button', { name: 'Guardar prioridades' }))
    const saveSuccess = await screen.findByRole('status')
    expect(saveSuccess).toHaveClass('feedback-banner--success')
    expect(saveSuccess).not.toHaveClass('alert')
  })
})
