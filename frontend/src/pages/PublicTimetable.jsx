import { useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import FeedbackBanner from '../components/FeedbackBanner'
import StatePanel from '../components/StatePanel'
import WeekGrid from '../components/WeekGrid'
import WeekNavigator from '../components/WeekNavigator'
import { usePublicClassWeek, usePublicTimetable } from '../features/publicTimetable/data'
import { isUnavailableLink } from '../utils/publicRequest'
import { DAY_LABELS } from '../constants'
import { addDays, formatDate, getCurrentWeekMonday, toWeekMonday } from '../utils/formatUtils'
import { useMediaQuery } from '../hooks/useMediaQuery'

const CANCELLED_LABEL = 'Sem aula'
const WIDE_SCREEN_QUERY = '(min-width: 768px)'

function todayDayOfWeek() {
  return (new Date().getDay() + 6) % 7
}

function clampWeek(weekStart, minWeek, maxWeek) {
  if (minWeek && weekStart < minWeek) return minWeek
  if (maxWeek && weekStart > maxWeek) return maxWeek
  return weekStart
}

function toGridSlot(slot) {
  const cancelled = slot.status === 'CANCELLED'
  const isGroup = Boolean(slot.group_lesson)
  return {
    block_source: isGroup ? 'group' : undefined,
    date: slot.date,
    timeslot: { day_of_week: slot.day_of_week, start_time: slot.start_time, end_time: slot.end_time },
    subject: isGroup ? null : { id: slot.subject_id, name: slot.subject_name },
    room: slot.room_name ? { name: slot.room_name } : null,
    is_past: false,
    is_cancelled: cancelled,
    status_label: cancelled ? CANCELLED_LABEL : null,
  }
}

function PublicTimetableHead() {
  return (
    <>
      <title>Horário das turmas</title>
      <meta name="robots" content="noindex, nofollow" />
    </>
  )
}

function DayPicker({ days, value, onChange }) {
  return (
    <div className="btn-group mb-3" role="group" aria-label="Dia da semana">
      {days.map((day) => (
        <button
          key={day}
          type="button"
          className={`btn btn-outline-primary${day === value ? ' active' : ''}`}
          aria-pressed={day === value}
          aria-label={DAY_LABELS[day]}
          onClick={() => onChange(day)}
        >
          {DAY_LABELS[day].slice(0, 3)}
        </button>
      ))}
    </div>
  )
}

function ClassWeek({
  token,
  classId,
  weekStart,
  timeslots,
  publishByPeriodsEnabled,
  publishedUntil,
}) {
  const weekQuery = usePublicClassWeek(token, classId, weekStart)
  const isWide = useMediaQuery(WIDE_SCREEN_QUERY)
  const days = useMemo(() => [...new Set(timeslots.map((slot) => slot.day_of_week))].sort((left, right) => left - right), [timeslots])
  const [chosenDay, setChosenDay] = useState(todayDayOfWeek)
  const day = days.includes(chosenDay) ? chosenDay : days[0]
  const allSlots = useMemo(() => (weekQuery.data ?? []).map(toGridSlot), [weekQuery.data])
  const publishedSlots = useMemo(() => {
    if (!publishByPeriodsEnabled) return allSlots
    if (!publishedUntil) return []
    return allSlots.filter((slot) => !slot.date || slot.date <= publishedUntil)
  }, [allSlots, publishByPeriodsEnabled, publishedUntil])
  const weekEnd = addDays(weekStart, 6)
  const weekFullyUnpublished = publishByPeriodsEnabled
    && (!publishedUntil || weekStart > publishedUntil)
  const weekPartiallyPublished = publishByPeriodsEnabled
    && Boolean(publishedUntil)
    && publishedUntil >= weekStart
    && publishedUntil < weekEnd
  // On a phone the grid shows one day: only that day's rows and lessons.
  const slots = isWide ? publishedSlots : publishedSlots.filter((slot) => slot.timeslot.day_of_week === day)
  // A week under another grid version keeps its own lesson times as rows.
  const rows = useMemo(() => [...timeslots, ...publishedSlots.map((slot) => slot.timeslot)], [timeslots, publishedSlots])
  const gridTimeslots = isWide ? rows : rows.filter((slot) => slot.day_of_week === day)

  if (weekQuery.isError) {
    return (
      <StatePanel
        state="error"
        title="Não foi possível carregar o horário."
        description="Verifique a ligação e tente novamente."
        action={<button className="btn btn-primary" type="button" onClick={() => weekQuery.refetch()}>Tentar novamente</button>}
      />
    )
  }

  if (weekFullyUnpublished) {
    return (
      <StatePanel
        state="empty"
        title={publishedUntil
          ? `Publicado até ${formatDate(publishedUntil)}`
          : 'O horário ainda não foi publicado.'}
      />
    )
  }

  return (
    <>
      {weekPartiallyPublished && (
        <div className="mb-3">
          <FeedbackBanner tone="info">
            {`Publicado até ${formatDate(publishedUntil)}. Os dias seguintes ainda não estão publicados.`}
          </FeedbackBanner>
        </div>
      )}
      {!isWide && <DayPicker days={days} value={day} onChange={setChosenDay} />}
      <WeekGrid
        slots={slots}
        isLoading={weekQuery.isLoading}
        baseTimeslots={gridTimeslots}
        weekStart={weekStart}
        publishedUntil={publishByPeriodsEnabled ? publishedUntil : null}
        emptyTitle={isWide ? 'Sem aulas nesta semana' : 'Sem aulas neste dia'}
        emptyDescription={isWide ? 'Escolha outra semana para consultar o horário.' : 'Escolha outro dia ou outra semana.'}
      />
    </>
  )
}

export default function PublicTimetable() {
  const { token } = useParams()
  const timetableQuery = usePublicTimetable(token)
  const [classId, setClassId] = useState('')
  const [chosenWeek, setChosenWeek] = useState(getCurrentWeekMonday)
  const timetable = timetableQuery.data
  const minWeek = timetable?.start_date ? toWeekMonday(timetable.start_date) : ''
  const maxWeek = timetable?.end_date ? toWeekMonday(timetable.end_date) : ''
  const weekStart = clampWeek(chosenWeek, minWeek, maxWeek)

  let content
  if (timetableQuery.isLoading) {
    content = <StatePanel state="loading" title="A carregar o horário" />
  } else if (isUnavailableLink(timetableQuery.error)) {
    content = <StatePanel state="empty" title="Esta ligação não está disponível." description="Peça a ligação atual à escola." />
  } else if (timetableQuery.isError) {
    content = (
      <StatePanel
        state="error"
        title="Não foi possível carregar o horário."
        description="Verifique a ligação e tente novamente."
        action={<button className="btn btn-primary" type="button" onClick={() => timetableQuery.refetch()}>Tentar novamente</button>}
      />
    )
  } else if (!timetable.has_schedule) {
    content = (
      <>
        <h1 className="h3 mb-4">{timetable.school_name}</h1>
        <StatePanel state="empty" title="O horário ainda não está disponível." />
      </>
    )
  } else {
    content = (
      <>
        <h1 className="h3 mb-4">{timetable.school_name}</h1>
        <div className="d-flex flex-wrap align-items-end gap-3 mb-4">
          <div>
            <label className="form-label fw-semibold" htmlFor="public-timetable-class">Turma</label>
            <select
              id="public-timetable-class"
              className="form-select"
              value={classId}
              onChange={(event) => setClassId(event.target.value)}
            >
              <option value="">Escolha a turma</option>
              {timetable.classes.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </select>
          </div>
          {classId && (
            <WeekNavigator
              value={weekStart}
              min={minWeek}
              max={maxWeek}
              onChange={(value) => setChosenWeek(clampWeek(value, minWeek, maxWeek))}
            />
          )}
        </div>
        {classId
          ? (
            <ClassWeek
              token={token}
              classId={classId}
              weekStart={weekStart}
              timeslots={timetable.timeslots}
              publishByPeriodsEnabled={Boolean(timetable.publish_by_periods_enabled)}
              publishedUntil={timetable.published_until ?? null}
            />
          )
          : <StatePanel state="empty" title="Escolha a turma" />}
      </>
    )
  }

  return (
    <main className="public-timetable p-4">
      <PublicTimetableHead />
      {content}
    </main>
  )
}
