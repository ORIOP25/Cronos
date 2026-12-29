import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PublicTimetable from '../pages/PublicTimetable'
import { renderWithRouter } from './testUtils'

const TOKEN = 'publicTokenA0123456789'
const SUMMARY = {
  school_name: 'Escola Profissional Teste',
  start_date: '2026-09-01',
  end_date: '2027-07-31',
  has_schedule: true,
  classes: [{ id: 7, name: '10A' }, { id: 8, name: '11B' }],
  timeslots: [
    { day_of_week: 0, start_time: '09:00', end_time: '10:00' },
    { day_of_week: 2, start_time: '09:00', end_time: '10:00' },
    { day_of_week: 2, start_time: '10:00', end_time: '11:00' },
  ],
}
const WEEK = [
  {
    date: '2027-07-28', day_of_week: 2, start_time: '09:00', end_time: '10:00',
    subject_id: 1, subject_name: 'Matemática', room_name: 'Sala 1', status: 'CANCELLED',
  },
  {
    date: '2027-07-28', day_of_week: 2, start_time: '10:00', end_time: '11:00',
    subject_id: 2, subject_name: 'Português', room_name: 'Sala 2', status: 'SCHEDULED',
  },
  {
    date: '2027-07-26', day_of_week: 0, start_time: '09:00', end_time: '10:00',
    subject_id: 3, subject_name: 'Inglês', room_name: 'Sala 3', status: 'SCHEDULED',
  },
]

const FULL_WEEK_TIMESLOTS = [0, 1, 2, 3, 4].map((day) => ({
  day_of_week: day,
  start_time: '09:00',
  end_time: '10:00',
}))

function jsonResponse(status, body) {
  return Promise.resolve(new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  }))
}

function mockApi({ summary = [200, SUMMARY], week = [200, WEEK] } = {}) {
  const fetchMock = vi.fn((url) => {
    if (String(url).includes(`/public/timetables/${TOKEN}/week`)) return jsonResponse(...week)
    if (String(url).includes(`/public/timetables/${TOKEN}`)) return jsonResponse(...summary)
    return jsonResponse(404, {})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function renderPage() {
  return renderWithRouter(
    <Routes><Route path="/horario/:token" element={<PublicTimetable />} /></Routes>,
    { initialEntries: [`/horario/${TOKEN}`] },
  )
}

function setWidth(wide) {
  vi.stubGlobal('matchMedia', vi.fn(() => ({
    matches: wide,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })))
}

describe('PublicTimetable', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2027-07-28T08:00:00'))
    setWidth(true)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('shows the school, asks search engines to stay away and lists the classes', async () => {
    mockApi()
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Escola Profissional Teste' })).toBeInTheDocument()
    await waitFor(() => {
      expect(document.head.querySelector('meta[name="robots"]')?.getAttribute('content')).toBe('noindex, nofollow')
    })
    const select = screen.getByRole('combobox', { name: 'Turma' })
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Escolha a turma', '10A', '11B',
    ])
  })

  it('shows subject and room only, with "Sem aula" for a cancelled lesson', async () => {
    const fetchMock = mockApi()
    renderPage()

    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    const cancelled = await screen.findByRole('gridcell', { name: /Matemática/ })
    expect(within(cancelled).getByText('Sem aula')).toBeInTheDocument()
    const normal = screen.getByRole('gridcell', { name: /Português/ })
    expect(within(normal).getByText('Sala 2')).toBeInTheDocument()
    expect(within(normal).queryByText('Sem aula')).not.toBeInTheDocument()
    expect(screen.queryByText('Registar')).not.toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining(`/public/timetables/${TOKEN}/week?class_id=7&week_start=2027-07-26`),
    )
  })

  it('shows a lesson whose time is not in the current grid', async () => {
    const lateLesson = {
      date: '2027-07-28', day_of_week: 2, start_time: '14:00', end_time: '15:00',
      subject_id: 4, subject_name: 'Física', room_name: 'Laboratório', status: 'SCHEDULED',
    }
    mockApi({ week: [200, [...WEEK, lateLesson]] })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByRole('gridcell', { name: /Física/ })).toBeInTheDocument()
  })

  it('shows a group lesson beside the subject of the same hour, without a conflict', async () => {
    mockApi({ week: [200, [WEEK[1], { ...WEEK[1], subject_id: null, subject_name: 'Aula de grupo', group_lesson: true, room_name: 'Sala 9' }]] })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    const cell = await screen.findByRole('gridcell', { name: /Português.*Aula de grupo, Sala 9/ })
    expect(within(cell).getByText('Sala 9')).toBeInTheDocument()
    expect(screen.queryByText(/conflito/i)).not.toBeInTheDocument()
  })

  it('keeps the week inside the school year', async () => {
    mockApi()
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByRole('button', { name: 'Próxima semana' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Semana anterior' })).toBeEnabled()
  })

  it('shows one day at a time on a phone, starting today', async () => {
    setWidth(false)
    mockApi()
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    await screen.findByRole('gridcell', { name: /Matemática/ })
    const dayHeaders = () => screen.getAllByRole('columnheader')
      .map((header) => header.getAttribute('aria-label'))
      .filter(Boolean)
    expect(dayHeaders()).toEqual([expect.stringMatching(/^Quarta/)])
    expect(screen.getByRole('button', { name: 'Quarta' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Quarta' })).toHaveTextContent('Qua')

    fireEvent.click(screen.getByRole('button', { name: 'Segunda' }))

    expect(dayHeaders()).toEqual([expect.stringMatching(/^Segunda/)])
    expect(screen.getByRole('gridcell', { name: /Inglês/ })).toBeInTheDocument()
    expect(screen.queryByRole('gridcell', { name: /Matemática/ })).not.toBeInTheDocument()
  })

  it('says the link is unavailable without revealing whether the school exists', async () => {
    mockApi({ summary: [404, { detail: { code: 'public_timetable_unavailable' } }] })
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Esta ligação não está disponível.' })).toBeInTheDocument()
    expect(screen.getByText('Peça a ligação atual à escola.')).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Turma' })).not.toBeInTheDocument()
  })

  it('says when the school has no approved timetable yet without filler descriptions', async () => {
    mockApi({ summary: [200, { ...SUMMARY, has_schedule: false }] })
    renderPage()

    expect(await screen.findByRole('heading', { name: 'O horário ainda não está disponível.' })).toBeInTheDocument()
    expect(screen.queryByText('Volte mais tarde.')).not.toBeInTheDocument()
  })

  it('cuts a partly published week after the published day and notes the rest', async () => {
    mockApi({
      summary: [200, { ...SUMMARY, publish_by_periods_enabled: true, published_until: '2027-07-28' }],
      week: [200, [
        ...WEEK,
        {
          date: '2027-07-29', day_of_week: 3, start_time: '09:00', end_time: '10:00',
          subject_id: 5, subject_name: 'Química', room_name: 'Sala 5', status: 'SCHEDULED',
        },
      ]],
    })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByText(
      'Publicado até 28/07/2027. Os dias seguintes ainda não estão publicados.',
    )).toBeInTheDocument()
    expect(await screen.findByRole('gridcell', { name: /Português/ })).toBeInTheDocument()
    expect(screen.queryByRole('gridcell', { name: /Química/ })).not.toBeInTheDocument()
  })

  it('marks the days after the published day and their empty cells in a partly published week', async () => {
    mockApi({
      summary: [200, {
        ...SUMMARY,
        timeslots: FULL_WEEK_TIMESLOTS,
        publish_by_periods_enabled: true,
        published_until: '2027-07-28',
      }],
      week: [200, WEEK],
    })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByText(
      'Publicado até 28/07/2027. Os dias seguintes ainda não estão publicados.',
    )).toBeInTheDocument()
    expect(await screen.findByRole('gridcell', { name: /Português/ })).toBeInTheDocument()
    const headers = screen.getAllByRole('columnheader')
    const headerOf = (weekday) => headers.find((header) => (
      header.getAttribute('aria-label')?.startsWith(weekday)
    ))
    expect(within(headerOf('Quarta')).queryByText('Por publicar')).not.toBeInTheDocument()
    expect(within(headerOf('Quinta')).getByText('Por publicar')).toBeInTheDocument()
    expect(within(headerOf('Sexta')).getByText('Por publicar')).toBeInTheDocument()
    const unavailableCells = screen.getAllByRole('cell', { name: 'Dia ainda não publicado' })
    expect(unavailableCells.length).toBeGreaterThan(0)
    expect(unavailableCells[0]).toHaveAttribute('title', 'Dia ainda não publicado')
  })

  it('shows no lessons and the published day for a week after the published day', async () => {
    mockApi({
      summary: [200, { ...SUMMARY, publish_by_periods_enabled: true, published_until: '2027-07-25' }],
    })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByRole('heading', { name: 'Publicado até 25/07/2027' })).toBeInTheDocument()
    expect(screen.queryByRole('gridcell', { name: /Matemática/ })).not.toBeInTheDocument()
  })

  it('says the timetable is not published yet when nothing was published', async () => {
    mockApi({
      summary: [200, { ...SUMMARY, publish_by_periods_enabled: true, published_until: null }],
    })
    renderPage()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Turma' }), { target: { value: '7' } })

    expect(await screen.findByRole('heading', {
      name: 'O horário ainda não foi publicado.',
    })).toBeInTheDocument()
    expect(screen.queryByRole('gridcell', { name: /Matemática/ })).not.toBeInTheDocument()
  })

  it('omits filler description in the select-a-class prompt', async () => {
    mockApi()
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Escolha a turma' })).toBeInTheDocument()
    expect(screen.queryByText('O horário aparece aqui.')).not.toBeInTheDocument()
  })
})
