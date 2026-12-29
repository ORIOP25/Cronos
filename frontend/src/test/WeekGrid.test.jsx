import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import WeekGrid from '../components/WeekGrid'
import { buildWeekGridModel } from '../utils/weekGridModel'
import { getLessonLogStatus } from '../utils/presentation'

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

    const { container } = render(
      <WeekGrid
        slots={[jointSlot]}
        isLoading={false}
        baseTimeslots={[jointSlot.timeslot]}
        weekStart="2026-04-20"
      />,
    )

    const subjectLine = container.querySelector('.week-grid__subject')
    expect(within(subjectLine).getByText('Programação')).toBeInTheDocument()
    expect(within(subjectLine).getByText('10.º MAS')).toBeInTheDocument()
    expect(screen.queryByText(/em conjunto com/i)).not.toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /em conjunto com 10\.º MAS/ })).toBeInTheDocument()
  })

  it('shows the joint class label once on the subject line without a separate classes row', () => {
    const jointSlot = {
      ...baseSlot,
      class_info: undefined,
      class_infos: [
        { class_id: 11, class_name: 'TMKT 10' },
        { class_id: 12, class_name: 'TAS 10' },
      ],
      joint_classes: [{ id: 13, name: 'TMKT 10' }],
    }

    const { container } = render(
      <WeekGrid
        slots={[jointSlot]}
        isLoading={false}
        baseTimeslots={[jointSlot.timeslot]}
        weekStart="2026-04-20"
      />,
    )

    const subjectLine = container.querySelector('.week-grid__subject')
    expect(within(subjectLine).getByText('Programação')).toBeInTheDocument()
    expect(within(subjectLine).getByText('TMKT 10 + TAS 10')).toBeInTheDocument()
    expect(container.querySelectorAll('.week-grid__classes')).toHaveLength(1)
    expect(container.querySelector('.week-grid__secondary.week-grid__classes')).toBeNull()
    expect(screen.queryByText(/em conjunto com/i)).not.toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: /em conjunto com TMKT 10/ })).toBeInTheDocument()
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

describe('WeekGrid room perspective', () => {
  const renderRoomGrid = (slots, props = {}) => render(
    <WeekGrid
      slots={slots}
      isLoading={false}
      baseTimeslots={[baseSlot.timeslot]}
      weekStart="2026-04-20"
      perspective="room"
      {...props}
    />,
  )

  it('shows the class and the teacher, never the room', () => {
    renderRoomGrid([baseSlot])

    const cell = screen.getByRole('gridcell', { name: 'Programação, 10TGPSI, Prof. Ana, Planeado' })
    expect(within(cell).getByText('10TGPSI · Prof. Ana')).toBeInTheDocument()
    expect(within(cell).queryByText(/Sala 101/)).not.toBeInTheDocument()
  })

  it('lists separate cards for a shared room without a conflict', () => {
    renderRoomGrid([
      baseSlot,
      {
        ...baseSlot,
        scheduler_lesson_id: 502,
        subject: { id: 2, name: 'Matemática' },
        teacher: { id: 8, name: 'Prof. Rui' },
        class_info: { id: 12, name: '10A' },
      },
    ])

    const cell = screen.getByRole('gridcell')
    expect(within(cell).getAllByRole('button')).toHaveLength(2)
    expect(within(cell).getByText('10TGPSI · Prof. Ana')).toBeInTheDocument()
    expect(within(cell).getByText('10A · Prof. Rui')).toBeInTheDocument()
    expect(within(cell).queryByText(/Conflito/i)).not.toBeInTheDocument()
    expect(screen.queryByText('Sala 101')).not.toBeInTheDocument()
    expect(cell).toHaveAccessibleName(/Programação.*10TGPSI.*Prof\. Ana.*Matemática.*10A.*Prof\. Rui/)
  })

  it('gives the classes of a joint lesson their own line, so the teacher is readable', () => {
    renderRoomGrid([{
      ...baseSlot,
      class_infos: [{ id: 11, name: '10.º MKT' }, { id: 12, name: '10.º MAS' }],
      joint_classes: [{ id: 12, name: '10.º MAS' }],
    }])

    const cell = screen.getByRole('gridcell', {
      name: 'Programação, 10.º MKT + 10.º MAS, Prof. Ana, Planeado',
    })
    expect(within(cell).getByText('10.º MKT + 10.º MAS')).toHaveClass('week-grid__classes')
    expect(cell.querySelector('.week-grid__card')).toHaveClass('week-grid__card--lines')
    expect(within(cell).getByText('Prof. Ana')).toHaveClass('week-grid__secondary')
  })

  it('uses the room empty state copy', () => {
    render(<WeekGrid slots={[]} isLoading={false} baseTimeslots={[]} weekStart="2026-04-20" perspective="room" />)

    expect(screen.getByText('Sem aulas nesta sala')).toBeInTheDocument()
    expect(screen.getByText('Escolha outra sala ou outra semana.')).toBeInTheDocument()
  })

  it('keeps the collision warning in the class view', () => {
    render(<WeekGrid slots={[baseSlot, { ...baseSlot, scheduler_lesson_id: 502 }]} isLoading={false} baseTimeslots={[baseSlot.timeslot]} weekStart="2026-04-20" />)

    expect(screen.getByText('Conflito x2')).toBeInTheDocument()
  })

  it('names each lesson button of the room with its class and teacher', () => {
    const first = {
      ...baseSlot,
      subject: { id: 1, name: 'Educação Física' },
      teacher: { id: 7, name: 'Prof. A' },
      class_info: { id: 11, name: '10A' },
    }
    const second = {
      ...first,
      scheduler_lesson_id: 502,
      teacher: { id: 8, name: 'Prof. B' },
      class_info: { id: 12, name: '10B' },
    }

    renderRoomGrid([first, second], {
      isOperationalEnabled: true,
      onOpenOperationalAction: vi.fn(),
    })

    expect(screen.getByRole('button', { name: 'Abrir registo de Educação Física, 10A, Prof. A' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Abrir registo de Educação Física, 10B, Prof. B' })).toBeInTheDocument()
  })

  it.each(['class', 'teacher'])('keeps the lesson button name in the %s view', (perspective) => {
    render(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        perspective={perspective}
        isOperationalEnabled
        onOpenOperationalAction={vi.fn()}
      />,
    )

    expect(screen.getByRole('button', { name: 'Abrir registo de Programação' })).toBeInTheDocument()
  })

  it('prefixes lesson and block ids so keys do not collide', () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      renderRoomGrid([
        { ...baseSlot, scheduler_lesson_id: 12, operational_block_id: null },
        {
          ...baseSlot,
          scheduler_lesson_id: null,
          operational_block_id: 12,
          subject: { id: 2, name: 'Matemática' },
        },
      ], {
        isOperationalEnabled: true,
        onOpenOperationalAction: vi.fn(),
      })

      expect(consoleError.mock.calls.flat().join(' ')).not.toMatch(/same key/i)
    } finally {
      consoleError.mockRestore()
    }
  })

  it('shows every class of a joint lesson on the card and in the accessible name', () => {
    const jointSlot = {
      ...baseSlot,
      class_info: { id: 11, name: '10.º MKT' },
      class_infos: [
        { id: 11, name: '10.º MKT' },
        { id: 12, name: '10.º MAS' },
      ],
    }

    renderRoomGrid([jointSlot])

    const cell = screen.getByRole('gridcell')
    expect(within(cell).getByText('10.º MKT + 10.º MAS')).toBeInTheDocument()
    expect(within(cell).getByText('Prof. Ana')).toBeInTheDocument()
    expect(cell).toHaveAccessibleName('Programação, 10.º MKT + 10.º MAS, Prof. Ana, Planeado')
  })

  it('shows every class of a group lesson on the card and in the accessible name', () => {
    const groupSlot = {
      scheduler_lesson_id: null,
      operational_block_id: null,
      block_source: 'group',
      date: '2026-04-20',
      timeslot: baseSlot.timeslot,
      subject: null,
      teacher: { id: 8, name: 'Prof. Rui' },
      room: { id: 4, name: 'Sala 2' },
      class_info: null,
      class_infos: [
        { id: 11, name: '10TGPSI' },
        { id: 12, name: '10MKT' },
      ],
      student_group: { id: 3, name: 'Grupo 1' },
      module: null,
      can_create_occurrence: false,
      is_past: false,
    }

    renderRoomGrid([groupSlot])

    const cell = screen.getByRole('gridcell', {
      name: 'Aula de grupo Grupo 1, 10TGPSI + 10MKT, Prof. Rui',
    })
    expect(within(cell).getByText('10TGPSI + 10MKT · Prof. Rui')).toBeInTheDocument()
  })

  it('opens the second lesson of a shared room cell', () => {
    const onOpen = vi.fn()
    const second = {
      ...baseSlot,
      scheduler_lesson_id: 502,
      subject: { id: 2, name: 'Matemática' },
      teacher: { id: 8, name: 'Prof. Rui' },
      class_info: { id: 12, name: '10A' },
    }

    renderRoomGrid([baseSlot, second], {
      isOperationalEnabled: true,
      onOpenOperationalAction: onOpen,
    })

    const cell = screen.getByRole('gridcell')
    fireEvent.click(within(cell).getAllByRole('button')[1])

    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({
      scheduler_lesson_id: 502,
      subject: second.subject,
    }))
  })

  it('does not repeat the room in the cell tooltip', () => {
    renderRoomGrid([baseSlot])

    const cell = screen.getByRole('gridcell', { name: /Programação/ })
    expect(cell.getAttribute('title')).toContain('Professor: Prof. Ana')
    expect(cell.getAttribute('title')).not.toContain('Sala')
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

  it('does not call the grid of another building a new grid', () => {
    const otherBuilding = dayGrids.map((day) => (
      day.version_id === 2 ? { ...day, effective_date: '2026-09-01' } : day
    ))
    render(<WeekGrid slots={[mondaySlot, wednesdaySlot]} isLoading={false} weekStart="2026-09-21" dayGrids={otherBuilding} />)

    expect(screen.queryByText('Nova grelha')).not.toBeInTheDocument()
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
    expect(roleCells[0]).toHaveAttribute('aria-label', 'Cargo Direção de turma 10:00–11:00')
    expect(roleCells[1]).toHaveAttribute('aria-label', 'Reunião Conselho de turma 10:00–11:00')
    expect(container.querySelectorAll('.week-grid__role')).toHaveLength(2)
    expect(within(roleCells[0]).getByText('10:00–11:00')).toBeInTheDocument()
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

  it('merges the days and start times of role entries into day grids', () => {
    const dayGrids = [{
      date: '2026-04-20',
      version_id: 1,
      effective_date: '2026-01-01',
      blocks: [{ id: 10, day_of_week: 0, start_time: '09:00:00', end_time: '09:50:00' }],
    }]
    const model = buildWeekGridModel([], [], '2026-04-20', dayGrids, roleEntries)
    expect(model.activeDays).toEqual([0, 1])
    expect(model.uniqueTimes).toEqual(['09:00', '10:00'])
    expect(model.dayDateMap[1]).toBe('2026-04-21')
    expect(model.rowEndTime['09:00']).toBe('09:50')
    expect(model.rowEndTime['10:00']).toBeNull()

    render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        weekStart="2026-04-20"
        dayGrids={dayGrids}
        roleEntries={roleEntries}
      />,
    )
    expect(screen.getByText('Direção de turma')).toBeInTheDocument()
    expect(screen.getByText('Conselho de turma')).toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: 'Reunião Conselho de turma 10:00–11:00' })).toBeInTheDocument()
  })

  it('shows its own start and end without changing the lesson row end', () => {
    const dayGrids = [
      {
        date: '2026-04-20',
        version_id: 1,
        effective_date: '2026-01-01',
        blocks: [
          { id: 10, day_of_week: 0, start_time: '09:00:00', end_time: '09:50:00' },
          { id: 11, day_of_week: 0, start_time: '10:00:00', end_time: '10:50:00' },
        ],
      },
    ]
    const lessonSlot = {
      ...baseSlot,
      timeslot: { id: 12, day_of_week: 0, start_time: '09:00', end_time: '09:50' },
    }
    const baseTimeslots = [
      { id: 12, day_of_week: 0, start_time: '09:00', end_time: '09:50' },
      { id: 13, day_of_week: 0, start_time: '10:00', end_time: '10:50' },
    ]
    const meetingEntry = {
      kind: 'meeting',
      meeting_id: 5,
      title: 'Conselho de turma',
      date: '2026-04-20',
      day_of_week: 0,
      start_time: '10:00',
      end_time: '12:00',
      week: 1,
      minutes: 120,
    }
    const modelWithoutGrids = buildWeekGridModel([lessonSlot], baseTimeslots, '2026-04-20', null, [meetingEntry])
    expect(modelWithoutGrids.endTimeMap['10:00']).toBe('10:50')
    const modelWithGrids = buildWeekGridModel([lessonSlot], baseTimeslots, '2026-04-20', dayGrids, [meetingEntry])
    expect(modelWithGrids.rowEndTime['10:00']).toBe('10:50')

    const { container } = render(
      <WeekGrid
        slots={[lessonSlot]}
        isLoading={false}
        baseTimeslots={baseTimeslots}
        weekStart="2026-04-20"
        dayGrids={dayGrids}
        roleEntries={[meetingEntry]}
      />,
    )
    const timeCells = container.querySelectorAll('.week-grid__time')
    expect(timeCells[0].querySelector('.week-grid__time-end')).toHaveTextContent('09:50')
    expect(timeCells[1].querySelector('.week-grid__time-end')).toHaveTextContent('10:50')
    const roleCell = screen.getByRole('gridcell', { name: 'Reunião Conselho de turma 10:00–12:00' })
    expect(within(roleCell).getByText('10:00–12:00')).toBeInTheDocument()
  })
})

describe('WeekGrid role query empty states', () => {
  it('waits for the roles query before claiming the week is empty', () => {
    const { rerender } = render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        rolesLoading
      />,
    )
    expect(screen.queryByText('Sem aulas nesta seleção')).not.toBeInTheDocument()
    expect(screen.getByText('A carregar os cargos e reuniões')).toBeInTheDocument()

    rerender(
      <WeekGrid
        slots={[baseSlot]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        rolesLoading
      />,
    )
    expect(screen.getByText('Programação')).toBeInTheDocument()
    expect(screen.queryByText('A carregar os cargos e reuniões')).not.toBeInTheDocument()
  })

  it('does not claim the week is empty when the roles request failed', () => {
    render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
        rolesError
      />,
    )
    expect(screen.queryByText('Sem aulas nesta seleção')).not.toBeInTheDocument()
    expect(screen.getByText('Não foi possível carregar os cargos e reuniões')).toBeInTheDocument()
  })
})

describe('WeekGrid group lessons', () => {
  const groupSlot = {
    scheduler_lesson_id: null,
    operational_block_id: null,
    block_source: 'group',
    date: '2026-04-20',
    timeslot: baseSlot.timeslot,
    subject: null,
    teacher: { id: 8, name: 'Prof. Rui' },
    room: { id: 4, name: 'Sala 2' },
    class_info: null,
    class_infos: [{ id: 11, name: '10TGPSI' }, { id: 12, name: '10MKT' }],
    student_group: { id: 3, name: 'Grupo 1' },
    module: null,
    can_create_occurrence: false,
    is_past: false,
  }

  it('shows the linked subject and the group lesson at the same hour, without a conflict', () => {
    const onOpen = vi.fn()
    render(<WeekGrid slots={[groupSlot, baseSlot]} isLoading={false} isOperationalEnabled onOpenOperationalAction={onOpen} />)

    expect(screen.queryByText(/conflito/i)).not.toBeInTheDocument()
    const cell = screen.getByRole('gridcell', { name: /Programação.*Aula de grupo Grupo 1, Prof\. Rui, Sala 2/ })
    expect(within(cell).getByText('Grupo 1')).toBeInTheDocument()
    expect(within(cell).getAllByRole('button')).toHaveLength(1)
    fireEvent.click(within(cell).getByRole('button', { name: 'Abrir registo de Programação' }))
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ scheduler_lesson_id: 501 }))
  })

  it('names the classes in the teacher view and offers no lesson record', () => {
    render(<WeekGrid slots={[groupSlot]} isLoading={false} perspective="teacher" isOperationalEnabled onOpenOperationalAction={vi.fn()} />)

    const cell = screen.getByRole('gridcell', { name: 'Aula de grupo Grupo 1, 10TGPSI + 10MKT, Sala 2' })
    expect(within(cell).getByText('10TGPSI + 10MKT · Sala 2')).toBeInTheDocument()
    expect(within(cell).queryByRole('button')).not.toBeInTheDocument()
    expect(within(cell).queryByText(/registad|Registar/i)).not.toBeInTheDocument()
  })
})

describe('WeekGrid clean copy and labels (S4)', () => {
  it.each([
    ['GIVEN', 'Dada'],
    ['GAP', 'Falta'],
    ['SUBSTITUTED', 'Substituída'],
  ])('renders decided occurrence status %s as plain "%s" without decorative glyphs', (status, expectedLabel) => {
    render(
      <WeekGrid
        slots={[{
          ...baseSlot,
          is_past: true,
          occurrence_status: status,
          occurrence_decided_at: '2026-04-20T12:00:00Z',
        }]}
        isLoading={false}
        baseTimeslots={[baseSlot.timeslot]}
        weekStart="2026-04-20"
      />,
    )

    expect(screen.getByText(expectedLabel)).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/[✓✗↔]/)
  })

  it('keeps presentation COMPLETED label free of decorative glyphs', () => {
    expect(getLessonLogStatus('COMPLETED').label).toBe('Concluída')
  })

  it('uses accented Módulo in the cell tooltip and omits filler loading copy', () => {
    const { rerender } = render(
      <WeekGrid slots={[]} isLoading baseTimeslots={[baseSlot.timeslot]} weekStart="2026-04-20" />,
    )
    expect(screen.getByText('A carregar o horário')).toBeInTheDocument()
    expect(screen.queryByText('Estamos a preparar os blocos desta semana.')).not.toBeInTheDocument()

    rerender(
      <WeekGrid slots={[baseSlot]} isLoading={false} baseTimeslots={[baseSlot.timeslot]} weekStart="2026-04-20" />,
    )
    const cell = screen.getByRole('gridcell', { name: /Programação/ })
    expect(cell).toHaveAttribute('title', expect.stringContaining('Módulo: M1 (25h)'))
    expect(cell.getAttribute('title')).not.toContain('Modulo:')
  })
})

describe('WeekGrid publication cut', () => {
  const mondaySlot = {
    ...baseSlot,
    scheduler_lesson_id: 701,
    date: '2026-04-20',
    timeslot: { id: 20, day_of_week: 0, start_time: '09:00', end_time: '10:00' },
  }
  const weekTimeslots = [
    { id: 20, day_of_week: 0, start_time: '09:00', end_time: '10:00' },
    { id: 21, day_of_week: 1, start_time: '09:00', end_time: '10:00' },
    { id: 22, day_of_week: 2, start_time: '09:00', end_time: '10:00' },
  ]

  it('marks the days after publishedUntil and explains their empty cells', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        baseTimeslots={weekTimeslots}
        weekStart="2026-04-20"
        publishedUntil="2026-04-20"
      />,
    )

    const headers = screen.getAllByRole('columnheader')
    const dayHeader = (weekday) => headers.find((header) => (
      header.getAttribute('aria-label')?.startsWith(weekday)
    ))
    expect(within(dayHeader('Segunda')).queryByText('Por publicar')).not.toBeInTheDocument()
    expect(within(dayHeader('Terça')).getByText('Por publicar')).toBeInTheDocument()
    expect(within(dayHeader('Quarta')).getByText('Por publicar')).toBeInTheDocument()

    const unavailableCells = screen.getAllByRole('cell', { name: 'Dia ainda não publicado' })
    expect(unavailableCells).toHaveLength(2)
    unavailableCells.forEach((cell) => {
      expect(cell).toHaveAttribute('title', 'Dia ainda não publicado')
    })
    expect(screen.getAllByText('—')).toHaveLength(2)
  })

  it('does not mark days without publishedUntil', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        baseTimeslots={weekTimeslots}
        weekStart="2026-04-20"
      />,
    )

    expect(screen.queryByText('Por publicar')).not.toBeInTheDocument()
    expect(screen.queryByRole('cell', { name: 'Dia ainda não publicado' })).not.toBeInTheDocument()
  })
})

describe('WeekGrid create lesson on an empty hour', () => {
  const mondaySlot = {
    ...baseSlot,
    date: '2099-01-05',
    timeslot: { id: 1, day_of_week: 0, start_time: '09:00', end_time: '10:00' },
  }
  const futureGrids = [
    {
      date: '2099-01-05',
      version_id: 1,
      effective_date: '2099-01-01',
      blocks: [
        { id: 1, day_of_week: 0, start_time: '09:00:00', end_time: '10:00:00' },
        { id: 2, day_of_week: 0, start_time: '11:00:00', end_time: '12:00:00' },
      ],
    },
    {
      date: '2099-01-06',
      version_id: 1,
      effective_date: '2099-01-01',
      blocks: [{ id: 3, day_of_week: 1, start_time: '09:00:00', end_time: '10:00:00' }],
    },
    {
      date: '2099-01-07',
      version_id: 1,
      effective_date: '2099-01-01',
      blocks: [{ id: 4, day_of_week: 2, start_time: '09:00:00', end_time: '10:00:00' }],
    },
  ]
  const slotOffer = (subjectName, overrides = {}) => ({
    assignment_id: 21,
    subject_id: 1,
    subject_name: subjectName,
    teacher_name: 'Ana Silva',
    class_names: ['10.º MKT'],
    missing_minutes: 60,
    credit_minutes: 60,
    room_id: 4,
    room_name: 'Sala A',
    reasons: [],
    notices: [],
    ...overrides,
  })
  const weekOffers = [
    {
      date: '2099-01-06',
      start_time: '09:00:00',
      end_time: '10:00:00',
      offers: [
        slotOffer('Matemática'),
        slotOffer('Português', { assignment_id: 22, subject_id: 2 }),
        slotOffer('Inglês', { assignment_id: 23, subject_id: 3, reasons: ['TEACHER_BUSY'] }),
      ],
    },
    {
      date: '2099-01-05',
      start_time: '11:00:00',
      end_time: '12:00:00',
      offers: [
        slotOffer('Física', { assignment_id: 24, subject_id: 4, reasons: ['NO_ROOM'] }),
        slotOffer('Química', { assignment_id: 25, subject_id: 5, reasons: ['TEACHER_BUSY', 'CLASS_BUSY'] }),
      ],
    },
  ]

  it('shows no Criar aula buttons on empty hours without the create mode', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        weekOffers={weekOffers}
      />,
    )

    expect(screen.queryByRole('button', { name: /Criar aula/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ver motivo/ })).not.toBeInTheDocument()
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })

  it('lights only the possible empty hours and explains the impossible ones when clicked', () => {
    const onCreateLesson = vi.fn()
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={onCreateLesson}
        createMode
        weekOffers={weekOffers}
      />,
    )

    expect(screen.queryByRole('button', { name: /Criar aula, segunda 05, 11:00/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Criar aula, quarta 07/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ver motivo, quarta 07/ })).not.toBeInTheDocument()
    const tuesday = screen.getByRole('button', {
      name: 'Criar aula, terça 06, 09:00, Matemática, Português',
    })
    expect(tuesday).toHaveTextContent('Criar aula')
    expect(tuesday).toHaveTextContent('Matemática, Português')
    expect(tuesday).toHaveClass('week-grid__create')
    fireEvent.click(tuesday)
    expect(onCreateLesson).toHaveBeenCalledWith({
      date: '2099-01-06',
      startTime: '09:00',
      endTime: '10:00',
    })

    const mondayLate = screen.getByRole('button', { name: 'Ver motivo, segunda 05, 11:00' })
    expect(mondayLate).not.toHaveClass('week-grid__create')
    fireEvent.click(mondayLate)
    expect(onCreateLesson).toHaveBeenCalledTimes(1)
    const reason = screen.getByRole('status')
    expect(reason).toHaveTextContent('Segunda 05, 11:00 não aceita aula.')
    expect(reason).toHaveTextContent(
      'Física (sem sala livre), Química (professor ocupado, turma ocupada).',
    )

    fireEvent.click(mondayLate)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('shows the reason below the grid and outside the horizontal scroll region', () => {
    const { container } = render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={weekOffers}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ver motivo, segunda 05, 11:00' }))
    const scroll = container.querySelector('.week-grid-scroll')
    const table = screen.getByRole('table', { name: /grelha semanal/i })
    const reason = screen.getByRole('status')

    expect(scroll).not.toContainElement(reason)
    expect(table.compareDocumentPosition(reason) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('clears an open reason when the week offers change to another class in the same week', () => {
    const { rerender } = render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={weekOffers}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ver motivo, segunda 05, 11:00' }))
    expect(screen.getByRole('status')).toHaveTextContent('Segunda 05, 11:00 não aceita aula.')

    const otherClassOffers = [{
      date: '2099-01-05',
      start_time: '11:00:00',
      end_time: '12:00:00',
      offers: [slotOffer('Biologia', { assignment_id: 30, subject_id: 6, reasons: ['NO_ROOM'] })],
    }]
    rerender(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={otherClassOffers}
      />,
    )

    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('caps the visible subject names and keeps all of them in the accessible name', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={[{
          date: '2099-01-06',
          start_time: '09:00',
          end_time: '10:00',
          offers: [
            slotOffer('Matemática'),
            slotOffer('Português', { assignment_id: 22, subject_id: 2 }),
            slotOffer('Inglês', { assignment_id: 23, subject_id: 3 }),
          ],
        }]}
      />,
    )

    const button = screen.getByRole('button', {
      name: 'Criar aula, terça 06, 09:00, Matemática, Português, Inglês',
    })
    expect(within(button).getByText('Matemática, Português +1')).toBeInTheDocument()
  })

  it('uses the offer times and the day timeslots when there are no day grids', () => {
    const onCreateLesson = vi.fn()
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        baseTimeslots={[
          mondaySlot.timeslot,
          { id: 2, day_of_week: 1, start_time: '10:00:00', end_time: '11:00:00' },
        ]}
        weekStart="2099-01-05"
        onCreateLesson={onCreateLesson}
        createMode
        weekOffers={[{
          date: '2099-01-06',
          start_time: '10:00:00',
          end_time: '11:00:00',
          offers: [slotOffer('Matemática')],
        }]}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula, terça 06, 10:00, Matemática' }))
    expect(onCreateLesson).toHaveBeenCalledWith({
      date: '2099-01-06',
      startTime: '10:00',
      endTime: '11:00',
    })
  })

  it('offers the possible hours of a week ahead that has no lesson yet', () => {
    const onCreateLesson = vi.fn()
    const { rerender } = render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={onCreateLesson}
        createMode
        weekOffers={weekOffers}
      />,
    )
    expect(screen.getAllByRole('button', { name: /^Criar aula, / })).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Ver motivo, segunda 05, 11:00' })).toBeInTheDocument()
    expect(screen.getAllByText('—')).toHaveLength(4)

    rerender(
      <WeekGrid
        slots={[]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={onCreateLesson}
        createMode
        weekOffers={[]}
      />,
    )
    expect(screen.getByText('Sem aulas nesta seleção')).toBeInTheDocument()
  })

  it('keeps the empty state when a create-mode week has no offers', () => {
    render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={[]}
      />,
    )

    expect(screen.getByText('Sem aulas nesta seleção')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('keeps the empty state for a week with no lessons when create mode is off', () => {
    render(
      <WeekGrid
        slots={[]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        weekOffers={weekOffers}
      />,
    )

    expect(screen.getByText('Sem aulas nesta seleção')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Criar aula/ })).not.toBeInTheDocument()
  })

  it('goes back to the plain dash without create mode', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
      />,
    )

    expect(screen.queryByRole('button', { name: /Criar aula/ })).not.toBeInTheDocument()
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })

  it('shows an offer returned by the server even when the browser clock is later', () => {
    const onCreateLesson = vi.fn()
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2020-01-06"
        dayGrids={[
          {
            date: '2020-01-06',
            version_id: 1,
            effective_date: '2020-01-01',
            blocks: [{ id: 1, day_of_week: 0, start_time: '09:00:00', end_time: '10:00:00' }],
          },
          {
            date: '2020-01-07',
            version_id: 1,
            effective_date: '2020-01-01',
            blocks: [{ id: 2, day_of_week: 1, start_time: '09:00:00', end_time: '10:00:00' }],
          },
        ]}
        onCreateLesson={onCreateLesson}
        createMode
        weekOffers={[{
          date: '2020-01-07',
          start_time: '09:00:00',
          end_time: '10:00:00',
          offers: [slotOffer('Matemática')],
        }]}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula, terça 07, 09:00, Matemática' }))
    expect(onCreateLesson).toHaveBeenCalledWith({
      date: '2020-01-07',
      startTime: '09:00',
      endTime: '10:00',
    })
  })

  it('offers no create or reason button on an internship day or a day without offers', () => {
    render(
      <WeekGrid
        slots={[mondaySlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        internshipDays={['2099-01-06']}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={weekOffers}
      />,
    )

    expect(screen.queryByRole('button', { name: /Criar aula, terça 06/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ver motivo, terça 06/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Criar aula, quarta 07/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ver motivo, quarta 07/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ver motivo, segunda 05, 11:00' })).toBeInTheDocument()
  })

  it('offers no create button in a cell with a group lesson', () => {
    const groupSlot = {
      ...baseSlot,
      scheduler_lesson_id: null,
      operational_block_id: 3,
      block_source: 'group',
      date: '2099-01-06',
      timeslot: { id: 4, day_of_week: 1, start_time: '09:00', end_time: '10:00' },
      subject: null,
      class_info: null,
      class_infos: [{ id: 11, name: '10TGPSI' }, { id: 12, name: '10MKT' }],
      student_group: { id: 3, name: 'Grupo 1' },
      module: null,
      can_create_occurrence: false,
    }
    render(
      <WeekGrid
        slots={[mondaySlot, groupSlot]}
        isLoading={false}
        weekStart="2099-01-05"
        dayGrids={futureGrids}
        onCreateLesson={vi.fn()}
        createMode
        weekOffers={weekOffers}
      />,
    )

    expect(screen.getByText('Grupo 1')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Criar aula, terça 06/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ver motivo, terça 06/ })).not.toBeInTheDocument()
  })
})
