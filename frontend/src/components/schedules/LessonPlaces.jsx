import { useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton } from '@coreui/react'
import PageHeader from '../PageHeader'
import WeekNavigator from '../WeekNavigator'
import FeedbackBanner from '../FeedbackBanner'
import StatePanel from '../StatePanel'
import FailureState from '../FailureState'
import RemoveLessonConfirm from './RemoveLessonConfirm'
import { DAY_LABELS } from '../../constants'
import {
  useLessonPlaces,
  useMoveLesson,
  useRemoveLesson,
  useWeekSchedule,
} from '../../features/scheduling/data'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { formatDateShort, formatWeekday, normalizeTimeLabel, toWeekMonday } from '../../utils/formatUtils'
import { getApiErrorCode, getApiErrorPresentation } from '../../utils/apiErrors'
import {
  lessonEditErrorMessage,
  lessonRemovedToast,
  lockLabel,
  noticesText,
  reasonLabel,
} from '../../utils/lessonEditLabels'

function weekdayIndex(dateStr) {
  if (!dateStr) return -1
  const date = new Date(`${dateStr}T12:00:00`)
  if (Number.isNaN(date.getTime())) return -1
  return (date.getDay() + 6) % 7
}

function weekdayName(dateStr) {
  const index = weekdayIndex(dateStr)
  return index < 0 ? '' : DAY_LABELS[index]
}

function dayNumber(dateStr) {
  return typeof dateStr === 'string' ? dateStr.slice(8, 10) : ''
}

function clockTime(value) {
  return normalizeTimeLabel(value)
}

function weekOf(dateStr) {
  return dateStr ? toWeekMonday(dateStr) : ''
}

const placeKey = (place) => `${place.date}|${place.start_time}|${place.end_time}|${place.room_id ?? ''}`
const cellKey = (date, time) => `${date}|${clockTime(time)}`
const WIDE_SCREEN_QUERY = '(min-width: 768px)'

function placeAccessibleName(place) {
  return [
    `Mover para ${formatWeekday(place.date)} ${dayNumber(place.date)}`,
    clockTime(place.start_time),
    place.room_name ?? '',
    noticesText(place.notices),
  ].filter(Boolean).join(', ')
}

function moveSentence(lesson, chosen, weekStart) {
  const anotherWeek = Boolean(weekStart) && weekStart !== weekOf(lesson.date)
  const datePart = (date) => (anotherWeek ? ` ${formatDateShort(date)}` : '')
  const source = `${formatWeekday(lesson.date)}${datePart(lesson.date)} ${clockTime(lesson.start_time)}`
  const target = `${formatWeekday(chosen.date)}${datePart(chosen.date)} ${clockTime(chosen.start_time)}`
  const room = chosen.room_name ? `, ${chosen.room_name}` : ''
  return `${lesson.subject_name ?? ''}, ${source} passa para ${target}${room}`
}

function movedToast(chosen) {
  const room = chosen.room_name ? `, ${chosen.room_name}` : ''
  return `Aula movida para ${formatWeekday(chosen.date)}, ${clockTime(chosen.start_time)}${room}.`
}

const LessonPlaces = ({ lessonId, classId, initialWeekStart, onClose }) => {
  const [weekStart, setWeekStart] = useState(initialWeekStart)
  const [chosenKey, setChosenKey] = useState('')
  const [activeDay, setActiveDay] = useState('')
  const [errorMessage, setErrorMessage] = useState('')
  const [showRemoveConfirm, setShowRemoveConfirm] = useState(false)
  const [moving, setMoving] = useState(false)
  const [removing, setRemoving] = useState(false)
  const headerRef = useRef(null)
  const removeButtonRef = useRef(null)
  const wasRemoveConfirmOpen = useRef(false)

  const { data, error, refetch } = useLessonPlaces(lessonId, weekStart)
  const { data: weekSlots = [] } = useWeekSchedule(classId, null, weekStart)
  const moveMutation = useMoveLesson()
  const removeMutation = useRemoveLesson()
  const isWide = useMediaQuery(WIDE_SCREEN_QUERY)
  const isMoving = moveMutation.isPending || moving
  const isRemoving = removeMutation.isPending || removing
  const isBusy = isMoving || isRemoving

  const lesson = data?.lesson ?? null
  const lock = data?.lock ?? null
  const places = useMemo(() => data?.places ?? [], [data?.places])
  const hasPossiblePlace = places.some((place) => (place.reasons?.length ?? 0) === 0)
  const noPossiblePlace = Boolean(data) && !error && !lock && !hasPossiblePlace

  useEffect(() => {
    const title = headerRef.current?.querySelector('h1')
    if (!title) return
    title.setAttribute('tabindex', '-1')
    title.focus()
  }, [])

  useEffect(() => {
    if (showRemoveConfirm && noPossiblePlace) {
      wasRemoveConfirmOpen.current = true
      return
    }
    if (!wasRemoveConfirmOpen.current) return
    wasRemoveConfirmOpen.current = false
    removeButtonRef.current?.focus()
  }, [showRemoveConfirm, noPossiblePlace])

  const grid = useMemo(() => {
    const shownLesson = Boolean(lesson) && weekOf(lesson.date) === weekStart
    const currentKey = lesson ? cellKey(lesson.date, lesson.start_time) : ''
    const otherSlots = (weekSlots ?? []).filter((slot) => (
      slot?.date && cellKey(slot.date, slot.timeslot?.start_time) !== currentKey
    ))
    const dates = new Set()
    const times = new Set()
    places.forEach((place) => {
      dates.add(place.date)
      times.add(clockTime(place.start_time))
    })
    otherSlots.forEach((slot) => {
      dates.add(slot.date)
      times.add(clockTime(slot.timeslot?.start_time))
    })
    if (shownLesson) {
      dates.add(lesson.date)
      times.add(clockTime(lesson.start_time))
    }
    const placeMap = new Map(places.map((place) => [cellKey(place.date, place.start_time), place]))
    const slotMap = new Map()
    otherSlots.forEach((slot) => {
      const key = cellKey(slot.date, slot.timeslot?.start_time)
      slotMap.set(key, [...(slotMap.get(key) ?? []), slot])
    })
    return {
      dates: [...dates].filter(Boolean).sort((left, right) => left.localeCompare(right)),
      times: [...times].filter(Boolean).sort((left, right) => left.localeCompare(right)),
      placeMap,
      slotMap,
      currentKey: shownLesson ? currentKey : '',
    }
  }, [lesson, places, weekSlots, weekStart])

  const firstPossibleDay = grid.dates.find((date) => places.some((place) => (
    place.date === date && (place.reasons?.length ?? 0) === 0 && !lock
  )))
  const activeDayShown = grid.dates.includes(activeDay)
    ? activeDay
    : (firstPossibleDay ?? grid.dates[0] ?? '')

  const chosenPlace = chosenKey
    ? places.find((place) => placeKey(place) === chosenKey && (place.reasons?.length ?? 0) === 0) ?? null
    : null

  useEffect(() => {
    if (!chosenKey) return
    const stillThere = !lock && places.some((place) => (
      placeKey(place) === chosenKey && (place.reasons?.length ?? 0) === 0
    ))
    if (!stillThere) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setChosenKey('')
    }
  }, [chosenKey, lock, places])

  const handleWeekChange = (nextWeek) => {
    setWeekStart(nextWeek)
    setChosenKey('')
    setErrorMessage('')
    setShowRemoveConfirm(false)
  }

  const handleSubmit = async () => {
    if (!chosenPlace || !lesson || isMoving) return
    setErrorMessage('')
    setMoving(true)
    try {
      await moveMutation.mutateAsync({
        lesson_id: lesson.lesson_id,
        shown_starts_at: lesson.starts_at,
        shown_room_id: lesson.room_id,
        date: chosenPlace.date,
        start_time: chosenPlace.start_time,
        end_time: chosenPlace.end_time,
        room_id: chosenPlace.room_id,
      })
      toast.success(movedToast(chosenPlace))
      onClose?.({ weekStart: weekOf(chosenPlace.date), date: chosenPlace.date })
    } catch (err) {
      setErrorMessage(lessonEditErrorMessage(err, 'Não foi possível mover a aula.'))
      const code = getApiErrorCode(err)
      if (code === 'lesson_changed' || code === 'lesson_edit_refused') {
        setChosenKey('')
        void refetch()
      }
    } finally {
      setMoving(false)
    }
  }

  const handleRemove = async () => {
    if (!lesson || isRemoving) return
    setErrorMessage('')
    setRemoving(true)
    try {
      const result = await removeMutation.mutateAsync({
        lesson_id: lesson.lesson_id,
        shown_starts_at: lesson.starts_at,
        shown_room_id: lesson.room_id,
      })
      toast.success(lessonRemovedToast(result?.notices))
      setShowRemoveConfirm(false)
      onClose?.({ weekStart: weekOf(lesson.date), date: lesson.date })
    } catch (err) {
      setShowRemoveConfirm(false)
      const message = lessonEditErrorMessage(err, 'Não foi possível remover a aula.', 'remove')
      const code = getApiErrorCode(err)
      if (code === 'lesson_changed' || code === 'lesson_edit_refused') void refetch()
      if (code === 'lesson_changed') {
        toast.error(message)
        onClose?.({ weekStart: weekOf(lesson.date), date: lesson.date })
      } else {
        setErrorMessage(message)
      }
    } finally {
      setRemoving(false)
    }
  }

  const impossibleTitle = (place) => {
    const others = (place?.reasons ?? []).slice(1).map(reasonLabel)
    return others.length > 0 ? others.join(', ') : undefined
  }

  const renderCell = (date, time) => {
    const key = cellKey(date, time)
    if (grid.currentKey && key === grid.currentKey) {
      const details = [lesson.teacher_name, lesson.room_name].filter(Boolean).join(', ')
      return (
        <div className="week-grid__card lesson-places__current">
          <div className="week-grid__subject">
            <span className="week-grid__subject-name">{lesson.subject_name ?? '—'}</span>
          </div>
          <div className="week-grid__secondary">{details}</div>
        </div>
      )
    }
    const slots = grid.slotMap.get(key)
    if (slots?.length) {
      return slots.map((slot, index) => {
        const details = [slot.teacher?.name, slot.room?.name].filter(Boolean).join(', ')
        return (
          <div
            key={`${slot.scheduler_lesson_id ?? slot.date}-${index}`}
            className="week-grid__card is-muted lesson-places__lesson"
          >
            <div className="week-grid__subject">
              <span className="week-grid__subject-name">{slot.subject?.name ?? '—'}</span>
            </div>
            <div className="week-grid__secondary">{details}</div>
          </div>
        )
      })
    }
    const place = grid.placeMap.get(key)
    if (!place || lock) return null
    const reasons = place.reasons ?? []
    if (reasons.length > 0) {
      const otherReasons = reasons.slice(1).map(reasonLabel)
      return (
        <div className="lesson-places__impossible">
          <span>{reasonLabel(reasons[0])}</span>
          {otherReasons.length > 0 && (
            <span className="visually-hidden">{otherReasons.join(', ')}</span>
          )}
        </div>
      )
    }
    const keyOfPlace = placeKey(place)
    const isChosen = keyOfPlace === chosenKey
    const notices = noticesText(place.notices)
    return (
      <button
        type="button"
        className={`lesson-places__place${notices ? ' lesson-places__place--notice' : ''}${isChosen ? ' is-chosen' : ''}`}
        aria-pressed={isChosen}
        aria-label={placeAccessibleName(place)}
        onClick={() => setChosenKey(keyOfPlace)}
        disabled={isBusy}
      >
        <span className="lesson-places__place-action">{isChosen ? 'Nova hora' : 'Mover para aqui'}</span>
        {place.room_name && <span className="lesson-places__place-room">{place.room_name}</span>}
        {notices && (
          <span className="lesson-places__place-notices">{notices}</span>
        )}
      </button>
    )
  }

  const showLoading = !data && !error
  const jointClassNames = lesson?.class_names ?? []
  const visibleDates = isWide ? grid.dates : (activeDayShown ? [activeDayShown] : [])

  return (
    <div className="lesson-places">
      <div ref={headerRef}>
        <PageHeader title="Mover aula">
          <WeekNavigator value={weekStart} onChange={handleWeekChange} />
        </PageHeader>
      </div>

      {jointClassNames.length > 1 && (
        <p className="lesson-places__joint">
          Muda em todas as turmas: {jointClassNames.join(', ')}
        </p>
      )}

      {lock && (
        <div className="lesson-places__banner">
          <FeedbackBanner tone="warning">{lockLabel(lock)}</FeedbackBanner>
        </div>
      )}

      {errorMessage && (
        <div className="lesson-places__banner">
          <FeedbackBanner tone="danger">{errorMessage}</FeedbackBanner>
        </div>
      )}

      {showLoading ? (
        <div className="lesson-places__state">
          <StatePanel state="loading" title="A carregar os sítios desta aula" />
        </div>
      ) : error ? (
        <FailureState
          variant="inline"
          presentation={{
            ...getApiErrorPresentation(error, 'schedule.week'),
            title: 'Não foi possível carregar os sítios desta aula',
            message: error?.response
              ? lessonEditErrorMessage(error, 'Não foi possível carregar os sítios desta aula.')
              : 'Verifique a ligação e tente novamente.',
          }}
          onRetry={() => refetch()}
        />
      ) : (
        <>
          {!isWide && grid.dates.length > 0 && (
            <div className="lesson-places__days">
              {grid.dates.map((date) => (
                <button
                  key={date}
                  type="button"
                  className="lesson-places__day"
                  aria-pressed={date === activeDayShown}
                  onClick={() => setActiveDay(date)}
                >
                  {weekdayName(date)} {formatDateShort(date)}
                </button>
              ))}
            </div>
          )}

          <div className="lesson-places__scroll">
            <table className="lesson-places__grid">
              <thead>
                <tr>
                  <th className="lesson-places__time-header" scope="col">Horário</th>
                  {visibleDates.map((date) => (
                    <th
                      key={date}
                      scope="col"
                      data-day={date}
                      className={`lesson-places__day-header${date === activeDayShown ? ' is-active-day' : ''}`}
                    >
                      <div>{weekdayName(date)}</div>
                      <div className="lesson-places__day-date">{formatDateShort(date)}</div>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {grid.times.map((time) => (
                  <tr key={time}>
                    <th scope="row" className="lesson-places__time">{time}</th>
                    {visibleDates.map((date) => {
                      const place = grid.placeMap.get(cellKey(date, time))
                      const title = !grid.slotMap.has(cellKey(date, time))
                        && (!grid.currentKey || cellKey(date, time) !== grid.currentKey)
                        ? impossibleTitle(place)
                        : undefined
                      return (
                        <td
                          key={date}
                          data-day={date}
                          title={title}
                          className={`lesson-places__cell${date === activeDayShown ? ' is-active-day' : ''}`}
                        >
                          {renderCell(date, time)}
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {showRemoveConfirm && noPossiblePlace && lesson && (
        <div className="lesson-places__confirm">
          <RemoveLessonConfirm
            jointNames={jointClassNames.length > 1 ? jointClassNames.join(', ') : ''}
            pending={isRemoving}
            onCancel={() => setShowRemoveConfirm(false)}
            onConfirm={() => { void handleRemove() }}
          />
        </div>
      )}

      <div className="lesson-places__bar">
        <p className="lesson-places__summary mb-0">
          {chosenPlace && lesson
            ? moveSentence(lesson, chosenPlace, weekStart)
            : noPossiblePlace
              ? 'Nenhuma hora livre nesta semana. Veja outra semana ou remova a aula.'
              : 'Escolha a nova hora.'}
        </p>
        <div className="d-flex gap-2">
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            onClick={() => onClose?.()}
            disabled={isBusy}
          >
            Cancelar
          </CButton>
          {noPossiblePlace ? (
            !showRemoveConfirm && (
              <CButton
                ref={removeButtonRef}
                type="button"
                color="danger"
                variant="outline"
                onClick={() => { setErrorMessage(''); setShowRemoveConfirm(true) }}
                disabled={isBusy}
              >
                Remover aula
              </CButton>
            )
          ) : (
            <CButton
              type="button"
              color="primary"
              onClick={() => { void handleSubmit() }}
              disabled={!chosenPlace || isBusy}
            >
              Mover aula
            </CButton>
          )}
        </div>
      </div>
    </div>
  )
}

export default LessonPlaces
