import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { focusManager } from '@tanstack/react-query'
import { Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import FreeRooms from '../pages/FreeRooms'
import { renderWithRouter } from './testUtils'

const TOKEN = 'freeRoomsTokenA0123456'
const TODAY = '2027-03-08'
const TOMORROW = '2027-03-09'
const LAST_DAY = '2027-03-22'
const SCHOOL = 'Escola Profissional Inventada'
const UNAVAILABLE = { detail: { code: 'free_rooms_unavailable', message: 'Este link não está disponível.' } }
const DAY_OUTSIDE = { detail: { code: 'free_rooms_day_outside', message: 'Escolha um dia de hoje a 14 dias.' } }

const ROOM_PLURAL = {
  name: 'Sala 12',
  capacity: 28,
  computers: 0,
  free: [
    { start_time: '09:30', end_time: '11:20' },
    { start_time: '13:30', end_time: '15:20' },
  ],
}
const ROOM_ONE_PLACE = {
  name: 'Sala 13',
  capacity: 1,
  computers: 0,
  free: [{ start_time: '10:00', end_time: '11:00' }],
}
const ROOM_ONE_COMPUTER = {
  name: 'Sala 14',
  capacity: 1,
  computers: 1,
  free: [{ start_time: '11:30', end_time: '12:30' }],
}
const ROOM_COMPUTERS = {
  name: 'Laboratório 1',
  capacity: 30,
  computers: 15,
  free: [{ start_time: '14:00', end_time: '15:00' }],
}
const NORTH = {
  name: 'Edifício Norte',
  rooms: [ROOM_PLURAL, ROOM_ONE_PLACE, ROOM_ONE_COMPUTER, ROOM_COMPUTERS],
}
const SOUTH = {
  name: 'Edifício Sul',
  rooms: [
    {
      name: 'Laboratório 2',
      capacity: 12,
      computers: 0,
      free: [{ start_time: '09:00', end_time: '10:00' }],
    },
  ],
}

function answer(overrides = {}) {
  return {
    school_name: SCHOOL,
    today: TODAY,
    last_day: LAST_DAY,
    day: TODAY,
    state: 'OPEN',
    buildings: [],
    ...overrides,
  }
}

function jsonResponse(status, body) {
  return Promise.resolve(new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  }))
}

function mockApi(handler) {
  const fetchMock = vi.fn((url) => handler(new URL(String(url), 'http://localhost')))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location">{location.search}</div>
}

function renderPage(entry = `/salas-livres/${TOKEN}`) {
  return renderWithRouter(
    <Routes>
      <Route path="/salas-livres/:token" element={<><LocationProbe /><FreeRooms /></>} />
    </Routes>,
    { initialEntries: [entry] },
  )
}

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

describe('FreeRooms', () => {
  beforeEach(() => {
    focusManager.setFocused(undefined)
  })

  afterEach(() => {
    focusManager.setFocused(undefined)
    vi.unstubAllGlobals()
  })

  it('shows the school, the page title, robots meta, the day select and the rooms', async () => {
    const fetchMock = mockApi(() => jsonResponse(200, answer({ buildings: [NORTH] })))
    renderPage()

    expect(await screen.findByRole('heading', { level: 1, name: SCHOOL })).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 2, name: 'Salas livres' })).toBeInTheDocument()
    await waitFor(() => {
      expect(document.title).toBe('Salas livres')
      expect(document.head.querySelector('meta[name="robots"]')?.getAttribute('content')).toBe('noindex, nofollow')
    })

    const daySelect = screen.getByRole('combobox', { name: 'Dia' })
    const options = within(daySelect).getAllByRole('option')
    expect(options).toHaveLength(15)
    expect(options.slice(0, 3).map((option) => option.textContent)).toEqual([
      'Hoje, 8 de março',
      'Amanhã, 9 de março',
      'Quarta, 10 de março',
    ])
    expect(options[0]).toHaveValue(TODAY)
    expect(options.at(-1)).toHaveValue(LAST_DAY)
    expect(daySelect).toHaveValue(TODAY)

    expect(screen.queryByRole('combobox', { name: 'Edifício' })).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 3, name: 'Edifício Norte' })).toBeInTheDocument()

    expect(fetchMock.mock.calls[0][0]).toContain(`/public/free-rooms/${TOKEN}`)
    expect(fetchMock.mock.calls[0][0]).not.toContain('day=')
  })

  it('prints capacity, computers and free hours with singular forms and screen reader copy', async () => {
    mockApi(() => jsonResponse(200, answer({ buildings: [NORTH] })))
    renderPage()
    await screen.findByRole('heading', { level: 1, name: SCHOOL })

    const pluralRow = screen.getByText('Sala 12').closest('li')
    expect(screen.getByText('Sala 12').tagName).toBe('STRONG')
    expect(within(pluralRow).getByText('28 lugares')).toBeInTheDocument()
    expect(within(pluralRow).queryByText(/computador/)).not.toBeInTheDocument()
    expect(within(pluralRow).getByText('09:30 a 11:20')).toHaveAttribute('aria-hidden', 'true')
    expect(within(pluralRow).getByText('13:30 a 15:20')).toHaveAttribute('aria-hidden', 'true')
    expect(within(pluralRow).getByRole('listitem', { name: 'Livre das 09:30 às 11:20' })).toBeInTheDocument()
    expect(within(pluralRow).getByRole('listitem', { name: 'Livre das 13:30 às 15:20' })).toBeInTheDocument()

    const onePlaceRow = screen.getByText('Sala 13').closest('li')
    expect(within(onePlaceRow).getByText('1 lugar')).toBeInTheDocument()
    expect(within(onePlaceRow).queryByText(/computador/)).not.toBeInTheDocument()

    const oneComputerRow = screen.getByText('Sala 14').closest('li')
    expect(within(oneComputerRow).getByText('1 lugar, 1 computador')).toBeInTheDocument()

    const computersRow = screen.getByText('Laboratório 1').closest('li')
    expect(within(computersRow).getByText('30 lugares, 15 computadores')).toBeInTheDocument()
  })

  it('shows the building select only with two buildings and a heading for each building', async () => {
    mockApi(() => jsonResponse(200, answer({ buildings: [NORTH, SOUTH] })))
    renderPage()
    await screen.findByRole('heading', { level: 1, name: SCHOOL })

    const buildingSelect = screen.getByRole('combobox', { name: 'Edifício' })
    expect(within(buildingSelect).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Todos', 'Edifício Norte', 'Edifício Sul',
    ])
    expect(buildingSelect).toHaveValue('')
    expect(screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent)).toEqual([
      'Edifício Norte', 'Edifício Sul',
    ])
    expect(screen.getByText('Sala 12')).toBeInTheDocument()
    expect(screen.getByText('Laboratório 2')).toBeInTheDocument()

    fireEvent.change(buildingSelect, { target: { value: 'Edifício Sul' } })

    expect(screen.getByText('Laboratório 2')).toBeInTheDocument()
    expect(screen.queryByText('Sala 12')).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 3, name: 'Edifício Norte' })).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 3, name: 'Edifício Sul' })).toBeInTheDocument()
    expect(buildingSelect).toHaveValue('Edifício Sul')

    fireEvent.change(buildingSelect, { target: { value: '' } })

    expect(screen.getByText('Sala 12')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 3, name: 'Edifício Norte' })).toBeInTheDocument()
  })

  it('keeps the chosen building when the day changes and says that it has no rooms', async () => {
    const fetchMock = mockApi((url) => {
      const day = url.searchParams.get('day')
      if (day === TOMORROW) {
        return jsonResponse(200, answer({ day: TOMORROW, buildings: [NORTH] }))
      }
      return jsonResponse(200, answer({ buildings: [NORTH, SOUTH] }))
    })
    renderPage()
    await screen.findByRole('heading', { level: 1, name: SCHOOL })
    fireEvent.change(screen.getByRole('combobox', { name: 'Edifício' }), { target: { value: 'Edifício Sul' } })
    expect(screen.getByText('Laboratório 2')).toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: 'Dia' }), { target: { value: TOMORROW } })

    expect(await screen.findByRole('heading', { name: 'Nenhuma sala livre neste edifício neste dia.' })).toBeInTheDocument()
    expect(new URLSearchParams(screen.getByTestId('location').textContent).get('dia')).toBe(TOMORROW)
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining(`/public/free-rooms/${TOKEN}?day=${TOMORROW}`))
    const buildingSelect = screen.getByRole('combobox', { name: 'Edifício' })
    expect(buildingSelect).toHaveValue('Edifício Sul')
    expect(within(buildingSelect).getByRole('option', { name: 'Edifício Sul' })).toBeInTheDocument()
    expect(screen.queryByText('Sala 12')).not.toBeInTheDocument()
  })

  it('keeps the building in the URL, so a reload or a shared address shows the same rooms', async () => {
    mockApi(() => jsonResponse(200, answer({ buildings: [NORTH, SOUTH] })))
    renderPage(`/salas-livres/${TOKEN}?edificio=Edif%C3%ADcio+Sul`)

    const buildingSelect = await screen.findByRole('combobox', { name: 'Edifício' })
    expect(buildingSelect).toHaveValue('Edifício Sul')
    expect(screen.queryByText('Sala 12')).not.toBeInTheDocument()

    fireEvent.change(buildingSelect, { target: { value: 'Edifício Norte' } })
    expect(new URLSearchParams(screen.getByTestId('location').textContent).get('edificio')).toBe('Edifício Norte')

    fireEvent.change(buildingSelect, { target: { value: '' } })
    expect(screen.getByTestId('location').textContent).toBe('')
  })

  it('reads the day from the URL and sends it in the request', async () => {
    const fetchMock = mockApi(() => jsonResponse(200, answer({ day: '2027-03-10', buildings: [NORTH] })))
    renderPage(`/salas-livres/${TOKEN}?dia=2027-03-10`)

    await screen.findByRole('heading', { level: 1, name: SCHOOL })
    expect(screen.getByRole('combobox', { name: 'Dia' })).toHaveValue('2027-03-10')
    expect(fetchMock.mock.calls[0][0]).toContain(`/public/free-rooms/${TOKEN}?day=2027-03-10`)
  })

  it('writes the chosen day in the URL and requests that day', async () => {
    const fetchMock = mockApi((url) => {
      const day = url.searchParams.get('day')
      if (day === '2027-03-10') return jsonResponse(200, answer({ day, buildings: [NORTH] }))
      return jsonResponse(200, answer({ buildings: [NORTH] }))
    })
    renderPage()
    await screen.findByRole('heading', { level: 1, name: SCHOOL })

    fireEvent.change(screen.getByRole('combobox', { name: 'Dia' }), { target: { value: '2027-03-10' } })

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('?dia=2027-03-10'))
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining(`/public/free-rooms/${TOKEN}?day=2027-03-10`))
    await screen.findByRole('heading', { level: 1, name: SCHOOL })
    expect(screen.getByRole('combobox', { name: 'Dia' })).toHaveValue('2027-03-10')
  })

  it('goes back to today when the URL day is invalid', async () => {
    const fetchMock = mockApi(() => jsonResponse(200, answer({ buildings: [NORTH] })))
    renderPage(`/salas-livres/${TOKEN}?dia=2027-02-30`)

    await screen.findByRole('heading', { level: 1, name: SCHOOL })
    expect(screen.getByRole('combobox', { name: 'Dia' })).toHaveValue(TODAY)
    expect(fetchMock.mock.calls.every(([url]) => !String(url).includes('day='))).toBe(true)
    await waitFor(() => expect(screen.getByTestId('location').textContent).toBe(''))
  })

  it('goes back to today when the URL day is outside the school window', async () => {
    const fetchMock = mockApi((url) => {
      const day = url.searchParams.get('day')
      if (day === '2027-04-01') return jsonResponse(422, DAY_OUTSIDE)
      return jsonResponse(200, answer({ buildings: [NORTH] }))
    })
    renderPage(`/salas-livres/${TOKEN}?dia=2027-04-01`)

    expect(await screen.findByRole('heading', { level: 1, name: SCHOOL })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Dia' })).toHaveValue(TODAY)
    expect(fetchMock.mock.calls[0][0]).toContain(`/public/free-rooms/${TOKEN}?day=2027-04-01`)
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => !String(url).includes('day='))).toBe(true))
    expect(screen.getByTestId('location').textContent).toBe('')
    expect(screen.queryByRole('heading', { name: 'Não foi possível carregar as salas livres.' })).not.toBeInTheDocument()
  })

  it('shows the unavailable link texts without selectors', async () => {
    mockApi(() => jsonResponse(404, UNAVAILABLE))
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Esta ligação não está disponível.' })).toBeInTheDocument()
    expect(screen.getByText('Peça a ligação atual à escola.')).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  })

  it('shows a network error and retries with Tentar novamente', async () => {
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockImplementation(() => jsonResponse(200, answer({ buildings: [NORTH] })))
    vi.stubGlobal('fetch', fetchMock)
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Não foi possível carregar as salas livres.' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))

    expect(await screen.findByRole('heading', { level: 1, name: SCHOOL })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('says when the day has no lessons and keeps the day selector', async () => {
    mockApi(() => jsonResponse(200, answer({ state: 'NO_LESSONS' })))
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Neste dia não há aulas.' })).toBeInTheDocument()
    expect(screen.getByText('Escolha outro dia.')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Dia' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 2, name: 'Salas livres' })).toBeInTheDocument()
  })

  it('says the day is not published yet and shows no rooms or retry button', async () => {
    mockApi(() => jsonResponse(200, answer({ state: 'UNPUBLISHED', buildings: [NORTH] })))
    renderPage()

    expect(await screen.findByRole('heading', {
      name: 'O horário deste dia ainda não foi publicado.',
    })).toBeInTheDocument()
    expect(screen.queryByText('Sala 12')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Tentar novamente' })).not.toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Dia' })).toBeInTheDocument()
  })

  it('says when the school has no schedule yet', async () => {
    mockApi(() => jsonResponse(200, answer({ state: 'NO_SCHEDULE' })))
    renderPage()

    expect(await screen.findByRole('heading', { name: 'O horário ainda não está disponível.' })).toBeInTheDocument()
  })

  it('says when no room is free on the day', async () => {
    mockApi(() => jsonResponse(200, answer({ state: 'OPEN', buildings: [] })))
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Nenhuma sala livre neste dia.' })).toBeInTheDocument()
    expect(screen.queryByText('Escolha outro dia.')).not.toBeInTheDocument()
  })

  it('shows loading first and keeps the selects when only the day changes', async () => {
    const first = deferred()
    const second = deferred()
    let calls = 0
    mockApi(() => {
      calls += 1
      return calls === 1 ? first.promise : second.promise
    })
    renderPage()

    expect(document.querySelector('.state-panel--loading')).not.toBeNull()
    expect(screen.queryByRole('combobox', { name: 'Dia' })).not.toBeInTheDocument()

    first.resolve(await jsonResponse(200, answer({ buildings: [NORTH] })))
    await screen.findByText('Sala 12')

    fireEvent.change(screen.getByRole('combobox', { name: 'Dia' }), { target: { value: TOMORROW } })

    const daySelect = screen.getByRole('combobox', { name: 'Dia' })
    expect(daySelect).toHaveValue(TOMORROW)
    expect(screen.getByRole('heading', { level: 1, name: SCHOOL })).toBeInTheDocument()
    expect(document.querySelector('.state-panel--loading')).not.toBeNull()
    expect(screen.queryByText('Sala 12')).not.toBeInTheDocument()

    second.resolve(await jsonResponse(200, answer({
      day: TOMORROW,
      buildings: [{ name: 'Edifício Norte', rooms: [{ ...ROOM_PLURAL, name: 'Sala Nova 1' }] }],
    })))
    expect(await screen.findByText('Sala Nova 1')).toBeInTheDocument()
    expect(document.querySelector('.state-panel--loading')).toBeNull()
  })

  it('refreshes when the window gets focus again and never polls', async () => {
    const fetchMock = vi.fn()
      .mockImplementationOnce(() => jsonResponse(200, answer({ buildings: [NORTH] })))
      .mockImplementationOnce(() => jsonResponse(200, answer({
        buildings: [{ name: 'Edifício Norte', rooms: [{ ...ROOM_PLURAL, name: 'Sala Atualizada' }] }],
      })))
    vi.stubGlobal('fetch', fetchMock)
    const { queryClient } = renderPage()
    await screen.findByText('Sala 12')
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const [query] = queryClient.getQueryCache().getAll()
    expect(query.options.refetchInterval).toBeFalsy()

    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })

    expect(await screen.findByText('Sala Atualizada')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
