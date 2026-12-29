import { fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import BulkImport from '../pages/BulkImport'
import ClassDetails from '../pages/ClassDetails'
import { detectImportResource } from '../features/imports/data'
import { Route, Routes } from 'react-router-dom'
import { renderWithRouter } from './testUtils'

const mocks = vi.hoisted(() => ({
  classDetails: vi.fn(),
  validate: vi.fn(),
  commit: vi.fn(),
  download: vi.fn(),
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useClassBuildingDays: () => ({ data: [], isLoading: false }),
  useCreateClassBuildingDay: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteClassBuildingDay: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useClassDetails: () => mocks.classDetails(),
  useClassSubjects: () => ({ data: { subjects: [] } }),
  useUpdateCourseClass: () => ({ error: null, isError: false, isPending: false, mutate: vi.fn(), reset: vi.fn() }),
  useUpdateClassProgress: () => ({ error: null, isError: false, isPending: false, mutate: vi.fn(), reset: vi.fn() }),
  useClassAvailability: () => ({ data: [], isLoading: false, error: null }),
  useRooms: () => ({ data: [], isLoading: false, error: null }),
  useTimeslots: () => ({ data: [], isLoading: false, error: null }),
  useSaveClassAvailability: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCopyClassAvailability: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useClasses: () => ({ data: [], isLoading: false, error: null }),
  useCourses: () => ({ data: [], isLoading: false, error: null }),
}))

vi.mock('../ApiClientContext', () => ({
  useApiClient: () => ({
    post: (url, body) => (url === '/imports/commit' ? mocks.commit(body) : mocks.validate(body)),
  }),
}))

vi.mock('../features/imports/data', async () => {
  const actual = await vi.importActual('../features/imports/data')
  return {
    ...actual,
    downloadBulkImportTemplate: mocks.download,
  }
})

const HEADER = 'Sigla do curso;Nome da turma;Nome da disciplina;Ordem do módulo;Código do módulo;Nome do módulo;Nome do professor;Horas do módulo;Horas já dadas'

function openingFile() {
  return new File([`${HEADER}\r\nTIS;10TIS;Programação;1;M1;Bases;Ana Costa;50;12,5\r\n`], 'horas.csv', { type: 'text/csv' })
}

const changedItem = {
  resource: 'opening_hours',
  course_abbreviation: 'TIS',
  class_name: '10TIS',
  subject_name: 'Programação',
  module_name: 'Bases',
  minutes_before: 0,
  minutes_after: 750,
  line: 2,
}

function validation(overrides = {}) {
  return {
    can_commit: true,
    preview: { counts: { opening_hours: 1, opening_hours_changed: 1 }, items: [changedItem] },
    issues: [],
    ...overrides,
  }
}

async function loadAndValidate(user) {
  renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })
  await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), openingFile())
  await screen.findByText('horas.csv ·', { exact: false })
  await user.click(screen.getByRole('button', { name: 'Verificar ficheiros' }))
}

describe('opening hours import', () => {
  beforeEach(() => {
    mocks.validate.mockReset()
    mocks.commit.mockReset()
    mocks.download.mockReset()
    mocks.download.mockResolvedValue(undefined)
  })

  it('recognises the file by its titles and offers the template in its own step', async () => {
    expect(await detectImportResource(openingFile())).toBe('opening_hours')
    const user = userEvent.setup()
    renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })

    const step = screen.getByRole('region', { name: '3. Horas já dadas' })
    await user.click(within(step).getByRole('button', { name: 'Descarregar modelo' }))

    expect(mocks.download).toHaveBeenCalledWith(expect.anything(), 'opening_hours')
    await user.click(within(step).getByText('Como preencher'))
    expect(within(step).getByText(/Escreva só na coluna Horas já dadas/)).toBeInTheDocument()
    expect(within(step).getByText(/Vazio não muda nada; 0 apaga/)).toBeInTheDocument()
    expect(within(step).getByText(/antes do primeiro horário feito no Cronos/)).toBeInTheDocument()
  })

  it('shows the hours before and after of each module that changes', async () => {
    mocks.validate.mockResolvedValue(validation())
    await loadAndValidate(userEvent.setup())

    const table = await screen.findByRole('table', { name: 'Horas já dadas por módulo' })
    const row = within(table).getByRole('row', { name: /Bases/ })
    expect(within(row).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      'TIS 10TIS', 'BasesProgramação', '0 min', '12 h 30 min',
    ])
    expect(screen.getByText('Módulos que mudam: 1')).toBeInTheDocument()
  })

  it('shows the joint module warning and still lets the school confirm', async () => {
    mocks.validate.mockResolvedValue(validation({
      issues: [{
        code: 'joint_hours_differ', severity: 'warning', resource: 'opening_hours', line: 2, field: 'hours_given',
        message: 'Aula conjunta com horas dadas diferentes. A turma atrasada recupera sozinha.',
      }],
    }))
    await loadAndValidate(userEvent.setup())

    expect(await screen.findByText(/Aula conjunta com horas dadas diferentes/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeEnabled()
  })

  it('names the line and the column of each error and blocks the import', async () => {
    mocks.validate.mockResolvedValue(validation({
      can_commit: false,
      issues: [{
        code: 'hours_above_module', severity: 'error', resource: 'opening_hours', line: 7, field: 'hours_given',
        message: 'As horas já dadas passam as horas do módulo.',
      }],
    }))
    await loadAndValidate(userEvent.setup())

    expect(await screen.findByText(/Horas já dadas antes do Cronos, linha 7, Horas já dadas: As horas já dadas passam as horas do módulo\./)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('does not say that nothing changed when no hours file was checked', async () => {
    mocks.validate.mockResolvedValue(validation({
      preview: { counts: { rooms: 1, opening_hours: 0, opening_hours_changed: 0 }, items: [] },
    }))
    renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })
    const user = userEvent.setup()
    await user.upload(
      screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'),
      new File(['Nome da sala;Tipo de sala;Capacidade\r\n'], 'salas.csv', { type: 'text/csv' }),
    )
    await screen.findByText('salas.csv ·', { exact: false })
    await user.click(screen.getByRole('button', { name: 'Verificar ficheiros' }))

    expect(await screen.findByText('Sem erros')).toBeInTheDocument()
    expect(screen.queryByText('Nada mudou nas horas já dadas.')).not.toBeInTheDocument()
  })

  it.each([
    ['class_ambiguous', 'Há duas turmas com o nome 10TIS.'],
    ['module_ambiguous', 'Há dois módulos com a ordem 1.'],
  ])('shows the %s error by its message at check time', async (code, message) => {
    mocks.validate.mockResolvedValue(validation({
      can_commit: false,
      issues: [{ code, severity: 'error', resource: 'opening_hours', line: 3, field: 'class_name', message }],
    }))
    await loadAndValidate(userEvent.setup())

    expect(await screen.findByText(new RegExp(`linha 3.*${message}`))).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('shows the errors the server finds when confirming and does not treat the import as fine', async () => {
    mocks.validate.mockResolvedValue(validation())
    mocks.commit.mockRejectedValue({
      response: {
        status: 422,
        data: {
          detail: {
            code: 'bulk_import_validation_failed',
            context: {
              issues: [{
                code: 'hours_refused', severity: 'error', resource: 'opening_hours', line: 2, field: 'hours_given',
                message: 'As horas foram recusadas ao confirmar.',
              }],
            },
          },
        },
      },
    })
    const user = userEvent.setup()
    await loadAndValidate(user)
    await user.click(await screen.findByRole('button', { name: 'Confirmar importação' }))

    expect(await screen.findByText(/linha 2.*As horas foram recusadas ao confirmar\./)).toBeInTheDocument()
    expect(screen.queryByText('Sem erros')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('says that nothing changed when every value is the one Cronos already has', async () => {
    mocks.validate.mockResolvedValue(validation({
      preview: { counts: { opening_hours: 1, opening_hours_changed: 0 }, items: [] },
    }))
    await loadAndValidate(userEvent.setup())

    expect(await screen.findByText('Nada mudou nas horas já dadas.')).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Horas já dadas por módulo' })).not.toBeInTheDocument()
  })
})

function classData(until, hoursBefore) {
  return {
    name: '10.º A',
    size: 24,
    start_year: 2025,
    end_year: 2028,
    grade_level: 10,
    course: { name: 'Técnico de Informática', abbreviation: 'TIS' },
    before_cronos_until: until,
    subjects: [{
      id: 1,
      name: 'Programação',
      room_type: { id: 1, name: 'Normal', is_normal: true },
      total_hours: 50,
      completed_hours: 12.5,
      overall_percentage: 25,
      modules: [
        { id: 11, code: 'M1', name: 'Bases', hours_total: 25, hours_completed: 12.5, hours_before_cronos: hoursBefore, is_completed: false, order: 1 },
        { id: 12, code: 'M2', name: 'Ciclos', hours_total: 25, hours_completed: 0, hours_before_cronos: 0, is_completed: false, order: 2 },
      ],
    }],
  }
}

function renderClass(data) {
  mocks.classDetails.mockReturnValue({ data, isLoading: false, error: null })
  return renderWithRouter(
    <Routes><Route path="/courses/:courseId/classes/:classId" element={<ClassDetails />} /></Routes>,
    { initialEntries: ['/courses/7/classes/11'] },
  )
}

describe('class page hours before Cronos', () => {
  const openSubject = () => fireEvent.click(screen.getByText('Programação').closest('summary'))

  it('shows the hours and the date only on the module that has them', () => {
    renderClass(classData('2026-10-18', 12.5))
    expect(screen.queryByText('12 h 30 min antes do Cronos, até 18/10/2026')).not.toBeInTheDocument()

    openSubject()

    expect(screen.getByText('12 h 30 min antes do Cronos, até 18/10/2026')).toBeInTheDocument()
    expect(screen.getAllByText(/antes do Cronos/)).toHaveLength(1)
  })

  it('shows the hours alone when the first timetable does not exist yet', () => {
    renderClass(classData(null, 10))
    openSubject()

    expect(screen.getByText('10 h antes do Cronos')).toBeInTheDocument()
  })

  it('reads the hours in hours and minutes, like the import preview', () => {
    renderClass(classData(null, 740 / 60))
    openSubject()

    expect(screen.getByText('12 h 20 min antes do Cronos')).toBeInTheDocument()
  })
})
