import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import { CBadge, CButton, CCard, CCardBody, CCardHeader } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilArrowLeft, cilArrowRight } from '@coreui/icons'
import WeekGrid from '../components/WeekGrid'
import LessonLogModal from '../components/LessonLogModal'
import FeedbackBanner from '../components/FeedbackBanner'
import StatePanel from '../components/StatePanel'
import {
  useTeacherScheduleHorizon,
  useWeekSchedule,
} from '../features/scheduling/data'
import { useBuildings, useTimeslots, useWeekGridVersions } from '../features/catalog/data'
import { useCurrentMember } from '../features/members/data'
import { useTeacherRoleWeek } from '../features/roles/data'
import { getCurrentWeekMonday, addDays, formatWeekRange, formatDate, toWeekMonday, isAfterDate } from '../utils/formatUtils'
import { lessonSwitchesOf } from '../features/operations/lessonApprovals'
import { getApiErrorPresentation } from '../utils/apiErrors'
import { hasMemberCapability } from '../roleAccess'
import FailureState from '../components/FailureState'

const HORIZON_NOT_CONFIGURED_MESSAGE =
  'Não existe período semanal configurado para a escola. Contacte a equipa administrativa para validar o ano letivo ativo.'
const HORIZON_SYNC_POLLING_INTERVAL_MS = 30000
const HORIZON_NO_ACTIVE_GENERATION_KEY = '__no_active_generation__'
const EMPTY_ARRAY = []

function toGenerationCacheKey(activeGenerationId) {
  return activeGenerationId || HORIZON_NO_ACTIVE_GENERATION_KEY
}

function resolveHorizonErrorMessage(error) {
  const status = error?.response?.status
  if (status === 403) {
    return 'Sem permissões para consultar o seu horário semanal.'
  }
  if (status === 429) {
    return 'Atualização temporariamente limitada por excesso de pedidos. Aguarde alguns minutos e volte a tentar.'
  }
  if (status === 404) {
    return HORIZON_NOT_CONFIGURED_MESSAGE
  }
  return 'Não foi possível carregar o período semanal. Tente novamente em alguns minutos.'
}

function parseWeekParam(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null
  return toWeekMonday(value) || null
}

function MySchedules() {
  const { data: currentMember } = useCurrentMember()
  const isAdmin = hasMemberCapability(currentMember, 'admin')
  const teacherId = currentMember?.teacher_id
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedWeekStart = parseWeekParam(searchParams.get('week'))
  const [limitFeedback, setLimitFeedback] = useState('')
  const [selectedSlot, setSelectedSlot] = useState(null)
  const hasInitializedGenerationRef = useRef(false)
  const generationKeyRef = useRef(HORIZON_NO_ACTIVE_GENERATION_KEY)

  const setSelectedWeekStart = (nextWeek) => {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous)
      if (nextWeek) next.set('week', nextWeek)
      else next.delete('week')
      return next
    })
  }

  const effectiveTeacherId = typeof teacherId === 'number' ? teacherId : null

  const {
    data: horizon,
    isLoading: isLoadingHorizon,
    isError: hasHorizonError,
    error: horizonError,
  } = useTeacherScheduleHorizon({
    enabled: Boolean(effectiveTeacherId),
    refetchInterval: HORIZON_SYNC_POLLING_INTERVAL_MS,
  })

  const hardEndDate = horizon?.hard_end_date ?? null
  const recommendedWeekStart = horizon?.week_start_recommended ?? null
  const minWeekStart = horizon?.min_week_start ?? recommendedWeekStart
  const requestedWeekStart = selectedWeekStart ?? recommendedWeekStart ?? getCurrentWeekMonday()
  const weekStart = minWeekStart && isAfterDate(minWeekStart, requestedWeekStart)
    ? minWeekStart
    : hardEndDate && isAfterDate(requestedWeekStart, hardEndDate)
      ? toWeekMonday(hardEndDate)
      : requestedWeekStart

  const prevWeekStart = useMemo(() => addDays(weekStart, -7), [weekStart])
  const nextWeekStart = useMemo(() => addDays(weekStart, 7), [weekStart])
  const prevWeekBlocked = useMemo(() => {
    if (!minWeekStart) {
      return false
    }
    return isAfterDate(minWeekStart, prevWeekStart)
  }, [minWeekStart, prevWeekStart])
  const nextWeekBlocked = useMemo(() => {
    if (!hardEndDate) {
      return false
    }
    return isAfterDate(nextWeekStart, hardEndDate)
  }, [hardEndDate, nextWeekStart])

  const {
    data: fetchedWeekSlots,
    isLoading: isLoadingWeek,
    error: weekError,
    refetch: refetchWeekSchedule,
  } = useWeekSchedule(null, effectiveTeacherId, weekStart)
  const hasWeekError = Boolean(weekError)

  useEffect(() => {
    if (!effectiveTeacherId || isLoadingHorizon || hasHorizonError) return

    const currentGenerationKey = toGenerationCacheKey(horizon?.active_generation_id)
    if (!hasInitializedGenerationRef.current) {
      generationKeyRef.current = currentGenerationKey
      hasInitializedGenerationRef.current = true
      return
    }
    if (generationKeyRef.current === currentGenerationKey) return

    generationKeyRef.current = currentGenerationKey
    void refetchWeekSchedule()
  }, [
    effectiveTeacherId,
    horizon?.active_generation_id,
    hasHorizonError,
    isLoadingHorizon,
    refetchWeekSchedule,
  ])

  const publicationEnabled = Boolean(horizon?.publish_by_periods_enabled) && !isAdmin
  const publishedUntil = horizon?.published_until ?? null
  const weekEnd = addDays(weekStart, 6)
  const weekFullyUnpublished = publicationEnabled
    && (!publishedUntil || publishedUntil < weekStart)
  const weekPartiallyPublished = publicationEnabled
    && Boolean(publishedUntil)
    && publishedUntil >= weekStart
    && publishedUntil < weekEnd
  const fetchedSlots = hasWeekError ? EMPTY_ARRAY : fetchedWeekSlots ?? EMPTY_ARRAY
  const weekSlots = publicationEnabled
    ? fetchedSlots.filter((slot) => Boolean(publishedUntil) && Boolean(slot.date) && slot.date <= publishedUntil)
    : fetchedSlots
  const {
    data: roleWeek,
    isError: rolesLoadError,
    isLoading: rolesLoading,
  } = useTeacherRoleWeek(effectiveTeacherId, weekStart, {
    enabled: Boolean(effectiveTeacherId) && Boolean(weekStart),
  })
  const roleEntries = weekFullyUnpublished || rolesLoadError
    ? EMPTY_ARRAY
    : roleWeek?.entries ?? EMPTY_ARRAY

  const { data: timeslots = [] } = useTimeslots()
  const { data: weekGridVersions } = useWeekGridVersions(weekStart)
  const { data: buildings = [] } = useBuildings()

  const handlePrevWeek = () => {
    if (prevWeekBlocked && minWeekStart) {
      setLimitFeedback(`Semanas antes de ${formatDate(minWeekStart)} estão bloqueadas.`)
      return
    }
    setLimitFeedback('')
    setSelectedWeekStart(prevWeekStart)
  }

  const handleCurrentWeek = () => {
    const currentWeek = getCurrentWeekMonday()
    if (hardEndDate && isAfterDate(currentWeek, hardEndDate)) {
      setSelectedWeekStart(toWeekMonday(hardEndDate))
      setLimitFeedback(`A semana atual está após a data limite do ano letivo (${formatDate(hardEndDate)}).`)
      return
    }
    setLimitFeedback('')
    setSelectedWeekStart(currentWeek)
  }

  const handleNextWeek = () => {
    if (nextWeekBlocked && hardEndDate) {
      setLimitFeedback(`Semanas após ${formatDate(hardEndDate)} estão bloqueadas.`)
      return
    }
    setLimitFeedback('')
    setSelectedWeekStart(nextWeekStart)
  }

  const pageHeader = (
    <PageHeader
      title="Meus horários"
    />
  )

  if (!effectiveTeacherId) {
    return (
      <div>
        {pageHeader}
        <FeedbackBanner tone="danger">
          Conta de professor sem perfil associado. Contacte a administração para associar o perfil docente.
        </FeedbackBanner>
      </div>
    )
  }

  if (isLoadingHorizon) {
    return (
      <div>
        {pageHeader}
        <StatePanel state="loading" title="A carregar o seu horário semanal…" />
      </div>
    )
  }

  if (hasHorizonError) {
    return (
      <div>
        {pageHeader}
        <FeedbackBanner tone="danger">
          {resolveHorizonErrorMessage(horizonError)}
        </FeedbackBanner>
      </div>
    )
  }

  let weekContent
  if (weekFullyUnpublished) {
    weekContent = (
      <StatePanel
        state="empty"
        title={publishedUntil
          ? `Publicado até ${formatDate(publishedUntil)}`
          : 'O horário ainda não foi publicado.'}
      />
    )
  } else {
    weekContent = (
      <WeekGrid
        slots={weekSlots}
        isLoading={isLoadingWeek}
        baseTimeslots={timeslots}
        weekStart={weekStart}
        dayGrids={weekGridVersions?.days ?? null}
        gridTransitionDate={weekGridVersions?.transition_date ?? ''}
        isOperationalEnabled
        onOpenOperationalAction={setSelectedSlot}
        perspective="teacher"
        showBuilding={buildings.length >= 2}
        roleEntries={roleEntries}
        rolesLoading={Boolean(rolesLoading)}
        rolesError={Boolean(rolesLoadError)}
        publishedUntil={publicationEnabled ? publishedUntil : null}
        fitViewport
      />
    )

    if (!isLoadingWeek && !rolesLoading && !rolesLoadError && weekSlots.length === 0 && roleEntries.length === 0) {
      weekContent = (
        <StatePanel
          state="empty"
          compact
          title="Não existem blocos planeados para a semana selecionada."
        />
      )
    }
  }

  if (hasWeekError) {
    weekContent = (
      <FailureState
        variant="inline"
        presentation={{
          ...getApiErrorPresentation(weekError, 'schedule.week'),
          title: 'Não foi possível carregar o seu horário semanal',
          message: 'Verifique a ligação e volte a tentar. A semana selecionada mantém-se.',
        }}
        onRetry={() => refetchWeekSchedule()}
      />
    )
  }

  return (
    <div>
      {pageHeader}
      <CCard className="mb-4" role="region" aria-label="Horário semanal">
        <CCardHeader className="d-flex justify-content-between align-items-center flex-wrap gap-3">
          <div className="d-flex gap-2 align-items-center flex-wrap">
            <div className="fw-semibold">Semana: {formatWeekRange(weekStart)}</div>
            {!horizon?.active_generation_id && (
              <CBadge color="secondary">Ainda sem horário publicado</CBadge>
            )}
          </div>
          <fieldset className="d-flex gap-2 align-items-center flex-wrap border-0 p-0 m-0" aria-label="Navegar entre semanas">
            <CButton color="secondary" variant="outline" size="sm" onClick={handlePrevWeek}>
              <CIcon icon={cilArrowLeft} className="me-1" />
              Semana anterior
            </CButton>
            <CButton color="secondary" variant="outline" size="sm" onClick={handleCurrentWeek}>
              Semana atual
            </CButton>
            <CButton color="secondary" variant="outline" size="sm" onClick={handleNextWeek}>
              Próxima semana
              <CIcon icon={cilArrowRight} className="ms-1" />
            </CButton>
          </fieldset>
        </CCardHeader>
        <CCardBody>
          <div className="small text-muted mb-3">
            Limite de navegação: {minWeekStart ? `de ${formatDate(minWeekStart)} ` : ''}até {formatDate(hardEndDate)}.
          </div>

          {limitFeedback ? (
            <div className="mb-3"><FeedbackBanner tone="warning">{limitFeedback}</FeedbackBanner></div>
          ) : null}

          {rolesLoadError && (
            <div className="mb-3">
              <FeedbackBanner tone="warning">
                Não foi possível carregar os cargos e reuniões desta semana.
              </FeedbackBanner>
            </div>
          )}

          {weekPartiallyPublished && (
            <div className="mb-3">
              <FeedbackBanner tone="info">
                {`Publicado até ${formatDate(publishedUntil)}. Os dias seguintes ainda não estão publicados.`}
              </FeedbackBanner>
            </div>
          )}

          {weekContent}
        </CCardBody>
      </CCard>

      {selectedSlot && (
        <LessonLogModal
          key={selectedSlot.operational_block_id ?? selectedSlot.id}
          onClose={() => setSelectedSlot(null)}
          slot={selectedSlot}
          {...lessonSwitchesOf(currentMember)}
        />
      )}
    </div>
  )
}

export default MySchedules
