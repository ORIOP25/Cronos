import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import apiClient from '../apiClient'
import { resetClerkState } from './setup'
import { renderWithProviders, renderWithRouter } from './testUtils'
import SchoolConfig from '../pages/SchoolConfig'
import Rooms from '../pages/Rooms'
import ClassDetails from '../pages/ClassDetails'
import MyAvailability from '../pages/MyAvailability'
import MySchedules from '../pages/MySchedules'
import TeacherAvailabilityModal from '../components/TeacherAvailabilityModal'
import ClassAvailabilityModal from '../components/ClassAvailabilityModal'
import WeekGrid from '../components/WeekGrid'
import GenerationStatusPanel from '../components/schedules/GenerationStatusPanel'
import DraftPanel from '../components/schedules/DraftPanel'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

const ONE_BUILDING = [
  { id: 1, name: 'Edifício 1', code: 'E1', has_own_grid: true, sort_order: 0 },
]
const TWO_BUILDINGS = [
  { id: 1, name: 'Sede', code: 'SEDE', has_own_grid: true, sort_order: 0 },
  { id: 2, name: 'Polo Norte', code: 'PN', has_own_grid: true, sort_order: 1 },
]
const THREE_BUILDINGS = [
  ...TWO_BUILDINGS,
  { id: 3, name: 'Piscina', code: 'PISC', has_own_grid: false, sort_order: 2 },
]

const TIMESLOTS_A = [
  { id: 11, day_of_week: 0, start_time: '09:00', end_time: '09:50' },
  { id: 12, day_of_week: 1, start_time: '09:00', end_time: '09:50' },
]
const TIMESLOTS_B = [
  { id: 21, day_of_week: 0, start_time: '14:00', end_time: '14:50' },
  { id: 22, day_of_week: 1, start_time: '14:00', end_time: '14:50' },
]
const AVAILABILITY_A = {
  submitted: true,
  alternation_start: null,
  slots: [{ timeslot_id: 11, week: 1, score: 2 }],
  lunch: [],
  lunch_window_start: '12:00:00',
  lunch_window_end: '14:00:00',
  lunch_min_duration_minutes: 60,
}
const AVAILABILITY_B = {
  submitted: true,
  alternation_start: null,
  slots: [],
  lunch: [],
  lunch_window_start: '12:00:00',
  lunch_window_end: '14:00:00',
  lunch_min_duration_minutes: 60,
}
const PRESENCE = { lunch_required: true, minimum_hours: null, max_gap_hours: null }

const STORED_CONFIG = {
  opening_time: '08:30',
  closing_time: '18:30',
  slot_duration_minutes: 50,
  break_duration_minutes: 10,
  break_overrides: [],
  days_of_week: [0, 1, 2, 3, 4],
}

const schoolConfigRoutes = (buildings, overrides = {}) => ({
  '/buildings/': buildings,
  '/school/settings/': {
    school_start_date: '2026-09-15',
    school_hard_end_date: '2027-07-31',
    preferred_end_date: null,
    repair_stability_window_days: 14,
    automatic_holidays_enabled: true,
  },
  '/school/grid-settings/': {
    lunch_window_start: '12:00:00',
    lunch_window_end: '14:00:00',
    lunch_min_duration_minutes: 60,
    travel_minutes: 30,
  },
  '/school/grid-configuration/': {
    version_id: 3,
    effective_date: '2026-09-01',
    state: 'ACTIVE',
    source: 'VERSION',
    configuration: STORED_CONFIG,
  },
  '/timeslots/': [],
  '/scheduler/status': { school_year_publication_state: 'UNPUBLISHED' },
  '/school/grid-changes/pending': null,
  ...overrides,
})

const mockGet = (routes) => {
  apiClient.get.mockImplementation((url, config) => {
    if (!Object.hasOwn(routes, url)) {
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    }
    const entry = routes[url]
    return Promise.resolve(typeof entry === 'function' ? entry(url, config) : entry)
  })
}

const renderSchedules = () => renderWithProviders(<MySchedules />)

const WEEK_SLOT = {
  id: 'week-lesson-1',
  date: '2026-05-04',
  timeslot: { id: 9, day_of_week: 0, start_time: '09:00', end_time: '10:00' },
  subject: { id: 1, name: 'Programação' },
  teacher: { id: 7, name: 'Prof. QA' },
  class_infos: [{ class_name: '10.º A' }],
  room: { id: 3, name: 'Sala 1' },
  building: { id: 2, name: 'Polo Norte', code: 'PN' },
  is_past: false,
  hours_given: null,
}

const mySchedulesRoutes = (buildings) => ({
  '/members/me': { teacher_id: 7 },
  '/buildings/': buildings,
  '/schedule/me/horizon': {
    min_week_start: '2026-05-04',
    week_start_recommended: '2026-05-04',
    hard_end_date: '2026-05-31',
    active_generation_id: 'generation-a',
  },
  '/schedule/week': [WEEK_SLOT],
  '/timeslots/': [],
  '/timeslots/range': { days: [], transition_date: null },
})

const expectNoBuildingParams = () => {
  const withBuilding = apiClient.get.mock.calls.filter(([, config]) => config?.params?.building_id != null)
  expect(withBuilding).toEqual([])
}

const renderClassDetails = () => renderWithRouter(
  <Routes>
    <Route path="/courses/:courseId/classes/:classId" element={<ClassDetails />} />
  </Routes>,
  { initialEntries: ['/courses/7/classes/11'] },
)

const openGridTab = async () => {
  fireEvent.click(await screen.findByRole('tab', { name: /grelha/i }))
  return screen.findByLabelText('Abertura da Escola')
}

describe('S12 buildings — one building hides Edifício everywhere', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetClerkState()
    apiClient.post.mockResolvedValue({ message: 'Grelha configurada e regenerada com sucesso.' })
  })

  it('shows only Criar edifício on the config grid and no building param requests', async () => {
    mockGet(schoolConfigRoutes(ONE_BUILDING))
    renderWithRouter(<SchoolConfig />)
    await openGridTab()

    expect(screen.getByRole('button', { name: 'Criar edifício' })).toBeInTheDocument()
    const buildingMentions = screen.getAllByText(/edifício/i)
    expect(buildingMentions).toHaveLength(1)
    expect(buildingMentions[0]).toHaveTextContent('Criar edifício')
    expect(screen.queryByRole('tab', { name: /edifício/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/tempo de viagem/i)).not.toBeInTheDocument()
    expectNoBuildingParams()
  })

  it('hides the Edifício column and selector in Rooms', async () => {
    mockGet({
      '/buildings/': ONE_BUILDING,
      '/rooms/': [{ id: 1, name: 'Sala C4', capacity: 30, room_type: { id: 1, name: 'Normal', is_normal: true }, building_id: 1, home_classes: [] }],
      '/room-types/': [{ id: 1, name: 'Normal', is_normal: true }],
      '/courses/': [],
    })
    renderWithRouter(<Rooms />)
    await screen.findByText('Sala C4')

    expect(screen.queryByRole('columnheader', { name: 'Edifício' })).not.toBeInTheDocument()
    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /nova sala/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByLabelText('Edifício')).not.toBeInTheDocument()
    expect(within(dialog).queryByText(/edifício/i)).not.toBeInTheDocument()
  })

  it('hides the Edifício selector and Dias noutro edifício on ClassDetails', async () => {
    mockGet({
      '/buildings/': ONE_BUILDING,
      '/classes/11': {
        id: 11, name: '10.º A', size: 24, start_year: 2025, end_year: 2028,
        grade_level: 10, building_id: 1,
        course: { name: 'Técnico de Informática', abbreviation: 'TIS' },
        subjects: [],
      },
      '/classes/11/subjects': { subjects: [] },
      '/classes/11/availability': { submitted: false, slots: [] },
      '/classes/11/building-days/': [],
      '/rooms/': [],
    })
    renderClassDetails()
    await screen.findByRole('heading', { name: '10.º A' })

    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()
    expect(screen.queryByText('Dias noutro edifício')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    expect(screen.queryByLabelText('Edifício')).not.toBeInTheDocument()
    expectNoBuildingParams()
  })

  it('hides building tabs on MyAvailability', async () => {
    mockGet({
      '/members/me': { teacher_id: 42 },
      '/buildings/': ONE_BUILDING,
      '/timeslots/': TIMESLOTS_A,
      '/teachers/me/availability': AVAILABILITY_A,
      '/teachers/me/presence': PRESENCE,
    })
    renderWithProviders(<MyAvailability />)
    await screen.findByRole('heading', { name: 'Minha disponibilidade' })
    await screen.findByRole('region', { name: 'Grelha de disponibilidade' })

    expect(screen.queryByRole('tab', { name: /edifício/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()
    expectNoBuildingParams()
  })

  it('hides building tabs on TeacherAvailabilityModal', async () => {
    mockGet({
      '/buildings/': ONE_BUILDING,
      '/timeslots/': TIMESLOTS_A,
      '/teachers/7/availability': AVAILABILITY_A,
      '/teachers/7/presence': PRESENCE,
    })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)
    await screen.findByText('Disponibilidade — Prof. QA')

    expect(screen.queryByRole('tab', { name: /edifício/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()
    expectNoBuildingParams()
  })

  it('hides the building badge in the teacher timetable with one building', async () => {
    mockGet(mySchedulesRoutes(ONE_BUILDING))
    renderSchedules()
    await screen.findByText('Programação')

    expect(screen.queryByText('PN')).not.toBeInTheDocument()
    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()
    expectNoBuildingParams()
  })
})

describe('S12 buildings — multiple buildings show controls', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetClerkState()
    apiClient.post.mockResolvedValue({ message: 'Grelha configurada e regenerada com sucesso.' })
  })

  it('scopes the config grid, tabs and travel time by building', async () => {
    mockGet(schoolConfigRoutes(THREE_BUILDINGS))
    renderWithRouter(<SchoolConfig />)
    await openGridTab()

    expect(screen.getByRole('button', { name: 'Criar edifício' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Sede' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Polo Norte' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Piscina' })).not.toBeInTheDocument()
    const travel = screen.getByLabelText('Tempo de viagem entre edifícios (minutos)')
    expect(travel).toHaveValue(30)

    expect(apiClient.get).toHaveBeenCalledWith('/school/grid-configuration/', { params: { building_id: 1 } })
    expect(apiClient.get).toHaveBeenCalledWith('/school/grid-settings/', { params: { building_id: 1 } })
    expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 1 } })
    expect(apiClient.get).toHaveBeenCalledWith('/school/grid-changes/pending', { params: { building_id: 1 } })

    fireEvent.click(screen.getByRole('tab', { name: 'Polo Norte' }))
    await waitFor(() => {
      expect(apiClient.get).toHaveBeenCalledWith('/school/grid-configuration/', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/school/grid-settings/', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/school/grid-changes/pending', { params: { building_id: 2 } })
    })
    await screen.findByLabelText('Abertura da Escola')

    fireEvent.change(screen.getByLabelText('Tempo de viagem entre edifícios (minutos)'), { target: { value: '20' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar e regenerar/i }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      '/school/grid-settings/regenerate',
      expect.objectContaining({
        grid_settings: expect.objectContaining({ travel_minutes: 20 }),
        timeslots: expect.objectContaining({ start_time: '08:30:00' }),
      }),
      { params: { building_id: 2 } },
    ))
  })

  it('saves travel_minutes on a published school year without proposing a grid', async () => {
    mockGet(schoolConfigRoutes(THREE_BUILDINGS, {
      '/scheduler/status': { school_year_publication_state: 'PUBLISHED' },
    }))
    apiClient.post.mockImplementation((url) => (
      url === '/school/grid-settings/'
        ? Promise.resolve({
          id: 1,
          organization_id: 1,
          lunch_window_start: '12:00:00',
          lunch_window_end: '14:00:00',
          lunch_min_duration_minutes: 60,
          travel_minutes: 25,
        })
        : Promise.resolve({ message: 'Grelha configurada e regenerada com sucesso.' })
    ))
    renderWithRouter(<SchoolConfig />)
    await openGridTab()

    fireEvent.change(screen.getByLabelText('Tempo de viagem entre edifícios (minutos)'), { target: { value: '25' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar tempo de viagem' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/school/grid-settings/', {
      lunch_window_start: '12:00:00',
      lunch_window_end: '14:00:00',
      lunch_min_duration_minutes: 60,
      travel_minutes: 25,
    }))
    expect(apiClient.post).not.toHaveBeenCalledWith('/school/grid-settings/regenerate', expect.anything())
    expect(apiClient.post).not.toHaveBeenCalledWith('/school/grid-changes/preview', expect.anything())
  })

  it('keeps building management chips without a one-tab tablist for an external venue', async () => {
    const buildingsWithVenue = [
      { id: 1, name: 'Sede', code: 'SEDE', has_own_grid: true, sort_order: 0 },
      { id: 3, name: 'Piscina', code: 'PISC', has_own_grid: false, sort_order: 1 },
    ]
    mockGet(schoolConfigRoutes(buildingsWithVenue))
    renderWithRouter(<SchoolConfig />)
    await openGridTab()

    expect(screen.queryByRole('tablist', { name: 'Edifícios' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Sede' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Editar Sede' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Editar Piscina' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remover Piscina' })).toBeInTheDocument()
  })

  it('creates, renames and explains why a building in use cannot be removed', async () => {
    let buildings = [...THREE_BUILDINGS]
    mockGet(schoolConfigRoutes(buildings, {
      '/buildings/': () => buildings,
    }))
    apiClient.post.mockImplementation((url, body) => {
      if (url === '/buildings/') {
        const created = { id: 4, sort_order: 3, ...body }
        buildings = [...buildings, created]
        return Promise.resolve(created)
      }
      return Promise.resolve({ message: 'Grelha configurada e regenerada com sucesso.' })
    })
    apiClient.patch.mockImplementation((url, body) => {
      if (url === '/buildings/2') {
        const updated = { ...buildings.find((item) => item.id === 2), ...body }
        buildings = buildings.map((item) => (item.id === 2 ? updated : item))
        return Promise.resolve(updated)
      }
      return Promise.resolve({})
    })
    apiClient.delete.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'resource_in_use', context: { resource: 'building', reasons: ['classes'] } } },
      },
    })

    renderWithRouter(<SchoolConfig />, { withToaster: true })
    await openGridTab()

    fireEvent.click(screen.getByRole('button', { name: 'Criar edifício' }))
    let dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Tem grelha horária própria')).toBeChecked()
    fireEvent.change(within(dialog).getByLabelText('Nome'), { target: { value: 'Anexo' } })
    fireEvent.change(within(dialog).getByLabelText('Código'), { target: { value: 'AN' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Criar edifício' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/buildings/', {
      name: 'Anexo', code: 'AN', has_own_grid: true,
    }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    fireEvent.click(await screen.findByRole('button', { name: 'Editar Polo Norte' }))
    dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Nome')).toHaveValue('Polo Norte')
    expect(within(dialog).getByLabelText('Código')).toHaveValue('PN')
    fireEvent.change(within(dialog).getByLabelText('Nome'), { target: { value: 'Polo Sul' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar alterações' }))

    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith('/buildings/2', {
      name: 'Polo Sul', code: 'PN', has_own_grid: true,
    }))

    fireEvent.click(screen.getByRole('button', { name: 'Remover Piscina' }))
    dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/remover o edifício piscina/i)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))

    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith('/buildings/3'))
    expect(await screen.findByText(/não pode ser removido/i)).toBeInTheDocument()
  })

  it('guards the building form while saving', async () => {
    let resolveSave
    mockGet(schoolConfigRoutes(THREE_BUILDINGS))
    apiClient.post.mockImplementation((url) => {
      if (url === '/buildings/') return new Promise((resolve) => { resolveSave = resolve })
      return Promise.resolve({ message: 'Grelha configurada e regenerada com sucesso.' })
    })
    renderWithRouter(<SchoolConfig />)
    await openGridTab()

    fireEvent.click(screen.getByRole('button', { name: 'Criar edifício' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Nome'), { target: { value: 'Anexo' } })
    fireEvent.change(within(dialog).getByLabelText('Código'), { target: { value: 'AN' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Criar edifício' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/buildings/', {
      name: 'Anexo', code: 'AN', has_own_grid: true,
    }))
    expect(within(dialog).queryByRole('button', { name: 'Close' })).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Cancelar' })).toBeDisabled()
    expect(within(dialog).getByRole('button', { name: 'A guardar…' })).toBeDisabled()

    await act(async () => {
      resolveSave({ id: 4, name: 'Anexo', code: 'AN', has_own_grid: true, sort_order: 3 })
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('shows the Edifício column and selector in Rooms and sends building_id', async () => {
    mockGet({
      '/buildings/': TWO_BUILDINGS,
      '/rooms/': [
        { id: 1, name: 'Sala C4', capacity: 30, room_type: { id: 1, name: 'Normal', is_normal: true }, building_id: 1, home_classes: [] },
        { id: 2, name: 'Ginásio', capacity: 60, room_type: { id: 1, name: 'Normal', is_normal: true }, building_id: 2, home_classes: [] },
      ],
      '/room-types/': [{ id: 1, name: 'Normal', is_normal: true }],
      '/courses/': [],
    })
    apiClient.post.mockResolvedValue({ id: 3, name: 'Sala Nova', capacity: 30, room_type_id: 1, building_id: 2 })
    renderWithRouter(<Rooms />)
    await screen.findByText('Sala C4')

    expect(screen.getByRole('columnheader', { name: 'Edifício' })).toBeInTheDocument()
    expect(within(screen.getByText('Sala C4').closest('tr')).getByText('Sede')).toBeInTheDocument()
    expect(within(screen.getByText('Ginásio').closest('tr')).getByText('Polo Norte')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /nova sala/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Nome da sala'), { target: { value: 'Sala Nova' } })
    fireEvent.change(within(dialog).getByLabelText('Edifício'), { target: { value: '2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Criar sala' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/rooms/', {
      name: 'Sala Nova',
      capacity: 30,
      room_type_id: 1,
      building_id: 2,
      computers: 0,
      course_ids: [],
    }))
  })

  it('shows building selector and Dias noutro edifício CRUD on ClassDetails', async () => {
    mockGet({
      '/buildings/': TWO_BUILDINGS,
      '/classes/11': {
        id: 11, name: '10.º A', size: 24, start_year: 2025, end_year: 2028,
        grade_level: 10, building_id: 1,
        course: { name: 'Técnico de Informática', abbreviation: 'TIS' },
        subjects: [],
      },
      '/classes/11/subjects': { subjects: [] },
      '/classes/11/availability': { submitted: false, slots: [] },
      '/classes/11/building-days/': [
        { id: 5, class_id: 11, building_id: 2, weekday: 2, valid_from: '2026-09-01', valid_until: null },
      ],
      '/rooms/': [],
    })
    apiClient.patch.mockResolvedValue({ id: 11, name: '10.º A', size: 24, building_id: 2 })
    apiClient.post.mockResolvedValue({ id: 6, class_id: 11, building_id: 2, weekday: 1, valid_from: '2026-09-01', valid_until: null })
    apiClient.delete.mockResolvedValue({ message: 'Dia da turma no edifício removido com sucesso' })

    renderClassDetails()
    await screen.findByRole('heading', { name: '10.º A' })

    expect(screen.getByText(/Edifício: Sede/)).toBeInTheDocument()
    const section = screen.getByText('Dias noutro edifício').closest('.card')
    expect(await within(section).findByRole('button', { name: 'Remover Quarta em Polo Norte' })).toBeInTheDocument()
    expect(within(section).getByText(/de 01\/09\/2026/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    const headerCard = screen.getByRole('button', { name: 'Cancelar' }).closest('.card')
    const buildingSelect = within(headerCard).getByLabelText('Edifício')
    expect(buildingSelect).toHaveValue('1')
    fireEvent.change(buildingSelect, { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))

    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith(
      '/courses/7/classes/11',
      expect.objectContaining({ name: '10.º A', size: 24, building_id: 2 }),
    ))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Editar', exact: true })).toBeInTheDocument())

    fireEvent.change(screen.getByLabelText('Edifício'), { target: { value: '2' } })
    fireEvent.change(screen.getByLabelText('Dia da semana'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('Data de início'), { target: { value: '2026-09-01' } })
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar dia' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/classes/11/building-days/', {
      building_id: 2,
      weekday: 1,
      valid_from: '2026-09-01',
      valid_until: null,
    }))

    fireEvent.click(within(section).getByRole('button', { name: /remover quarta/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))
    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith('/classes/11/building-days/5'))
  })

  it('waits for buildings before mounting the MyAvailability editor', async () => {
    let resolveBuildings
    apiClient.get.mockImplementation((url) => {
      if (url === '/buildings/') {
        return new Promise((resolve) => { resolveBuildings = resolve })
      }
      if (url === '/members/me') return Promise.resolve({ teacher_id: 42 })
      if (url === '/timeslots/') return Promise.resolve(TIMESLOTS_A)
      if (url === '/teachers/me/availability') return Promise.resolve(AVAILABILITY_A)
      if (url === '/teachers/me/presence') return Promise.resolve(PRESENCE)
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    renderWithProviders(<MyAvailability />)

    expect(screen.getByRole('heading', { name: 'Minha disponibilidade' })).toBeInTheDocument()
    expect(screen.getByText('A carregar disponibilidade')).toBeInTheDocument()
    expect(apiClient.get.mock.calls.some(([url]) => (
      url === '/timeslots/' || url === '/teachers/me/availability' || url === '/members/me'
    ))).toBe(false)

    resolveBuildings(TWO_BUILDINGS)
    await screen.findByRole('region', { name: 'Grelha de disponibilidade' })

    const availabilityCalls = apiClient.get.mock.calls.filter(([url]) => url === '/teachers/me/availability')
    expect(availabilityCalls).toHaveLength(1)
    expect(availabilityCalls[0][1]).toEqual({ params: { building_id: 1 } })
  })

  it('blocks MyAvailability when buildings fail to load', async () => {
    apiClient.get.mockImplementation((url) => {
      if (url === '/buildings/') return Promise.reject({ response: { status: 503 } })
      return Promise.resolve([])
    })
    renderWithProviders(<MyAvailability />)

    expect(await screen.findByRole('heading', { name: 'Não foi possível carregar os edifícios' })).toBeInTheDocument()
    expect(apiClient.get.mock.calls.some(([url]) => (
      url === '/timeslots/' || url === '/teachers/me/availability'
    ))).toBe(false)
    expect(screen.queryByRole('region', { name: 'Grelha de disponibilidade' })).not.toBeInTheDocument()
  })

  it('blocks the teacher availability modal when buildings fail to load', async () => {
    apiClient.get.mockImplementation((url) => {
      if (url === '/buildings/') return Promise.reject({ response: { status: 503 } })
      return Promise.resolve([])
    })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)

    expect(await screen.findByRole('heading', { name: 'Não foi possível carregar os edifícios' })).toBeInTheDocument()
    expect(apiClient.get.mock.calls.some(([url]) => url === '/teachers/7/availability')).toBe(false)
    expect(screen.queryByRole('button', { name: /guardar disponibilidade/i })).not.toBeInTheDocument()
  })

  it('blocks the class availability modal when buildings fail to load', async () => {
    apiClient.get.mockImplementation((url) => {
      if (url === '/buildings/') return Promise.reject({ response: { status: 503 } })
      return Promise.resolve([])
    })
    renderWithProviders(<ClassAvailabilityModal schoolClass={{ id: 9, name: '10.º A' }} onClose={vi.fn()} />)

    expect(await screen.findByRole('heading', { name: 'Não foi possível carregar os edifícios' })).toBeInTheDocument()
    expect(apiClient.get.mock.calls.some(([url]) => url === '/classes/9/availability')).toBe(false)
    expect(screen.queryByRole('button', { name: /guardar disponibilidade/i })).not.toBeInTheDocument()
  })

  it('shows building tabs in MyAvailability and saves only the chosen building', async () => {
    mockGet({
      '/members/me': { teacher_id: 42 },
      '/buildings/': TWO_BUILDINGS,
      '/timeslots/': (_url, config) => (config?.params?.building_id === 2 ? TIMESLOTS_B : TIMESLOTS_A),
      '/teachers/me/availability': (_url, config) => (config?.params?.building_id === 2 ? AVAILABILITY_B : AVAILABILITY_A),
      '/teachers/me/presence': PRESENCE,
    })
    apiClient.put.mockResolvedValue({ status: 'success' })
    renderWithProviders(<MyAvailability />)
    await screen.findByRole('region', { name: 'Grelha de disponibilidade' })

    expect(screen.getByRole('tab', { name: 'Sede' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Polo Norte' })).toBeInTheDocument()
    expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 1 } })
    expect(apiClient.get).toHaveBeenCalledWith('/teachers/me/availability', { params: { building_id: 1 } })

    fireEvent.click(screen.getByRole('tab', { name: 'Polo Norte' }))
    await waitFor(() => {
      expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/teachers/me/availability', { params: { building_id: 2 } })
    })
    expect(await screen.findByRole('button', { name: /segunda, 14:00/i })).toBeInTheDocument()

    fireEvent.keyDown(screen.getByRole('button', { name: /segunda, 14:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/teachers/me/availability',
      expect.objectContaining({ slots: [{ timeslot_id: 21, week: 1, score: 2 }] }),
      { params: { building_id: 2 } },
    ))
  })

  it('shows building tabs in the teacher availability modal and saves the chosen building', async () => {
    mockGet({
      '/buildings/': TWO_BUILDINGS,
      '/timeslots/': (_url, config) => (config?.params?.building_id === 2 ? TIMESLOTS_B : TIMESLOTS_A),
      '/teachers/7/availability': (_url, config) => (config?.params?.building_id === 2 ? AVAILABILITY_B : AVAILABILITY_A),
      '/teachers/7/presence': PRESENCE,
    })
    apiClient.put.mockResolvedValue({ status: 'success' })
    renderWithProviders(<TeacherAvailabilityModal teacher={{ id: 7, name: 'Prof. QA' }} onClose={vi.fn()} />)
    await screen.findByText('Disponibilidade — Prof. QA')

    expect(await screen.findByRole('tab', { name: 'Sede' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Polo Norte' }))
    await waitFor(() => {
      expect(apiClient.get).toHaveBeenCalledWith('/teachers/7/availability', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 2 } })
    })
    fireEvent.keyDown(await screen.findByRole('button', { name: /segunda, 14:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/teachers/7/availability',
      expect.objectContaining({ slots: [{ timeslot_id: 21, week: 1, score: 2 }] }),
      { params: { building_id: 2 } },
    ))
  })

  it('shows building tabs in the class availability modal and saves the chosen building', async () => {
    mockGet({
      '/buildings/': TWO_BUILDINGS,
      '/timeslots/': (_url, config) => (config?.params?.building_id === 2 ? TIMESLOTS_B : TIMESLOTS_A),
      '/classes/9/availability': (_url, config) => (config?.params?.building_id === 2 ? AVAILABILITY_B : AVAILABILITY_A),
    })
    apiClient.put.mockResolvedValue({ status: 'success' })
    renderWithProviders(<ClassAvailabilityModal schoolClass={{ id: 9, name: '10.º A' }} onClose={vi.fn()} />)
    await screen.findByText('Disponibilidade — 10.º A')

    expect(await screen.findByRole('tab', { name: 'Sede' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Polo Norte' }))
    await waitFor(() => {
      expect(apiClient.get).toHaveBeenCalledWith('/classes/9/availability', { params: { building_id: 2 } })
      expect(apiClient.get).toHaveBeenCalledWith('/timeslots/', { params: { building_id: 2 } })
    })
    fireEvent.keyDown(await screen.findByRole('button', { name: /segunda, 14:00/i }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /guardar disponibilidade/i }))

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(
      '/classes/9/availability',
      expect.objectContaining({ slots: [{ timeslot_id: 21, score: 2 }] }),
      { params: { building_id: 2 } },
    ))
  })

  it('shows the lesson building badge in the teacher timetable', async () => {
    mockGet(mySchedulesRoutes(TWO_BUILDINGS))
    renderSchedules()
    await screen.findByText('Programação')

    const badge = screen.getByText('PN')
    expect(badge).toHaveClass('week-grid__building-badge')
    expect(badge).toHaveAttribute('title', 'Polo Norte')
    expect(screen.getByRole('gridcell', { name: /Edifício Polo Norte/ })).toBeInTheDocument()
  })

  it('shows the building badge only when asked on WeekGrid', () => {
    const { rerender } = renderWithProviders(
      <WeekGrid slots={[WEEK_SLOT]} isLoading={false} baseTimeslots={[WEEK_SLOT.timeslot]} weekStart="2026-05-04" perspective="teacher" />,
    )
    expect(screen.queryByText('PN')).not.toBeInTheDocument()
    expect(screen.queryByText(/edifício/i)).not.toBeInTheDocument()

    rerender(
      <WeekGrid slots={[WEEK_SLOT]} isLoading={false} baseTimeslots={[WEEK_SLOT.timeslot]} weekStart="2026-05-04" perspective="teacher" showBuilding />,
    )
    expect(screen.getByText('PN')).toBeInTheDocument()
  })

  it('labels travel and missing building availability codes in the generation status panel', async () => {
    mockGet({
      '/scheduler/jobs/77': {
        status: 'INFEASIBLE',
        diagnostics: [
          { code: 'TRAVEL_BETWEEN_BUILDINGS' },
          { code: 'TEACHER_NO_MARKS_IN_BUILDING' },
        ],
      },
    })
    renderWithProviders(
      <MemoryRouter>
        <GenerationStatusPanel jobId={77} />
      </MemoryRouter>,
    )
    expect(await screen.findByText(/Viagem entre edifícios/)).toBeInTheDocument()
    expect(screen.getByText(/Professor sem disponibilidade marcada num edifício/)).toBeInTheDocument()
  })

  it('labels travel and missing building availability codes in the draft panel', () => {
    renderWithProviders(
      <DraftPanel
        draft={{
          proposal_id: 1,
          can_approve: true,
          result_code: 'PARTIAL',
          unplaced_total_minutes: 60,
          unplaced_modules: [{
            cause_code: 'TRAVEL_BETWEEN_BUILDINGS',
            assignment_id: 3,
            module_id: 4,
            class_id: 9,
            class_name: '10.º A',
            unplaced_minutes: 60,
          }],
          warnings: ['TEACHER_NO_MARKS_IN_BUILDING'],
          metrics: {},
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    )
    expect(screen.getByText(/Viagem entre edifícios/)).toBeInTheDocument()
    expect(screen.getByText(/Professor sem disponibilidade marcada num edifício/)).toBeInTheDocument()
  })
})
