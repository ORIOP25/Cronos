import { getApiErrorMessage } from '../../utils/apiErrors'
import { addDays, normalizeTimeLabel, toIsoDate } from '../../utils/formatUtils'

const MAX_ABSENCE_DAYS = 31
const DAY_MS = 86_400_000
const WEEKDAYS = ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado']
const MONTHS = [
  'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
  'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
]

export function isAbsenceIsoDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const [year, month, day] = value.split('-').map(Number)
  const date = new Date(Date.UTC(year, month - 1, day))
  return date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day
}

function absenceDayCount(dateFrom, dateTo) {
  return Math.round((Date.parse(`${dateTo}T00:00:00Z`) - Date.parse(`${dateFrom}T00:00:00Z`)) / DAY_MS) + 1
}

export function absenceDateError(dateFrom, dateTo) {
  if (!isAbsenceIsoDate(dateFrom) || !isAbsenceIsoDate(dateTo)) return ''
  if (dateTo < dateFrom) return 'O último dia não pode ser antes do primeiro.'
  if (absenceDayCount(dateFrom, dateTo) > MAX_ABSENCE_DAYS) return 'Uma falta tem no máximo 31 dias.'
  return ''
}

export function formatAbsenceDayHeading(isoDate) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate ?? '')
  if (!match) return isoDate ?? ''
  const date = new Date(`${isoDate}T12:00:00`)
  if (Number.isNaN(date.getTime())) return isoDate
  return `${WEEKDAYS[date.getDay()]}, ${date.getDate()} de ${MONTHS[date.getMonth()]}`
}

export function formatAbsenceLessonHours(lesson) {
  return `${normalizeTimeLabel(lesson?.start_time)} a ${normalizeTimeLabel(lesson?.end_time)}`
}

export function absenceLessonClassLabel(lesson) {
  return (lesson?.classes ?? []).map((item) => item.name).filter(Boolean).join(' + ')
}

export function absenceLessonSelectLabel(lesson) {
  return `${formatAbsenceLessonHours(lesson)}, ${absenceLessonClassLabel(lesson)}`
}

export function groupAbsenceLessonsByDay(lessons = []) {
  const ordered = [...lessons].sort((left, right) => {
    const dateOrder = String(left.date ?? '').localeCompare(String(right.date ?? ''))
    if (dateOrder !== 0) return dateOrder
    const timeOrder = normalizeTimeLabel(left.start_time).localeCompare(normalizeTimeLabel(right.start_time))
    if (timeOrder !== 0) return timeOrder
    return Number(left.lesson_id ?? 0) - Number(right.lesson_id ?? 0)
  })
  const groups = []
  for (const lesson of ordered) {
    const last = groups.at(-1)
    if (last && last.date === lesson.date) {
      last.lessons.push(lesson)
    } else {
      groups.push({ date: lesson.date, lessons: [lesson] })
    }
  }
  return groups
}

export function buildAbsencePeriodPayload({
  teacherId,
  dateFrom,
  dateTo,
  startTime,
  endTime,
  withoutChoice,
  choices = [],
}) {
  return {
    teacher_id: Number(teacherId),
    date_from: dateFrom,
    date_to: dateTo,
    start_time: startTime ?? null,
    end_time: endTime ?? null,
    without_choice: withoutChoice,
    choices,
  }
}

export function orderAbsenceChoices(choicesByLesson = {}) {
  return Object.values(choicesByLesson)
    .map((choice) => ({
      lesson_id: choice.lesson_id,
      decision: choice.decision,
      substitute_teacher_id: choice.substitute_teacher_id ?? null,
      substitute_subject_id: choice.substitute_subject_id ?? null,
    }))
    .sort((left, right) => {
      const leftNumber = Number(left.lesson_id)
      const rightNumber = Number(right.lesson_id)
      if (Number.isFinite(leftNumber) && Number.isFinite(rightNumber)) return leftNumber - rightNumber
      return String(left.lesson_id).localeCompare(String(right.lesson_id))
    })
}

export function filterAbsenceChoices(choicesByLesson, lessons = []) {
  const existing = new Set((lessons ?? [])
    .filter((lesson) => lesson.state === 'NEW')
    .map((lesson) => String(lesson.lesson_id)))
  const entries = Object.entries(choicesByLesson ?? {})
  if (entries.every(([lessonId]) => existing.has(lessonId))) return choicesByLesson
  return Object.fromEntries(entries.filter(([lessonId]) => existing.has(lessonId)))
}

export function buildTeacherAbsenceUrl({ teacherId, weekStart, today = toIsoDate(new Date()) }) {
  const weekEnd = addDays(weekStart, 4)
  const startsToday = today >= weekStart && today <= weekEnd
  const params = new URLSearchParams({
    register: '1',
    teacher_id: String(teacherId),
    from: startsToday ? today : weekStart,
    to: weekEnd,
  })
  return `/absences?${params.toString()}`
}

export function getAbsencePeriodErrorMessage(error, fallback) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message.trim()) {
    return detail.message
  }
  return getApiErrorMessage(error, fallback)
}
