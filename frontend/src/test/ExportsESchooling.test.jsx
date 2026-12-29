import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Exports from '../pages/Exports'
import SchoolConfig from '../pages/SchoolConfig'
import { renderWithRouter } from './testUtils'

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

import apiClient from '../apiClient'

const NOTICE = 'O ficheiro fica disponível quando a escola entregar o modelo oficial.'
const SWITCH = 'Passar horários para o eSchooling'

function contextData(overrides = {}) {
  return {
    date_from: '2026-09-21',
    date_to: '2026-09-25',
    published_until: '2026-09-25',
    publish_by_periods_enabled: true,
    unpublished_warning: false,
    show_building: false,
    revision_number: 12,
    active_class_count: 2,
    active_teacher_count: 1,
    history: [],
    ...overrides,
  }
}

function verifyData(overrides = {}) {
  return {
    enabled: true,
    date_from: '2026-09-21',
    date_to: '2026-09-25',
    file_available: false,
    file_notice: NOTICE,
    ready_count: 0,
    total_rows: 0,
    missing_code_lessons: 0,
    missing_codes: [],
    manual_items: [],
    rows: [],
    can_mark_passed: true,
    last_passed: null,
    changes: [],
    change_hours: 0,
    ...overrides,
  }
}

function lessonRow(overrides = {}) {
  return {
    class_id: 1,
    subject_id: 1,
    teacher_id: 10,
    room_id: 20,
    school_date: '2026-09-21',
    start_time: '09:00',
    duration_minutes: 60,
    cancelled: false,
    class_code: 'C1',
    class_name: '10A',
    grade_level: 10,
    subject_code: 'S1',
    subject_name: 'Matemática',
    teacher_process_number: 'P1',
    teacher_name: 'Prof',
    room_code: 'R1',
    room_name: 'Sala 1',
    ...overrides,
  }
}

function changeLesson(overrides = {}) {
  return {
    school_date: '2026-09-21',
    start_time: '09:00',
    duration_minutes: 60,
    cancelled: false,
    class_name: '10A',
    subject_name: 'Matemática',
    teacher_name: 'Prof',
    room_name: 'Sala 1',
    ...overrides,
  }
}

const MISSING_CODES = [
  {
    entity_type: 'room',
    entity_id: 12,
    name: 'Sala 1',
    affected_lessons: 3,
    current_code: null,
    course_id: null,
    member_id: null,
  },
  {
    entity_type: 'class',
    entity_id: 7,
    name: '10A',
    affected_lessons: 2,
    current_code: null,
    course_id: 4,
    member_id: null,
  },
  {
    entity_type: 'subject',
    entity_id: 9,
    name: 'Matemática',
    affected_lessons: 1,
    current_code: null,
    course_id: null,
    member_id: null,
  },
  {
    entity_type: 'teacher',
    entity_id: 11,
    name: 'Ana Silva',
    affected_lessons: 2,
    current_code: null,
    course_id: null,
    member_id: 21,
  },
  {
    entity_type: 'room',
    entity_id: null,
    name: 'Sem sala',
    affected_lessons: 1,
    current_code: null,
    course_id: null,
    member_id: null,
  },
]

let verifyState
let contextState
let settingsEnabled

function renderExports() {
  return renderWithRouter(<Exports />, { initialEntries: ['/exports'], withToaster: true })
}

function rowFor(name) {
  return screen.getByText(name).closest('li')
}

beforeEach(() => {
  vi.clearAllMocks()
  verifyState = verifyData({ enabled: false })
  contextState = contextData()
  settingsEnabled = false
  apiClient.get.mockImplementation((url) => {
    if (url === '/exports/context') return Promise.resolve(contextState)
    if (url === '/exports/eschooling/verify') return Promise.resolve(verifyState)
    if (url === '/exports/eschooling/settings') return Promise.resolve({ enabled: settingsEnabled })
    return Promise.reject(new Error(`Unexpected GET ${url}`))
  })
  apiClient.put.mockImplementation((url, payload) => {
    if (url === '/exports/eschooling/settings') {
      settingsEnabled = payload.enabled
      return Promise.resolve({ enabled: settingsEnabled })
    }
    return Promise.resolve(payload)
  })
  apiClient.patch.mockResolvedValue({})
  apiClient.post.mockImplementation(async (url, payload) => {
    if (url === '/exports/eschooling/mark-passed') {
      return {
        date_from: payload.date_from,
        date_to: payload.date_to,
        revision_number: 13,
        sha256: 'b'.repeat(64),
        file_name: `eschooling-${payload.date_from}-${payload.date_to}.json`,
        created_at: '2026-09-25T10:00:00Z',
      }
    }
    return payload
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Exportar com eSchooling', () => {
  it('esconde a área do eSchooling quando a opção está desligada', async () => {
    renderExports()

    expect(await screen.findByRole('heading', { name: 'Exportar' })).toBeInTheDocument()
    await waitFor(() => expect(apiClient.get).toHaveBeenCalledWith(
      '/exports/eschooling/verify',
      { params: {} },
    ))
    expect(screen.queryByRole('heading', { name: 'eSchooling' })).not.toBeInTheDocument()
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'PDF' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Registo de exportações' })).toBeInTheDocument()
  })

  it('mostra o aviso, os totais, as listas manuais, as mudanças, as aulas e a última passagem', async () => {
    verifyState = verifyData({
      ready_count: 5,
      total_rows: 5,
      missing_code_lessons: 2,
      change_hours: 2,
      last_passed: {
        date_from: '2026-09-21',
        date_to: '2026-09-25',
        created_at: '2026-09-21T10:00:00Z',
        revision_number: 1,
        exported_by_name: 'Admin',
      },
      manual_items: [
        {
          reason: 'group',
          label_pt: 'Aula de grupo com várias turmas',
          school_date: '2026-09-22',
          start_time: '09:00',
          end_time: '10:00',
          class_ids: [1, 2],
          class_names: ['10A', '10B'],
          subject_id: null,
          subject_name: null,
          teacher_id: 10,
          teacher_name: 'Prof',
          room_id: 20,
          room_name: 'Sala 1',
        },
        {
          reason: 'no_subject',
          label_pt: 'Atividade sem disciplina',
          school_date: '2026-09-23',
          start_time: '11:00',
          end_time: '12:00',
          class_ids: [3],
          class_names: ['11A'],
          subject_id: null,
          subject_name: null,
          teacher_id: null,
          teacher_name: null,
          room_id: null,
          room_name: null,
        },
      ],
      changes: [
        {
          change_type: 'ROOM_CHANGED',
          label_pt: 'mudou de sala',
          before: changeLesson({ room_name: 'Sala 1' }),
          after: changeLesson({ room_name: 'Sala 2' }),
        },
        {
          change_type: 'REMOVED',
          label_pt: 'removida',
          before: changeLesson({ cancelled: true }),
          after: null,
        },
      ],
      rows: [
        lessonRow(),
        lessonRow({
          class_id: 2,
          class_code: 'C2',
          class_name: '10B',
          subject_code: 'S2',
          subject_name: 'Física',
          teacher_process_number: 'P2',
          teacher_name: 'Prof. B',
          room_code: 'R2',
          room_name: 'Sala 2',
          school_date: '2026-09-22',
          start_time: '10:00',
          duration_minutes: 50,
          cancelled: true,
        }),
      ],
    })
    renderExports()

    expect(await screen.findByRole('heading', { name: 'eSchooling' })).toBeInTheDocument()
    expect(screen.getByText(NOTICE)).toBeInTheDocument()
    expect(screen.getByText('5 aulas prontas')).toBeInTheDocument()
    expect(screen.getByText('2 aulas com código em falta')).toBeInTheDocument()
    expect(screen.getByText('2 horas mudadas')).toBeInTheDocument()
    expect(screen.getByText(/Última passagem: 21\/09\/2026 – 25\/09\/2026/)).toBeInTheDocument()

    const manualHeading = screen.getByRole('heading', { name: 'Tratar à mão' })
    expect(manualHeading).toBeInTheDocument()
    const manualTable = screen.getByRole('table', { name: 'Tratar à mão' })
    expect(within(manualTable).getByText('Aula de grupo com várias turmas')).toBeInTheDocument()
    expect(within(manualTable).getByText('22/09/2026')).toBeInTheDocument()
    expect(within(manualTable).getByText('09:00 – 10:00')).toBeInTheDocument()
    expect(within(manualTable).getByText('10A, 10B')).toBeInTheDocument()
    expect(within(manualTable).getByText('Prof')).toBeInTheDocument()
    expect(within(manualTable).getByText('Sala 1')).toBeInTheDocument()
    expect(within(manualTable).getByText('Atividade sem disciplina')).toBeInTheDocument()
    expect(within(manualTable).getByText('11A')).toBeInTheDocument()

    const changesHeading = screen.getByRole('heading', { name: 'Mudanças desde a última passagem' })
    expect(changesHeading).toBeInTheDocument()
    const changesTable = screen.getByRole('table', { name: 'Mudanças desde a última passagem' })
    expect(within(changesTable).getByText('mudou de sala')).toBeInTheDocument()
    expect(within(changesTable).getByText('removida')).toBeInTheDocument()
    expect(within(changesTable).getByText('Antes')).toBeInTheDocument()
    expect(within(changesTable).getByText('Depois')).toBeInTheDocument()
    expect(within(changesTable).getByText('Sala 2')).toBeInTheDocument()
    expect(within(changesTable).getByText('Sem aula')).toBeInTheDocument()

    const rowsHeading = screen.getByRole('heading', { name: 'Aulas para passar à mão' })
    expect(rowsHeading).toBeInTheDocument()
    const lessonsTable = screen.getByRole('table', { name: 'Aulas para passar à mão' })
    expect(within(lessonsTable).getByText('21/09/2026', { exact: true })).toBeInTheDocument()
    expect(within(lessonsTable).getByText('09:00')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('60 min')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('10A')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('C1')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('Matemática')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('S1')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('P1')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('R1')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('Normal')).toBeInTheDocument()
    expect(within(lessonsTable).getByText('Sem aula')).toBeInTheDocument()

    expect(screen.getByRole('button', { name: 'Marcar como passado' })).toBeEnabled()
  })

  it('usa os totais no singular e mostra o estado vazio compacto', async () => {
    verifyState = verifyData({
      ready_count: 1,
      missing_code_lessons: 1,
      change_hours: 1,
      rows: [],
      missing_codes: [],
      manual_items: [],
    })
    renderExports()

    expect(await screen.findByRole('heading', { name: 'eSchooling' })).toBeInTheDocument()
    expect(screen.getByText('1 aula pronta')).toBeInTheDocument()
    expect(screen.getByText('1 aula com código em falta')).toBeInTheDocument()
    expect(screen.getByText('1 hora mudada')).toBeInTheDocument()
    expect(screen.getByText('Sem aulas neste período.')).toBeInTheDocument()
  })

  it('guarda os códigos em falta nas rotas reais de cada tipo e ignora linhas sem entidade', async () => {
    const user = userEvent.setup()
    verifyState = verifyData({
      missing_code_lessons: 9,
      missing_codes: MISSING_CODES,
    })
    renderExports()

    expect(await screen.findByRole('heading', { name: 'Códigos em falta' })).toBeInTheDocument()

    const roomRow = rowFor('Sala 1')
    expect(within(roomRow).getByText('Sala')).toBeInTheDocument()
    expect(within(roomRow).getByText('3 aulas')).toBeInTheDocument()
    const roomInput = within(roomRow).getByRole('textbox')
    await user.type(roomInput, '  R1  ')
    await user.click(within(roomRow).getByRole('button', { name: 'Guardar' }))
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith(
      '/rooms/12',
      { external_code: 'R1' },
    ))
    expect(await screen.findByText('Código guardado.')).toBeInTheDocument()

    const classRow = rowFor('10A')
    expect(within(classRow).getByText('Turma')).toBeInTheDocument()
    expect(within(classRow).getByText('2 aulas')).toBeInTheDocument()
    await user.type(within(classRow).getByRole('textbox'), 'C1')
    await user.click(within(classRow).getByRole('button', { name: 'Guardar' }))
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith(
      '/courses/4/classes/7',
      { external_code: 'C1' },
    ))

    const subjectRow = rowFor('Matemática')
    expect(within(subjectRow).getByText('Disciplina')).toBeInTheDocument()
    expect(within(subjectRow).getByText('1 aula')).toBeInTheDocument()
    expect(within(subjectRow).getByText('Vale para todas as turmas sem código próprio.')).toBeInTheDocument()
    const subjectInput = within(subjectRow).getByRole('textbox')
    expect(subjectInput).toHaveAccessibleDescription('Vale para todas as turmas sem código próprio.')
    await user.type(subjectInput, 'S1')
    await user.click(within(subjectRow).getByRole('button', { name: 'Guardar' }))
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith(
      '/subjects/9',
      { external_code: 'S1' },
    ))

    const teacherRow = rowFor('Ana Silva')
    expect(within(teacherRow).getByText('Professor')).toBeInTheDocument()
    await user.type(within(teacherRow).getByRole('textbox'), 'P1')
    await user.click(within(teacherRow).getByRole('button', { name: 'Guardar' }))
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith(
      '/members/21',
      { process_number: 'P1' },
    ))

    const noEntityRow = rowFor('Sem sala')
    expect(within(noEntityRow).getByText('Sem registo associado para guardar código aqui.')).toBeInTheDocument()
    expect(within(noEntityRow).queryByRole('textbox')).not.toBeInTheDocument()
    expect(within(noEntityRow).queryByRole('button', { name: 'Guardar' })).not.toBeInTheDocument()

    expect(apiClient.patch).toHaveBeenCalledTimes(4)
    expect(apiClient.patch).not.toHaveBeenCalledWith(expect.stringContaining('/null'), expect.anything())
  })

  it('não guarda código vazio e mostra o erro da API junto da linha', async () => {
    const user = userEvent.setup()
    verifyState = verifyData({
      missing_code_lessons: 3,
      missing_codes: [MISSING_CODES[0], MISSING_CODES[1]],
    })
    apiClient.patch.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'external_code_in_use', message: 'duplicado' } },
      },
    })
    renderExports()

    const roomRow = await waitFor(() => {
      const row = rowFor('Sala 1')
      expect(row).not.toBeNull()
      return row
    })
    await user.type(within(roomRow).getByRole('textbox'), '   ')
    await user.click(within(roomRow).getByRole('button', { name: 'Guardar' }))
    expect(within(roomRow).getByText('Indique o código.')).toBeInTheDocument()
    expect(apiClient.patch).not.toHaveBeenCalled()

    await user.clear(within(roomRow).getByRole('textbox'))
    await user.type(within(roomRow).getByRole('textbox'), 'R1')
    await user.click(within(roomRow).getByRole('button', { name: 'Guardar' }))
    expect(await within(roomRow).findByText(
      'Este código do eSchooling já está a ser usado por outra turma ou sala.',
    )).toBeInTheDocument()
  })

  it('desativa Marcar como passado quando não pode marcar e chama a rota quando pode', async () => {
    const user = userEvent.setup()
    verifyState = verifyData({ can_mark_passed: false, rows: [lessonRow()] })
    const first = renderExports()

    const disabledButton = await screen.findByRole('button', { name: 'Marcar como passado' })
    expect(disabledButton).toBeDisabled()
    first.unmount()

    verifyState = verifyData({
      can_mark_passed: true,
      rows: [lessonRow()],
      last_passed: null,
    })
    apiClient.post.mockImplementation(async (url, payload) => {
      if (url === '/exports/eschooling/mark-passed') {
        verifyState = verifyData({
          ...verifyState,
          last_passed: {
            date_from: payload.date_from,
            date_to: payload.date_to,
            created_at: '2026-09-25T10:00:00Z',
            revision_number: 13,
            exported_by_name: 'Admin',
          },
        })
        return {
          date_from: payload.date_from,
          date_to: payload.date_to,
          revision_number: 13,
          sha256: 'b'.repeat(64),
          file_name: `eschooling-${payload.date_from}-${payload.date_to}.json`,
          created_at: '2026-09-25T10:00:00Z',
        }
      }
      return payload
    })
    renderExports()

    const button = await screen.findByRole('button', { name: 'Marcar como passado' })
    expect(button).toBeEnabled()
    await user.click(button)

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/exports/eschooling/mark-passed',
      { date_from: '2026-09-21', date_to: '2026-09-25' },
    ))
    expect(await screen.findByText('Marcado como passado.')).toBeInTheDocument()
    expect(await screen.findByText(/Última passagem: 21\/09\/2026 – 25\/09\/2026/)).toBeInTheDocument()
  })

  it('mostra o erro de Marcar como passado num aviso', async () => {
    const user = userEvent.setup()
    verifyState = verifyData({ can_mark_passed: true, rows: [lessonRow()] })
    apiClient.post.mockRejectedValueOnce(new Error('network down'))
    renderExports()

    await user.click(await screen.findByRole('button', { name: 'Marcar como passado' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Não foi possível marcar como passado.')
  })

  it('esconde o painel antigo quando a leitura falha e desativa o botão se as datas não coincidirem', async () => {
    verifyState = verifyData({ can_mark_passed: true, date_from: '2026-09-14', date_to: '2026-09-18', rows: [lessonRow()] })
    renderExports()

    const button = await screen.findByRole('button', { name: 'Marcar como passado' })
    expect(button).toBeDisabled()
    expect(button).toHaveClass('btn-outline-primary')

    verifyState = verifyData({ can_mark_passed: true, rows: [lessonRow()] })
    apiClient.get.mockImplementation((url) => {
      if (url === '/exports/context') return Promise.resolve(contextData())
      if (url === '/exports/eschooling/verify') return Promise.reject(new Error('fail'))
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    fireEvent.change(screen.getByLabelText('Data final'), { target: { value: '26/09/2026' } })
    expect(await screen.findByRole('alert')).toHaveTextContent('Não foi possível carregar os dados do eSchooling.')
    expect(screen.queryByRole('heading', { name: 'eSchooling' })).not.toBeInTheDocument()
  })

  it('mostra erro claro para número de processo repetido e protege ids nulos de turma e professor', async () => {
    const user = userEvent.setup()
    verifyState = verifyData({
      can_mark_passed: false,
      missing_code_lessons: 3,
      missing_codes: [
        { entity_type: 'class', entity_id: 2, name: '10B', affected_lessons: 1, current_code: null, course_id: null, member_id: null },
        { entity_type: 'teacher', entity_id: 9, name: 'Prof. Sem Conta', affected_lessons: 1, current_code: null, course_id: null, member_id: null },
        { entity_type: 'teacher', entity_id: 10, name: 'Prof. A', affected_lessons: 1, current_code: null, course_id: null, member_id: 55 },
      ],
    })
    apiClient.patch.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'process_number_in_use', message: 'Another teacher already has this process number.' } },
      },
    })
    renderExports()

    expect(await screen.findAllByText('Sem registo associado para guardar código aqui.')).toHaveLength(2)
    await user.type(screen.getByLabelText('Código de Professor Prof. A'), 'P99')
    await user.click(screen.getByRole('button', { name: 'Guardar' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Este número de processo já está a ser usado por outro professor.')
  })
})

describe('Configuração eSchooling', () => {
  it('abre o separador pelo URL e liga a opção com PUT', async () => {
    renderWithRouter(<SchoolConfig />, {
      initialEntries: ['/config?tab=eschooling'],
      withToaster: true,
    })

    const toggle = await screen.findByRole('checkbox', { name: SWITCH })
    expect(toggle).not.toBeChecked()

    fireEvent.click(toggle)

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/exports/eschooling/settings',
      { enabled: true },
    ))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: SWITCH })).toBeChecked())
    expect(await screen.findByText('Passar horários para o eSchooling ligado.')).toBeInTheDocument()
  })

  it('mostra o erro quando o PUT falha', async () => {
    apiClient.put.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'conflict', message: 'mudou' } },
      },
    })
    renderWithRouter(<SchoolConfig />, {
      initialEntries: ['/config?tab=eschooling'],
      withToaster: true,
    })

    const toggle = await screen.findByRole('checkbox', { name: SWITCH })
    fireEvent.click(toggle)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Atualize a página e tente novamente.')
    expect(screen.getByRole('checkbox', { name: SWITCH })).not.toBeChecked()
  })
})
