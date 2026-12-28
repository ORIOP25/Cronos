import { useId, useState } from 'react'
import { toast } from 'react-hot-toast'
import {
  CModal,
  CModalHeader,
  CModalTitle,
  CModalBody,
  CModalFooter,
  CButton,
} from '@coreui/react'
import FeedbackBanner from '../FeedbackBanner'
import FailureState from '../FailureState'
import { DAY_LABELS } from '../../constants'
import { useClassOffers, useCreateLesson } from '../../features/scheduling/data'
import { normalizeTimeLabel } from '../../utils/formatUtils'
import { getApiErrorPresentation } from '../../utils/apiErrors'
import {
  lessonEditErrorMessage,
  lowerFirst,
  noticeLabel,
  reasonLabel,
} from '../../utils/lessonEditLabels'

const hoursFormatter = new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 2 })

function weekdayLower(dateStr) {
  if (!dateStr) return ''
  const date = new Date(`${dateStr}T12:00:00`)
  if (Number.isNaN(date.getTime())) return ''
  return DAY_LABELS[(date.getDay() + 6) % 7].toLowerCase()
}

function dayMonth(dateStr) {
  if (!dateStr) return ''
  const date = new Date(`${dateStr}T12:00:00`)
  if (Number.isNaN(date.getTime())) return dateStr
  return date.toLocaleDateString('pt-PT', { day: 'numeric', month: 'long' })
}

function timeInMinutes(value) {
  const [hours, minutes] = normalizeTimeLabel(value).split(':').map(Number)
  if (!Number.isFinite(hours) || !Number.isFinite(minutes)) return NaN
  return hours * 60 + minutes
}

function missingHoursLabel(minutes) {
  const missing = Number(minutes) || 0
  if (missing === 60) return '1 hora por dar'
  return `${hoursFormatter.format(missing / 60)} horas por dar`
}

const CreateLessonModal = ({
  classId,
  className = '',
  date,
  startTime,
  endTime,
  onClose,
}) => {
  const [chosenId, setChosenId] = useState(null)
  const [errorMessage, setErrorMessage] = useState('')
  const titleId = useId()

  const { data, isLoading, isError, error, refetch } = useClassOffers({
    classId,
    date,
    startTime,
    endTime,
  })
  const createMutation = useCreateLesson()

  const offers = Array.isArray(data) ? data : []
  const possible = offers.filter((offer) => (offer.reasons?.length ?? 0) === 0)
  const impossible = offers.filter((offer) => (offer.reasons?.length ?? 0) > 0)
  const chosen = possible.find((offer) => offer.assignment_id === chosenId) ?? possible[0] ?? null

  const hourMinutes = timeInMinutes(endTime) - timeInMinutes(startTime)
  const subtitle = [
    className,
    weekdayLower(date),
    dayMonth(date),
    normalizeTimeLabel(startTime),
  ].filter(Boolean).join(', ')

  const impossibleText = impossible.length > 0
    ? `Não podem agora: ${impossible.map((offer) => {
      const reasons = (offer.reasons ?? []).map((code) => lowerFirst(reasonLabel(code))).join(', ')
      return `${offer.subject_name} (${reasons})`
    }).join(', ')}.`
    : ''

  const showLoading = isLoading || (!data && !isError)
  const closeOnly = !showLoading && !isError && possible.length === 0
  const isPending = createMutation.isPending

  const handleSubmit = async () => {
    if (!chosen || isPending) return
    setErrorMessage('')
    try {
      await createMutation.mutateAsync({
        assignment_id: chosen.assignment_id,
        date,
        start_time: startTime,
        end_time: endTime,
        room_id: chosen.room_id,
      })
      toast.success(`Aula de ${chosen.subject_name} criada.`)
      onClose?.()
    } catch (err) {
      setErrorMessage(lessonEditErrorMessage(err, 'Não foi possível criar a aula.'))
      void refetch?.()
    }
  }

  const renderOffer = (offer) => {
    const otherClasses = (offer.class_names ?? []).filter((name) => name !== className)
    const notices = (offer.notices ?? []).map(noticeLabel).join(', ')
    const partialCredit = offer.credit_minutes != null
      && Number.isFinite(hourMinutes)
      && offer.credit_minutes < hourMinutes
      ? `Conta ${offer.credit_minutes} minutos`
      : ''
    return (
      <label
        key={offer.assignment_id}
        className={`create-lesson__offer${chosen?.assignment_id === offer.assignment_id ? ' is-chosen' : ''}`}
      >
        <input
          type="radio"
          name="create-lesson-offer"
          checked={chosen?.assignment_id === offer.assignment_id}
          onChange={() => setChosenId(offer.assignment_id)}
          disabled={isPending}
        />
        <span className="create-lesson__offer-main">
          <strong>{offer.subject_name}</strong>
          <span className="create-lesson__offer-details">
            {[offer.teacher_name, offer.room_name].filter(Boolean).join(', ')}
          </span>
          {notices && (
            <span className="create-lesson__notice text-warning-emphasis">{notices}</span>
          )}
          {otherClasses.length > 0 && (
            <span className="create-lesson__offer-details">
              {`Com ${otherClasses.join(', ')}`}
            </span>
          )}
          {partialCredit && (
            <span className="create-lesson__offer-details">{partialCredit}</span>
          )}
        </span>
        <span className="create-lesson__hours">{missingHoursLabel(offer.missing_minutes)}</span>
      </label>
    )
  }

  return (
    <CModal
      visible
      onClose={() => { if (!isPending) onClose?.() }}
      alignment="center"
      scrollable
      backdrop={isPending ? 'static' : true}
      keyboard={!isPending}
      aria-labelledby={titleId}
    >
      <CModalHeader closeButton={!isPending}>
        <CModalTitle id={titleId}>Criar aula</CModalTitle>
      </CModalHeader>

      <CModalBody>
        <p className="create-lesson__subtitle">{subtitle}</p>

        {errorMessage && (
          <div className="create-lesson__banner">
            <FeedbackBanner tone="danger">{errorMessage}</FeedbackBanner>
          </div>
        )}

        {showLoading ? (
          <div className="create-lesson__placeholder" role="status" aria-label="A carregar as disciplinas">
            <div className="create-lesson__placeholder-row" />
            <div className="create-lesson__placeholder-row" />
            <div className="create-lesson__placeholder-row" />
          </div>
        ) : isError ? (
          <FailureState
            variant="inline"
            presentation={{
              ...getApiErrorPresentation(error, 'schedule.week'),
              title: 'Não foi possível carregar as disciplinas',
              message: 'Verifique a ligação e tente novamente.',
            }}
            onRetry={() => refetch?.()}
          />
        ) : possible.length === 0 ? (
          <>
            <p className="create-lesson__none">Nenhuma disciplina desta turma pode ficar nesta hora.</p>
            {impossibleText && <p className="create-lesson__impossible">{impossibleText}</p>}
          </>
        ) : (
          <>
            <fieldset className="create-lesson__list">
              <legend className="visually-hidden">Disciplina</legend>
              {possible.map(renderOffer)}
            </fieldset>
            {impossibleText && <p className="create-lesson__impossible">{impossibleText}</p>}
          </>
        )}
      </CModalBody>

      <CModalFooter>
        {closeOnly ? (
          <CButton color="secondary" variant="outline" onClick={() => onClose?.()}>
            Fechar
          </CButton>
        ) : (
          <>
            <CButton
              color="secondary"
              variant="outline"
              onClick={() => { if (!isPending) onClose?.() }}
              disabled={isPending}
            >
              Cancelar
            </CButton>
            <CButton
              color="primary"
              onClick={() => { void handleSubmit() }}
              disabled={!chosen || isPending}
            >
              {chosen ? `Criar aula de ${chosen.subject_name}` : 'Criar aula'}
            </CButton>
          </>
        )}
      </CModalFooter>
    </CModal>
  )
}

export default CreateLessonModal
