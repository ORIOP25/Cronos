import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import { CButton, CButtonGroup, CFormLabel, CFormSelect, CFormText } from '@coreui/react'
import FeedbackBanner from '../../components/FeedbackBanner'
import PageHeader from '../../components/PageHeader'
import PortugueseDateInput from '../../components/PortugueseDateInput'
import { TimeField } from '../../components/TimeField'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { getApiErrorCode } from '../../utils/apiErrors'
import { normalizeTimeOfDay } from '../../utils/timeOfDay'
import { useTeachers } from '../members/data'
import {
  absenceDateError,
  absenceLessonClassLabel,
  absenceLessonSelectLabel,
  buildAbsencePeriodPayload,
  filterAbsenceChoices,
  formatAbsenceDayHeading,
  formatAbsenceLessonHours,
  getAbsencePeriodErrorMessage,
  groupAbsenceLessonsByDay,
  isAbsenceIsoDate,
  orderAbsenceChoices,
} from './absencePeriodModel'
import { usePreviewAbsencePeriod, useSaveAbsencePeriod } from './data'

const EMPTY_ARRAY = []
const STALE_MESSAGE = 'A lista de aulas mudou. Veja a lista atualizada.'
const PENDING_MESSAGE = 'As aulas por decidir impedem gerar o horário até haver decisão.'
const RULE_MESSAGE = 'Para uma ausência longa e conhecida, crie antes uma regra com datas: a falta precisa de substituto em cada aula, a regra refaz o horário.'
const STATE_MESSAGES = {
  KEPT_ABSENCE: 'Falta já registada',
  KEPT_GIVEN: 'Aula já dada',
  GROUP: 'Aula de grupo, sem registo de falta',
}
const WITHOUT_CHOICE = {
  SUGGESTED: 'SUGGESTED',
  GAP: 'GAP',
}
const TEACHER_ID_PATTERN = /^[1-9]\d*$/

function candidateValue(teacherId, subjectId) {
  return `sub:${teacherId}:${subjectId}`
}

function selectionValue(choice) {
  if (!choice) return 'pending'
  if (
    choice.decision === 'SUBSTITUTED'
    && choice.substitute_teacher_id != null
    && choice.substitute_subject_id != null
  ) {
    return candidateValue(choice.substitute_teacher_id, choice.substitute_subject_id)
  }
  if (choice.decision === 'GAP') return 'gap'
  return 'pending'
}

function AbsenceLessonRow({ lesson, manualChoice, onSelect }) {
  const helpId = useId()
  const hours = formatAbsenceLessonHours(lesson)
  const classLabel = absenceLessonClassLabel(lesson)
  const meta = [lesson.subject_name, lesson.room_name].filter(Boolean).join(', ')
  const stateMessage = STATE_MESSAGES[lesson.state]
  const info = (
    <div className="absence-period__lesson-info">
      <div className="absence-period__classes">{classLabel}</div>
      {meta && <div className="absence-period__meta small text-muted">{meta}</div>}
    </div>
  )

  if (stateMessage) {
    return (
      <article className="absence-period__lesson">
        <div className="absence-period__hours">{hours}</div>
        {info}
        <p className="absence-period__state text-muted mb-0">{stateMessage}</p>
      </article>
    )
  }

  const candidates = Array.isArray(lesson.candidates) ? lesson.candidates : EMPTY_ARRAY
  const selected = manualChoice ?? {
    decision: lesson.decision,
    substitute_teacher_id: lesson.substitute_teacher_id,
    substitute_subject_id: lesson.substitute_subject_id,
  }
  const value = selectionValue(selected)
  const candidateValues = new Set(candidates.map((candidate) => candidateValue(candidate.teacher_id, candidate.subject_id)))
  const missingChoice = value.startsWith('sub:') && !candidateValues.has(value)
  const selectedCandidate = value.startsWith('sub:')
    ? candidates.find((candidate) => candidateValue(candidate.teacher_id, candidate.subject_id) === value)
    : null
  const choiceRefused = Boolean(lesson.choice_refused)
  const justification = selectedCandidate?.justification ?? ''
  let helpText = ''
  if (choiceRefused) helpText = 'O substituto escolhido deixou de estar livre. Escolha outro.'
  else if (justification) helpText = justification
  else if (value === 'gap' && candidates.length === 0) helpText = 'Sem substituto livre.'

  return (
    <article className="absence-period__lesson">
      <div className="absence-period__hours">{hours}</div>
      {info}
      <div className="absence-period__choice">
        <CFormSelect
          aria-label={absenceLessonSelectLabel(lesson)}
          aria-invalid={choiceRefused || undefined}
          aria-describedby={helpText ? helpId : undefined}
          value={value}
          onChange={(event) => onSelect(lesson, event.target.value, candidates)}
        >
          {missingChoice && (
            <option value={value}>{manualChoice?.label ?? 'Substituto escolhido'}</option>
          )}
          {candidates.map((candidate) => {
            const optionValue = candidateValue(candidate.teacher_id, candidate.subject_id)
            return (
              <option key={optionValue} value={optionValue}>
                {`${candidate.teacher_name}, ${candidate.subject_name}`}
              </option>
            )
          })}
          <option value="gap">Por repor</option>
          <option value="pending">Decidir depois</option>
        </CFormSelect>
        {helpText && (
          <div
            id={helpId}
            className={`absence-period__help small mt-1 ${choiceRefused ? 'text-danger' : 'text-muted'}`}
            role={choiceRefused ? 'alert' : undefined}
          >
            {helpText}
          </div>
        )}
      </div>
    </article>
  )
}

function AbsenceLoadingState() {
  return (
    <div className="absence-period__loading" role="status" aria-live="polite">
      <span className="visually-hidden">A carregar…</span>
      <div className="absence-period__loading-day skeleton" aria-hidden="true" />
      {[0, 1].map((row) => (
        <div key={row} className="absence-period__loading-row" aria-hidden="true">
          <span className="skeleton absence-period__loading-hours" />
          <span className="skeleton absence-period__loading-info" />
          <span className="skeleton absence-period__loading-choice" />
        </div>
      ))}
    </div>
  )
}

function AbsencePeriod() {
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const rootRef = useRef(null)
  const { data: teachers = EMPTY_ARRAY } = useTeachers()
  const previewMutation = usePreviewAbsencePeriod()
  const saveMutation = useSaveAbsencePeriod()
  const attemptScope = useAttemptScope()

  const teacherId = searchParams.get('teacher_id') ?? ''
  const dateFrom = searchParams.get('from') ?? ''
  const dateTo = searchParams.get('to') ?? ''
  const partial = searchParams.has('from_time') || searchParams.has('to_time')
  const fromTime = partial ? (searchParams.get('from_time') ?? '') : ''
  const toTime = partial ? (searchParams.get('to_time') ?? '') : ''

  const normalizedFromTime = partial ? normalizeTimeOfDay(fromTime) : null
  const normalizedToTime = partial ? normalizeTimeOfDay(toTime) : null
  const fromTimeInvalid = partial && fromTime.trim() !== '' && !normalizedFromTime
  const toTimeInvalid = partial && toTime.trim() !== '' && !normalizedToTime
  const fromTimeKey = partial ? (fromTimeInvalid ? `bad:${fromTime}` : (normalizedFromTime ?? '')) : ''
  const toTimeKey = partial ? (toTimeInvalid ? `bad:${toTime}` : (normalizedToTime ?? '')) : ''
  const formKey = [teacherId, dateFrom, dateTo, fromTimeKey, toTimeKey].join('|')
  const dateToError = absenceDateError(dateFrom, dateTo)

  const [withoutChoice, setWithoutChoice] = useState(WITHOUT_CHOICE.SUGGESTED)
  const [manualState, setManualState] = useState({ formKey: '', choices: {} })
  const manualStateRef = useRef(manualState)
  const [previewState, setPreviewState] = useState({ status: 'idle', formKey: '', bodyKey: '', data: null, error: null })
  const [previewNonce, setPreviewNonce] = useState(0)
  const [staleNotice, setStaleNotice] = useState('')
  const [saveError, setSaveError] = useState('')
  const previewMutateRef = useRef(previewMutation.mutate)
  const seqRef = useRef(0)
  const lastFormKeyRef = useRef('')
  const skipAutoPreviewRef = useRef(false)
  const staleRetryRef = useRef('')
  const previewBodyRef = useRef(null)

  const sameForm = previewState.formKey === formKey
  const displayData = sameForm ? previewState.data : null
  const activeChoices = manualState.formKey === formKey ? manualState.choices : {}
  const canPreview = TEACHER_ID_PATTERN.test(teacherId)
    && isAbsenceIsoDate(dateFrom)
    && isAbsenceIsoDate(dateTo)
    && !dateToError
    && !fromTimeInvalid
    && !toTimeInvalid
  const previewBody = canPreview
    ? buildAbsencePeriodPayload({
      teacherId,
      dateFrom,
      dateTo,
      startTime: normalizedFromTime,
      endTime: normalizedToTime,
      withoutChoice,
      choices: orderAbsenceChoices(activeChoices),
    })
    : null
  const bodyKey = previewBody ? JSON.stringify(previewBody) : ''
  const sameBody = sameForm && previewState.bodyKey === bodyKey

  const sortedTeachers = useMemo(
    () => [...teachers].sort((left, right) => left.name.localeCompare(right.name)),
    [teachers],
  )

  useEffect(() => {
    const title = rootRef.current?.querySelector('h1')
    if (!title) return
    if (!title.hasAttribute('tabindex')) title.setAttribute('tabindex', '-1')
    title.focus()
  }, [])

  useEffect(() => {
    previewMutateRef.current = previewMutation.mutate
  })

  useEffect(() => {
    previewBodyRef.current = previewBody
  })

  useEffect(() => {
    if (!previewBodyRef.current) {
      seqRef.current += 1
      skipAutoPreviewRef.current = false
      const formChanged = lastFormKeyRef.current !== formKey
      if (formChanged) {
        lastFormKeyRef.current = formKey
        manualStateRef.current = { formKey, choices: {} }
        setManualState(manualStateRef.current)
        setSaveError('')
        setStaleNotice('')
        staleRetryRef.current = ''
      }
      setPreviewState((previous) => {
        if (previous.status === 'idle' && previous.formKey === formKey) return previous
        return { status: 'idle', formKey, bodyKey: '', data: null, error: null }
      })
      return undefined
    }
    if (skipAutoPreviewRef.current) {
      skipAutoPreviewRef.current = false
      return undefined
    }

    const body = previewBodyRef.current
    const seq = seqRef.current + 1
    seqRef.current = seq
    const formChanged = lastFormKeyRef.current !== formKey
    lastFormKeyRef.current = formKey

    if (formChanged) {
      staleRetryRef.current = ''
      manualStateRef.current = { formKey, choices: {} }
      setManualState(manualStateRef.current)
      setSaveError('')
      setStaleNotice('')
      setPreviewState({ status: 'loading', formKey, bodyKey, data: null, error: null })
    } else {
      setPreviewState((previous) => ({
        status: 'loading',
        formKey,
        bodyKey,
        data: previous.formKey === formKey ? previous.data : null,
        error: null,
      }))
    }

    previewMutateRef.current(body, {
      onSuccess: (data) => {
        if (seqRef.current !== seq) return
        staleRetryRef.current = ''
        let nextBodyKey = bodyKey
        const currentManual = manualStateRef.current
        if (currentManual.formKey === formKey) {
          const filtered = filterAbsenceChoices(currentManual.choices, data.lessons)
          if (filtered !== currentManual.choices) {
            const nextPayload = buildAbsencePeriodPayload({
              teacherId,
              dateFrom,
              dateTo,
              startTime: normalizedFromTime,
              endTime: normalizedToTime,
              withoutChoice,
              choices: orderAbsenceChoices(filtered),
            })
            nextBodyKey = JSON.stringify(nextPayload)
            skipAutoPreviewRef.current = true
            manualStateRef.current = { formKey, choices: filtered }
            setManualState(manualStateRef.current)
          }
        }
        setPreviewState({ status: 'ready', formKey, bodyKey: nextBodyKey, data, error: null })
      },
      onError: (error) => {
        if (seqRef.current !== seq) return
        if (getApiErrorCode(error) === 'absence_period_changed') {
          setStaleNotice(STALE_MESSAGE)
          if (staleRetryRef.current !== bodyKey) {
            staleRetryRef.current = bodyKey
            setPreviewNonce((value) => value + 1)
            return
          }
        }
        setPreviewState((previous) => ({
          status: 'error',
          formKey,
          bodyKey,
          data: previous.formKey === formKey ? previous.data : null,
          error,
        }))
      },
    })

    return () => {
      if (seqRef.current === seq) seqRef.current += 1
    }
  }, [
    bodyKey,
    previewNonce,
    formKey,
    teacherId,
    dateFrom,
    dateTo,
    normalizedFromTime,
    normalizedToTime,
    withoutChoice,
  ])

  const updateParams = (patch) => {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous)
      for (const [key, value] of Object.entries(patch)) {
        if (value === null || value === undefined) next.delete(key)
        else next.set(key, value)
      }
      if (next.toString() === previous.toString()) return previous
      return next
    }, { replace: true })
  }

  const clearFeedback = () => {
    setStaleNotice('')
    setSaveError('')
  }

  const saveManualState = (next) => {
    manualStateRef.current = next
    setManualState(next)
  }

  const handleTeacherChange = (value) => {
    clearFeedback()
    updateParams({ teacher_id: value || null })
  }

  const handleFromChange = (value) => {
    clearFeedback()
    const patch = { from: value || null }
    if (value && (!dateTo || dateTo < value)) patch.to = value
    updateParams(patch)
  }

  const handleToChange = (value) => {
    clearFeedback()
    updateParams({ to: value || null })
  }

  const openPartial = () => {
    clearFeedback()
    updateParams({ from_time: fromTime, to_time: toTime })
  }

  const closePartial = () => {
    clearFeedback()
    updateParams({ from_time: null, to_time: null })
  }

  const handleFromTimeChange = (value) => {
    clearFeedback()
    updateParams({ from_time: value })
  }

  const handleToTimeChange = (value) => {
    clearFeedback()
    updateParams({ to_time: value })
  }

  const chooseWithoutChoice = (value) => {
    clearFeedback()
    saveManualState({ formKey, choices: {} })
    setWithoutChoice(value)
  }

  const handleLessonSelect = (lesson, optionValue, candidates) => {
    clearFeedback()
    let choice
    if (optionValue.startsWith('sub:')) {
      const candidate = candidates.find((item) => candidateValue(item.teacher_id, item.subject_id) === optionValue)
      const [, teacherRaw, subjectRaw] = optionValue.split(':')
      choice = {
        lesson_id: lesson.lesson_id,
        decision: 'SUBSTITUTED',
        substitute_teacher_id: Number(teacherRaw),
        substitute_subject_id: Number(subjectRaw),
        label: candidate ? `${candidate.teacher_name}, ${candidate.subject_name}` : undefined,
      }
    } else if (optionValue === 'gap') {
      choice = {
        lesson_id: lesson.lesson_id,
        decision: 'GAP',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }
    } else {
      choice = {
        lesson_id: lesson.lesson_id,
        decision: 'PENDING',
        substitute_teacher_id: null,
        substitute_subject_id: null,
      }
    }
    const base = manualStateRef.current.formKey === formKey ? manualStateRef.current.choices : {}
    saveManualState({
      formKey,
      choices: { ...base, [String(lesson.lesson_id)]: choice },
    })
  }

  const handleSave = () => {
    const currentReady = Boolean(previewBody) && sameBody && previewState.status === 'ready' && Boolean(previewState.data)
    if (!currentReady || saveMutation.isPending) return
    clearFeedback()
    const payload = { ...previewBody, fingerprint: previewState.data.fingerprint }
    const countToSave = Number(previewState.data.substituted ?? 0)
      + Number(previewState.data.gaps ?? 0)
      + Number(previewState.data.pending ?? 0)
    const attempt = attemptScope.capture()
    saveMutation.mutate(payload, {
      onSuccess: () => {
        if (!attemptScope.isCurrent(attempt)) return
        toast.success(countToSave === 1 ? 'Falta registada.' : 'Faltas registadas.')
        navigate('/absences', { replace: true })
      },
      onError: (error) => {
        if (!attemptScope.isCurrent(attempt)) return
        if (getApiErrorCode(error) === 'absence_period_changed') {
          setStaleNotice(STALE_MESSAGE)
          setPreviewNonce((value) => value + 1)
          return
        }
        setSaveError(getAbsencePeriodErrorMessage(error, 'Não foi possível registar as faltas.'))
      },
    })
  }

  const lessons = displayData?.lessons ?? EMPTY_ARRAY
  const groupedLessons = useMemo(() => groupAbsenceLessonsByDay(lessons), [lessons])
  const classDays = Number(displayData?.class_days ?? groupedLessons.length)
  const substituted = Number(displayData?.substituted ?? 0)
  const gaps = Number(displayData?.gaps ?? 0)
  const pending = Number(displayData?.pending ?? 0)
  const newCount = substituted + gaps + pending
  const saveLabel = `Registar ${newCount} ${newCount === 1 ? 'falta' : 'faltas'}`
  const barSummary = `${substituted} com substituto, ${gaps} por repor${pending > 0 ? `, ${pending} por decidir` : ''}`
  const previewError = sameBody ? previewState.error : null
  const previewErrorIsStale = getApiErrorCode(previewError) === 'absence_period_changed'
  const previewErrorMessage = previewError && !previewErrorIsStale
    ? getAbsencePeriodErrorMessage(previewError, 'Não foi possível pré-visualizar a falta.')
    : ''
  const showSkeleton = Boolean(previewBody) && !displayData && !(sameBody && previewState.status === 'error')
  const showEmpty = Boolean(displayData) && lessons.length === 0
  const showBar = Boolean(displayData) && lessons.length > 0 && newCount > 0
  const loadingLabel = `${lessons.length} ${lessons.length === 1 ? 'aula' : 'aulas'} em ${classDays} ${classDays === 1 ? 'dia' : 'dias'}`

  return (
    <div ref={rootRef} className="absence-period">
      <PageHeader title="Registar falta">
        <CButton
          type="button"
          color="secondary"
          variant="outline"
          onClick={() => navigate('/absences', { replace: true })}
        >
          Voltar às faltas
        </CButton>
      </PageHeader>

      <div className="absence-period__form">
        <div className="absence-period__field absence-period__field--teacher">
          <CFormLabel htmlFor="absence-teacher">Professor</CFormLabel>
          <CFormSelect
            id="absence-teacher"
            value={teacherId}
            onChange={(event) => handleTeacherChange(event.target.value)}
          >
            <option value="">Selecionar professor</option>
            {sortedTeachers.map((teacher) => (
              <option key={teacher.id} value={String(teacher.id)}>{teacher.name}</option>
            ))}
          </CFormSelect>
        </div>
        <div className="absence-period__field absence-period__field--date">
          <CFormLabel htmlFor="absence-from">Primeiro dia</CFormLabel>
          <PortugueseDateInput
            id="absence-from"
            value={dateFrom}
            onChange={handleFromChange}
          />
        </div>
        <div className="absence-period__field absence-period__field--date">
          <CFormLabel htmlFor="absence-to">Último dia</CFormLabel>
          <PortugueseDateInput
            id="absence-to"
            value={dateTo}
            aria-invalid={Boolean(dateToError) || undefined}
            aria-describedby={dateToError ? 'absence-to-error' : undefined}
            onChange={handleToChange}
          />
          {dateToError && (
            <CFormText id="absence-to-error" className="text-danger" role="alert">
              {dateToError}
            </CFormText>
          )}
        </div>
        <div className="absence-period__field absence-period__field--partial">
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            aria-expanded={partial}
            onClick={partial ? closePartial : openPartial}
          >
            {partial ? 'Dia inteiro' : 'Só parte do dia'}
          </CButton>
        </div>
        {partial && (
          <div className="absence-period__times">
            <div className="absence-period__field absence-period__field--time">
              <TimeField
                id="absence-from-time"
                label="Falta a partir das"
                value={fromTime}
                error={fromTimeInvalid ? 'Hora inválida.' : ''}
                onChange={handleFromTimeChange}
              />
            </div>
            <div className="absence-period__field absence-period__field--time">
              <TimeField
                id="absence-to-time"
                label="Falta até às"
                value={toTime}
                error={toTimeInvalid ? 'Hora inválida.' : ''}
                onChange={handleToTimeChange}
              />
            </div>
          </div>
        )}
      </div>

      {previewErrorMessage && (
        <div className="absence-period__notice">
          <FeedbackBanner tone="danger">{previewErrorMessage}</FeedbackBanner>
        </div>
      )}

      {displayData && displayData.suggest_dated_rule && (
        <div className="absence-period__notice">
          <FeedbackBanner
            tone="info"
            action={<Link to="/school-rules">Criar regra</Link>}
          >
            {RULE_MESSAGE}
          </FeedbackBanner>
        </div>
      )}

      {staleNotice && (
        <div className="absence-period__notice">
          <FeedbackBanner tone="warning">{staleNotice}</FeedbackBanner>
        </div>
      )}

      {saveError && (
        <div className="absence-period__notice">
          <FeedbackBanner tone="danger">{saveError}</FeedbackBanner>
        </div>
      )}

      {showSkeleton && <AbsenceLoadingState />}

      {showEmpty && (
        <FeedbackBanner tone="info">Não há aulas nesses dias.</FeedbackBanner>
      )}

      {lessons.length > 0 && (
        <>
          <div className="absence-period__summary">
            <p className="absence-period__count">{loadingLabel}</p>
            <CButtonGroup role="group" aria-label="Decisão para as aulas sem escolha">
              <CButton
                type="button"
                color="secondary"
                variant="outline"
                className="absence-period__choice-button"
                aria-pressed={withoutChoice === WITHOUT_CHOICE.SUGGESTED}
                onClick={() => chooseWithoutChoice(WITHOUT_CHOICE.SUGGESTED)}
              >
                Aceitar sugestões
              </CButton>
              <CButton
                type="button"
                color="secondary"
                variant="outline"
                className="absence-period__choice-button"
                aria-pressed={withoutChoice === WITHOUT_CHOICE.GAP}
                onClick={() => chooseWithoutChoice(WITHOUT_CHOICE.GAP)}
              >
                Todas por repor
              </CButton>
            </CButtonGroup>
          </div>

          <div className="absence-period__days">
            {groupedLessons.map((group) => (
              <section
                key={group.date}
                className="absence-period__day"
                aria-labelledby={`absence-day-${group.date}`}
              >
                <h2 id={`absence-day-${group.date}`} className="absence-period__day-title">
                  {formatAbsenceDayHeading(group.date)}
                </h2>
                {group.lessons.map((lesson) => (
                  <AbsenceLessonRow
                    key={lesson.lesson_id}
                    lesson={lesson}
                    manualChoice={activeChoices[String(lesson.lesson_id)]}
                    onSelect={handleLessonSelect}
                  />
                ))}
              </section>
            ))}
          </div>
        </>
      )}

      {pending > 0 && (
        <p className="absence-period__pending">{PENDING_MESSAGE}</p>
      )}

      {showBar && (
        <div className="absence-period__bar">
          <p className="absence-period__bar-summary" aria-live="polite">{barSummary}</p>
          <CButton
            type="button"
            color="primary"
            disabled={!sameBody || previewState.status !== 'ready' || saveMutation.isPending}
            onClick={handleSave}
          >
            {saveLabel}
          </CButton>
        </div>
      )}
    </div>
  )
}

export default AbsencePeriod
