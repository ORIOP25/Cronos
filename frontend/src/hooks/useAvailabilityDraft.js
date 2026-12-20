import { useMemo, useState } from 'react'
import { AVAILABILITY_SCORES } from '../constants'
import { normalizeTimeLabel } from '../utils/formatUtils'

const { AULAS } = AVAILABILITY_SCORES

// Chaves "semana:id" (marcas) e "semana:dia" (almoço) mantêm cada semana separada.
const cellKey = (week, id) => `${week}:${id}`
const parseKey = (key) => key.split(':').map(Number)
const withoutWeekTwo = (edits) => Object.fromEntries(
  Object.entries(edits).filter(([key]) => parseKey(key)[0] !== 2)
)
const todayIso = () => new Date().toLocaleDateString('sv-SE')

const countDifferences = (edits, persisted) => (
  Object.keys(edits).filter((key) => (edits[key] ?? null) !== (persisted[key] ?? null)).length
)

/**
 * Local draft of availability edits over the stored grid, plus the active paint tool.
 * `availability` is the API read: `{ alternation_start, slots, lunch }` (`lunch` and
 * `alternation_start` exist only for teachers). `kind` picks the save body.
 * `disabled` freezes edits (read-only or while saving).
 */
export function useAvailabilityDraft({ timeslots, availability, disabled, kind = 'class' }) {
  const isTeacher = kind === 'teacher'
  const [markEdits, setMarkEdits] = useState({})
  const [lunchEdits, setLunchEdits] = useState({})
  const [alternationEdit, setAlternationEdit] = useState(undefined)
  const [selectedWeek, setSelectedWeek] = useState(1)
  const [selectedScore, setSelectedScore] = useState(AULAS)
  const validIds = useMemo(() => new Set(timeslots.map((slot) => slot.id)), [timeslots])

  const persistedMarks = useMemo(
    () => Object.fromEntries(
      (availability?.slots ?? [])
        .filter((row) => validIds.has(row.timeslot_id))
        .map((row) => [cellKey(row.week ?? 1, row.timeslot_id), Number(row.score)])
    ),
    [availability, validIds]
  )
  const persistedLunch = useMemo(
    () => Object.fromEntries(
      (availability?.lunch ?? []).map((row) => [cellKey(row.week ?? 1, row.weekday), normalizeTimeLabel(row.start_time)])
    ),
    [availability]
  )
  const persistedAlternation = availability?.alternation_start ?? null

  const marks = useMemo(() => ({ ...persistedMarks, ...markEdits }), [persistedMarks, markEdits])
  const lunch = useMemo(() => ({ ...persistedLunch, ...lunchEdits }), [persistedLunch, lunchEdits])
  const alternationStart = alternationEdit === undefined ? persistedAlternation : alternationEdit
  const week = alternationStart === null ? 1 : selectedWeek

  const draftMap = useMemo(
    () => Object.fromEntries(
      timeslots
        .filter((slot) => marks[cellKey(week, slot.id)] != null)
        .map((slot) => [slot.id, marks[cellKey(week, slot.id)]])
    ),
    [timeslots, marks, week]
  )

  const changedCount = countDifferences(markEdits, persistedMarks)
  const optionsChanged = (alternationStart !== persistedAlternation ? 1 : 0)
    + countDifferences(lunchEdits, persistedLunch)

  const setMarks = (entries) => {
    setMarkEdits((current) => {
      const next = { ...current }
      for (const [key, score] of entries) {
        if (score === (persistedMarks[key] ?? null)) delete next[key]
        else next[key] = score
      }
      return next
    })
  }

  const handleGridChange = (id, score) => {
    if (disabled) return
    setMarks([[cellKey(week, id), score]])
  }

  // Dia completo: Aulas em todos os tempos do dia, só nesta grelha e nesta semana.
  const fillDay = (day) => {
    if (disabled) return
    setMarks(timeslots.filter((slot) => slot.day_of_week === day).map((slot) => [cellKey(week, slot.id), AULAS]))
  }

  const setAlternation = (enabled) => {
    if (disabled) return
    if (!enabled) {
      setAlternationEdit(null)
      setSelectedWeek(1)
      setMarkEdits((current) => withoutWeekTwo(current))
      setLunchEdits((current) => withoutWeekTwo(current))
      return
    }
    setAlternationEdit(persistedAlternation ?? todayIso())
    // A semana 2 em branco seria "sem aulas"; parte da semana 1 se ainda não tem nada.
    const weekTwoEmpty = !Object.keys(marks).some((key) => parseKey(key)[0] === 2 && marks[key] != null)
    if (weekTwoEmpty) {
      setMarks(timeslots.filter((slot) => marks[cellKey(1, slot.id)] != null).map((slot) => [cellKey(2, slot.id), marks[cellKey(1, slot.id)]]))
    }
  }

  const setLunch = (weekday, value) => {
    if (disabled) return
    const key = cellKey(week, weekday)
    setLunchEdits((current) => {
      const next = { ...current }
      if (value === (persistedLunch[key] ?? '')) delete next[key]
      else next[key] = value
      return next
    })
  }

  const buildPayload = () => {
    const weeks = alternationStart === null ? [1] : [1, 2]
    const slots = Object.entries(marks)
      .map(([key, score]) => ({ key, score, parts: parseKey(key) }))
      .filter(({ score, parts }) => score != null && weeks.includes(parts[0]) && validIds.has(parts[1]))
      .map(({ score, parts: [slotWeek, id] }) => ({ timeslot_id: id, week: slotWeek, score }))
      .sort((a, b) => a.week - b.week || a.timeslot_id - b.timeslot_id)
    if (!isTeacher) return { slots: slots.map(({ timeslot_id, score }) => ({ timeslot_id, score })) }
    const lunchItems = Object.entries(lunch)
      .filter(([key, startTime]) => startTime && weeks.includes(parseKey(key)[0]))
      .map(([key, startTime]) => ({ weekday: parseKey(key)[1], week: parseKey(key)[0], start_time: startTime }))
      .sort((a, b) => a.week - b.week || a.weekday - b.weekday)
    return { alternation_start: alternationStart, slots, lunch: lunchItems }
  }

  return {
    draftMap,
    changedCount,
    isDirty: changedCount > 0 || optionsChanged > 0,
    // Alternância ligada sem data não se pode guardar.
    isInvalid: alternationStart === '',
    selectedScore,
    setSelectedScore,
    handleGridChange,
    fillDay,
    week,
    setWeek: setSelectedWeek,
    alternationStart,
    setAlternation,
    setAlternationStart: (value) => { if (!disabled) setAlternationEdit(value) },
    lunchFor: (weekday) => lunch[cellKey(week, weekday)] ?? '',
    setLunch,
    reset: () => {
      setMarkEdits({})
      setLunchEdits({})
      setAlternationEdit(undefined)
      setSelectedWeek(1)
    },
    buildPayload,
  }
}
