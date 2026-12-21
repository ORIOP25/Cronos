import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import WeekGrid from '../components/WeekGrid'
import { buildWeekGridModel } from '../utils/weekGridModel'

const baseSlot = {
  scheduler_lesson_id: 501,
  date: '2026-04-20',
  timeslot: {
    id: 9,
    day_of_week: 0,
    start_time: '09:00',
    end_time: '11:00',
  },
  subject: { id: 1, name: 'Programação' },
  teacher: { id: 7, name: 'Prof. Ana' },
  room: { id: 3, name: 'Sala 101' },
  class_info: { id: 11, name: '10TGPSI' },
  module: { id: 5, name: 'M1', hours_total: 25 },
  is_past: false,
  occurrence_status: null,
  hours_given: null,
}

describe('buildWeekGridModel', () => {
  it('builds collisions, baseline times, and dates', () => {
    const collision = { ...baseSlot, scheduler_lesson_id: 502 }
    const baseline = { id: 10, day_of_week: 1, start_time: '11:00:00', end_time: '12:00:00' }
    const model = buildWeekGridModel([baseSlot, collision], [baseSlot.timeslot, baseline], '2026-04-20')
    expect(model.slotMap['0:09:00']).toHaveLength(2)
    expect(model.uniqueTimes).toEqual(['09:00', '11:00'])
    expect(model.activeDays).toEqual([0, 1])
    expect(model.dayDateMap).toEqual({ 0: '2026-04-20', 1: '2026-04-21' })
  })

  it('supports empty input', () => {
    expect(buildWeekGridModel()).toEqual({ slotMap: {}, uniqueTimes: [], activeDays: [], endTimeMap: {}, dayDateMap: {} })
  })

  it('builds per-day rows from the range days without touching historical slot times', () => {
    const dayGrids = [
      { date: '2026-09-21', version_id: 1, effective_date: '2025-09-15', blocks: [{ id: 10, day_of_week: 0, start_time: '09:00:00', end_time: '09:50:00' }] },
      { date: '2026-09-22', version_id: 1, effective_date: '2025-09-15', blocks: [] },
      { date: '2026-09-23', version_id: 2, effective_date: '2026-09-23', blocks: [{ id: 11, day_of_week: 2, start_time: '10:00:00', end_time: '10:50:00' }] },
    ]
    const historicalSlot = {
      ...baseSlot,
      timeslot: { id: 12, day_of_week: 0, start_time: '08:00', end_time: '08:50' },
    }
    const model = buildWeekGridModel([baseSlot, historicalSlot], [baseSlot.timeslot], '2026-09-21', dayGrids)

    expect(model.activeDays).toEqual([0, 2])
    expect(model.uniqueTimes).toEqual(['08:00', '09:00', '10:00'])
    expect(model.dayDateMap).toEqual({ 0: '2026-09-21', 2: '2026-09-23' })
    expect(model.endTimeByDay).toEqual({ 0: { '09:00': '09:50' }, 2: { '10:00': '10:50' } })
    expect(model.rowEndTime).toEqual({ '08:00': '08:50', '09:00': null, '10:00': null })
    expect(model.versionByDay).toEqual({
      0: { versionId: 1, effectiveDate: '2025-09-15' },
      2: { versionId: 2, effectiveDate: '2026-09-23' },
    })
    expect(model.slotMap['0:08:00']).toEqual([historicalSlot])
  })

  it('keeps a single row end time when every active day agrees', () => {
    const dayGrids = [
      { date: '2026-09-21', version_id: 3, effective_date: '2026-01-05', blocks: [{ id: 20, day_of_week: 0, start_time: '08:00:00', end_time: '08:50:00' }] },
      { date: '2026-09-23', version_id: 3, effective_date: '2026-01-05', blocks: [{ id: 21, day_of_week: 2, start_time: '08:00:00', end_time: '08:50:00' }] },
    ]
    const model = buildWeekGridModel([], [], '2026-09-21', dayGrids)

    expect(model.rowEndTime).toEqual({ '08:00': '08:50' })
  })
})

describe('WeekGrid (Ponto 8.1)', () => {
  it('marks internship days on the class week grid', () => {
    render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        internshipDays={['2026-04-20']}
      />,
    )

    expect(screen.getByText('Estágio')).toBeInTheDocument()
  })

  it('uses the viewport-fit density without repeating planned metadata', () => {
    const { container } = render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        fitViewport
      />
    )

    expect(screen.getByRole('table', { name: /grelha semanal/i })).toHaveClass('week-grid--fit-viewport')
    expect(screen.queryByText('Planeado')).not.toBeInTheDocument()
    expect(container.querySelector('.week-grid__time-start')).toHaveTextContent('09:00')
    expect(container.querySelector('.week-grid__time-end')).toHaveTextContent('11:00')
  })

  it('renders a historical slot whose time is absent from the current weekly grid', () => {
    const historical = {
      ...baseSlot,
      timeslot: { id: 12, day_of_week: 0, start_time: '08:00', end_time: '08:50' },
    }
    const dayGrids = [
      {
        date: '2026-09-21',
        version_id: 2,
        effective_date: '2026-09-23',
        blocks: [{ id: 11, day_of_week: 0, start_time: '10:00:00', end_time: '10:50:00' }],
      },
    ]

    const { container } = render(
      <WeekGrid
        slots={[historical]}
        isLoading={false}
        baseTimeslots={[]}
        weekStart="2026-09-21"
        dayGrids={dayGrids}
        gridTransitionDate="2026-09-23"
      />
    )

    const starts = [...container.querySelectorAll('.week-grid__time-start')]
      .map((node) => node.textContent)
    expect(starts).toEqual(['08:00', '10:00'])
    expect(screen.getByText('Programação')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(
      'Nova grelha em vigor a partir de 23/09/2026'
    )
  })

  it('keeps long content readable through an accessible grid cell', () => {
    const longSlot = {
      ...baseSlot,
      subject: { id: 1, name: 'Programação Avançada de Aplicações Distribuídas' },
      teacher: { id: 7, name: 'Professora Ana Maria Fernandes' },
      room: { id: 3, name: 'Laboratório de Informática 3' },
    }

    render(
      <WeekGrid
        slots={[longSlot]}
        isLoading={false}
        baseTimeslots={[longSlot.timeslot]}
        weekStart="2026-04-20"
        fitViewport
      />
    )

    expect(screen.getByRole('gridcell', {
      name: /Programação Avançada de Aplicações Distribuídas, Professora Ana Maria Fernandes, Laboratório de Informática 3/i,
    })).toBeInTheDocument()
  })

  it('abre ação operacional ao clicar em bloco elegível', () => {
    const onOpenOperationalAction = vi.fn()

    render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    const slotButton = screen.getByRole('button', { name: /programação/i })
    fireEvent.click(slotButton)

    expect(onOpenOperationalAction).toHaveBeenCalledTimes(1)
    expect(onOpenOperationalAction).toHaveBeenCalledWith(expect.objectContaining({
      ...baseSlot,
      can_create_occurrence: true,
      can_decide_occurrence: false,
    }))
  })

  it('opens an active baseline block for operational registration', () => {
    const onOpenOperationalAction = vi.fn()
    const activeSlot = {
      ...baseSlot,
      scheduler_lesson_id: 902,
      block_source: 'active',
    }

    render(
      <WeekGrid
        slots={[activeSlot]}
        isLoading={false}
        baseTimeslots={[activeSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: /abrir registo/i }))
    expect(onOpenOperationalAction).toHaveBeenCalledWith(
      expect.objectContaining({
        scheduler_lesson_id: 902,
        block_source: 'active',
      })
    )
  })

  it('mantém bloco em modo leitura quando ação operacional está desativada', () => {
    const onOpenOperationalAction = vi.fn()

    render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled={false}
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    const slotButton = screen.getByRole('button', { name: /programação/i })
    expect(slotButton).toBeDisabled()
    fireEvent.click(slotButton)
    expect(onOpenOperationalAction).not.toHaveBeenCalled()
  })

  it('abre ação de ir para faltas quando ocorrência já existe', () => {
    const onOpenOperationalAction = vi.fn()
    const slotWithOccurrence = {
      ...baseSlot,
      occurrence_id: 321,
      occurrence_status: 'GAP',
      can_create_occurrence: false,
      can_decide_occurrence: true,
    }

    render(
      <WeekGrid
        slots={[slotWithOccurrence]}
        isLoading={false}
        baseTimeslots={[slotWithOccurrence.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    const slotButton = screen.getByRole('button', { name: /programação/i })
    fireEvent.click(slotButton)

    expect(onOpenOperationalAction).toHaveBeenCalledTimes(1)
    expect(onOpenOperationalAction).toHaveBeenCalledWith(
      expect.objectContaining({
        scheduler_lesson_id: 501,
        occurrence_id: 321,
        can_create_occurrence: false,
        can_decide_occurrence: true,
      })
    )
  })

  it('permite ação operacional em bloco passado quando há ação válida', () => {
    const onOpenOperationalAction = vi.fn()
    const pastSlot = {
      ...baseSlot,
      is_past: true,
      can_create_occurrence: true,
      can_decide_occurrence: false,
    }

    render(
      <WeekGrid
        slots={[pastSlot]}
        isLoading={false}
        baseTimeslots={[pastSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    const slotButton = screen.getByRole('button', { name: /programação/i })
    fireEvent.click(slotButton)

    expect(onOpenOperationalAction).toHaveBeenCalledTimes(1)
  })

  it('mostra orientação quando ocorrência já está fechada', () => {
    const onOpenOperationalAction = vi.fn()
    const closedOccurrenceSlot = {
      ...baseSlot,
      is_past: true,
      occurrence_id: 777,
      occurrence_status: 'GIVEN',
      occurrence_decided_at: '2026-04-20T10:00:00Z',
      can_create_occurrence: false,
      can_decide_occurrence: false,
    }

    render(
      <WeekGrid
        slots={[closedOccurrenceSlot]}
        isLoading={false}
        baseTimeslots={[closedOccurrenceSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
        onOpenOperationalAction={onOpenOperationalAction}
      />
    )

    const slotButton = screen.getByRole('button', { name: /programação/i })
    expect(slotButton).toBeInTheDocument()
  })

  it('mostra Concluído na ação e não adiciona linha extra de estado ao concluir aula', () => {
    const completedSlot = {
      ...baseSlot,
      lesson_log_status: 'COMPLETED',
    }

    const { container } = render(
      <WeekGrid
        slots={[completedSlot]}
        isLoading={false}
        baseTimeslots={[completedSlot.timeslot]}
        weekStart="2026-04-20"
        isOperationalEnabled
      />
    )

    expect(screen.getByText('Concluído')).toBeInTheDocument()
    expect(screen.queryByText('Registar')).not.toBeInTheDocument()
    expect(container.querySelector('.week-grid__status')).not.toBeInTheDocument()
    expect(container.querySelector('.week-grid__action--completed')).toHaveTextContent('Concluído')
  })
})

describe('WeekGrid per-lesson approval states', () => {
  const renderSlot = (slot) => render(
    <WeekGrid
      slots={[slot]}
      isLoading={false}
      baseTimeslots={[slot.timeslot]}
      weekStart="2026-04-20"
      isOperationalEnabled
      onOpenOperationalAction={vi.fn()}
    />
  )

  it('shows a submitted lesson as waiting for approval', () => {
    renderSlot({ ...baseSlot, lesson_log_status: 'SUBMITTED' })

    expect(screen.getByText('A aguardar aprovação')).toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /A aguardar aprovação/ })).toBeInTheDocument()
  })

  it('shows a rejected lesson as rejected and keeps it open for the teacher', () => {
    renderSlot({ ...baseSlot, lesson_log_status: 'REJECTED' })

    expect(screen.getByText('Rejeitada')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /programação/i })).toBeEnabled()
  })
})

describe('WeekGrid joint lessons', () => {
  it('labels a class-view joint lesson with the other classes', () => {
    const jointSlot = {
      ...baseSlot,
      joint_classes: [{ id: 12, name: '10.º MAS' }],
    }

    render(
      <WeekGrid
        slots={[jointSlot]}
        isLoading={false}
        baseTimeslots={[jointSlot.timeslot]}
        weekStart="2026-04-20"
      />,
    )

    expect(screen.getByText(/Programação · em conjunto com 10\.º MAS/)).toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /em conjunto com 10\.º MAS/ })).toBeInTheDocument()
  })

  it('shows one block with every class in the teacher view', () => {
    const jointSlot = {
      ...baseSlot,
      class_info: undefined,
      class_infos: [
        { class_id: 11, class_name: '10.º MKT' },
        { class_id: 12, class_name: '10.º MAS' },
      ],
    }

    render(
      <WeekGrid
        slots={[jointSlot]}
        isLoading={false}
        baseTimeslots={[jointSlot.timeslot]}
        weekStart="2026-04-20"
      />,
    )

    expect(screen.getByText('10.º MKT + 10.º MAS')).toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /10\.º MKT \+ 10\.º MAS/ })).toBeInTheDocument()
  })
})

describe('WeekGrid teacher perspective', () => {
  const renderTeacherGrid = (slot) => render(
    <WeekGrid
      slots={[slot]}
      isLoading={false}
      baseTimeslots={[slot.timeslot]}
      weekStart="2026-04-20"
      perspective="teacher"
    />,
  )

  it('shows the class and room instead of the teacher', () => {
    renderTeacherGrid(baseSlot)

    expect(screen.getByText('10TGPSI · Sala 101')).toBeInTheDocument()
    expect(screen.queryByText(/Prof\. Ana/)).not.toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /^Programação, 10TGPSI, Sala 101, / })).toBeInTheDocument()
  })

  it('lists every class of a joint lesson once', () => {
    renderTeacherGrid({
      ...baseSlot,
      class_info: undefined,
      class_infos: [
        { class_id: 11, class_name: '10.º MKT' },
        { class_id: 12, class_name: '10.º MAS' },
      ],
    })

    expect(screen.getAllByText(/10\.º MKT \+ 10\.º MAS/)).toHaveLength(1)
    expect(screen.getByText('10.º MKT + 10.º MAS · Sala 101')).toBeInTheDocument()
  })
})

describe('WeekGrid (W07.3 grid versions)', () => {
  const mondaySlot = {
    ...baseSlot,
    date: '2026-09-21',
    scheduler_lesson_id: 601,
    timeslot: { id: 20, day_of_week: 0, start_time: '09:00', end_time: '09:50' },
    subject: { id: 2, name: 'Programação' },
  }
  const wednesdaySlot = {
    ...baseSlot,
    date: '2026-09-23',
    scheduler_lesson_id: 602,
    timeslot: { id: 21, day_of_week: 2, start_time: '10:00', end_time: '10:50' },
    subject: { id: 3, name: 'Matemática' },
  }
  const dayGrids = [
    { date: '2026-09-21', version_id: 1, effective_date: '2025-09-15', blocks: [{ id: 10, day_of_week: 0, start_time: '09:00:00', end_time: '09:50:00' }] },
    { date: '2026-09-22', version_id: 1, effective_date: '2025-09-15', blocks: [] },
    { date: '2026-09-23', version_id: 2, effective_date: '2026-09-23', blocks: [{ id: 11, day_of_week: 2, start_time: '10:00:00', end_time: '10:50:00' }] },
    { date: '2026-09-24', version_id: 2, effective_date: '2026-09-23', blocks: [] },
  ]

  it('renders each day with its own grid blocks and marks the effective-date change', () => {
    const { container } = render(
      <WeekGrid
        slots={[mondaySlot, wednesdaySlot]}
        isLoading={false}
        baseTimeslots={[mondaySlot.timeslot, wednesdaySlot.timeslot]}
        weekStart="2026-09-21"
        dayGrids={dayGrids}
        gridTransitionDate="2026-09-23"
      />
    )

    const rows = container.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(within(rows[0]).getByText('Programação')).toBeInTheDocument()
    expect(within(rows[0]).queryByText('Matemática')).not.toBeInTheDocument()
    expect(within(rows[1]).getByText('Matemática')).toBeInTheDocument()
    expect(within(rows[1]).queryByText('Programação')).not.toBeInTheDocument()

    const timeCells = container.querySelectorAll('.week-grid__time')
    expect(timeCells).toHaveLength(2)
    expect(timeCells[0]).toHaveAttribute('aria-label', '09:00')
    expect(timeCells[0].querySelector('.week-grid__time-end')).toHaveTextContent('')
    expect(timeCells[1]).toHaveAttribute('aria-label', '10:00')
    expect(timeCells[1].querySelector('.week-grid__time-end')).toHaveTextContent('')

    expect(screen.getByRole('status')).toHaveTextContent('Nova grelha em vigor a partir de 23/09/2026')

    const badge = screen.getByTitle('Nova grelha em vigor a partir de 23/09/2026')
    expect(badge).toHaveTextContent('Nova grelha')
    expect(badge).toHaveAttribute('aria-label', 'Nova grelha em vigor a partir de 23/09/2026')
    expect(screen.getAllByText('Nova grelha')).toHaveLength(1)
  })

  it('keeps the previous rendering when dayGrids is absent', () => {
    const { container } = render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
      />
    )

    const timeCell = container.querySelector('.week-grid__time')
    expect(timeCell.querySelector('.week-grid__time-start')).toHaveTextContent('09:00')
    expect(timeCell.querySelector('.week-grid__time-end')).toHaveTextContent('11:00')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(container.querySelector('.week-grid__version-badge')).not.toBeInTheDocument()
  })
})

describe('WeekGrid role and meeting entries', () => {
  const roleEntries = [
    {
      kind: 'protected_role',
      role_id: 2,
      role_type_name: 'Direção de turma',
      day_of_week: 0,
      start_time: '10:00',
      end_time: '11:00',
      week: 1,
      minutes: 60,
    },
    {
      kind: 'meeting',
      meeting_id: 4,
      title: 'Conselho de turma',
      date: '2026-04-21',
      day_of_week: 1,
      start_time: '10:00',
      end_time: '11:00',
      week: 1,
      minutes: 60,
    },
  ]
  const roleBaseTimeslots = [
    baseSlot.timeslot,
    { id: 31, day_of_week: 0, start_time: '10:00', end_time: '11:00' },
    { id: 32, day_of_week: 1, start_time: '10:00', end_time: '11:00' },
  ]

  it('renders Cargo and Reunião plus the name as read-only cells, apart from lesson actions', () => {
    const { container } = render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={roleBaseTimeslots}
        weekStart="2026-04-20"
        roleEntries={roleEntries}
      />,
    )

    expect(screen.getByText('Cargo')).toBeInTheDocument()
    expect(screen.getByText('Direção de turma')).toBeInTheDocument()
    expect(screen.getByText('Reunião')).toBeInTheDocument()
    expect(screen.getByText('Conselho de turma')).toBeInTheDocument()

    const roleCells = container.querySelectorAll('.week-grid__cell--roles')
    expect(roleCells).toHaveLength(2)
    expect(roleCells[0]).toHaveAttribute('aria-label', 'Cargo Direção de turma')
    expect(roleCells[1]).toHaveAttribute('aria-label', 'Reunião Conselho de turma')
    expect(container.querySelectorAll('.week-grid__role')).toHaveLength(2)
    roleCells.forEach((cell) => {
      expect(cell.querySelector('button')).toBeNull()
    })
    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(screen.getByText('Programação')).toBeInTheDocument()
  })

  it('shows role cells even when the week has no lessons', () => {
    render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        baseTimeslots={roleBaseTimeslots}
        weekStart="2026-04-20"
        roleEntries={roleEntries}
      />,
    )
    expect(screen.getAllByRole('gridcell').length).toBeGreaterThan(0)
    expect(screen.getByText('Direção de turma')).toBeInTheDocument()
    expect(screen.getByText('Conselho de turma')).toBeInTheDocument()
  })
})
