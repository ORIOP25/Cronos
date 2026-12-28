import { useId, useMemo, useState } from 'react'
import { toast } from 'react-hot-toast'
import { Link } from 'react-router-dom'
import {
  CModal,
  CModalHeader,
  CModalTitle,
  CModalBody,
  CModalFooter,
  CButton,
  CFormCheck,
  CFormTextarea,
  CBadge,
  CSpinner,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilCheckCircle, cilXCircle, cilSave } from '@coreui/icons'
import FeedbackBanner from './FeedbackBanner'
import { useUpsertLessonLog } from '../features/operations/data'
import { getApiErrorMessage, isApiErrorTransient } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { formatDateLong } from '../utils/formatUtils'
import { getLessonLogStatus } from '../utils/presentation'
import { lessonEditErrorMessage } from '../utils/lessonEditLabels'

/**
 * LessonLogModal — lesson registration modal.
 * PENDING, REJECTED → the teacher sends the lesson for approval with "Aula dada".
 * SUBMITTED → the teacher corrects and resends; the administrator approves with "Aula dada".
 * COMPLETED → read-only for the teacher; the administrator can correct it.
 * OCCURRENCE → read-only.
 * Lesson logs off: only the absence is offered. Approval off: "Aula dada" counts at once.
 */
const LessonLogModal = ({
  onClose, slot, isAdmin = false, readOnly = false, allowedActions, referenceDate,
  lessonLogsEnabled = true, lessonApprovalEnabled = true, onMove, onRemove,
}) => {
  const [summary, setSummary] = useState(() => slot.lesson_log_summary || '')
  const [notes, setNotes] = useState(() => slot.lesson_log_notes || '')
  const [errorMessage, setErrorMessage] = useState('')
  const [showOccurrenceConfirm, setShowOccurrenceConfirm] = useState(false)
  const [showRemoveConfirm, setShowRemoveConfirm] = useState(false)
  const [removePending, setRemovePending] = useState(false)
  const [defaultReferenceDate] = useState(() => Date.now())

  const titleId = useId()
  const upsertLogMutation = useUpsertLessonLog()
  const isSaving = upsertLogMutation.isPending
  const attemptScope = useAttemptScope()
  const isTutorial = Array.isArray(allowedActions)

  const jointClasses = useMemo(() => {
    if (Array.isArray(slot?.class_infos) && slot.class_infos.length > 0) {
      return slot.class_infos.map((item) => ({
        id: item.class_id ?? item.id,
        name: item.class_name ?? item.name,
        status: item.lesson_log_status ?? item.status,
      }))
    }
    if (Array.isArray(slot?.joint_classes) && slot.joint_classes.length > 0) {
      const list = []
      if (slot.class_info) list.push({ id: slot.class_info.id, name: slot.class_info.name })
      for (const item of slot.joint_classes) list.push({ id: item.id, name: item.name })
      return list
    }
    return []
  }, [slot])
  const isJointLesson = jointClasses.length > 1
  const [absentClassIds, setAbsentClassIds] = useState(() => (
    jointClasses.filter((item) => item.status === 'OCCURRENCE').map((item) => item.id)
  ))

  const handlePresentToggle = (classId) => {
    setAbsentClassIds((previous) => {
      const next = previous.includes(classId)
        ? previous.filter((id) => id !== classId)
        : [...previous, classId]
      if (next.length >= jointClasses.length) return previous
      return next
    })
  }

  const MAX_SUMMARY_LENGTH = 2000
  const MAX_NOTES_LENGTH = 1000

  const handleSubmit = async (status) => {
    if (!canCreateOccurrence || (isTutorial && status !== 'OCCURRENCE')) return
    const attempt = attemptScope.capture()
    setErrorMessage('')
    const payload = { status, summary, notes }
    if (isJointLesson && status !== 'OCCURRENCE') {
      payload.absent_class_ids = absentClassIds
    }
    try {
      await upsertLogMutation.mutateAsync({
        operationalBlockId: slot.operational_block_id,
        schedulerLessonId: slot.scheduler_lesson_id,
        payload,
      })
      if (!attemptScope.isCurrent(attempt)) return
      onClose()
      toast.success(status === 'COMPLETED' && !isAdmin && lessonApprovalEnabled ? 'Aula enviada para aprovação.' : 'Registo guardado.')
    } catch (err) {
      if (!attemptScope.isCurrent(attempt)) return
      const message = getApiErrorMessage(err, 'Não foi possível guardar o registo. Tente novamente.')
      if (isApiErrorTransient(err)) toast.error(message)
      else setErrorMessage(message)
    }
  }

  if (!slot) return null

  const currentStatus = slot.lesson_log_status || 'PENDING'
  const isCompleted = currentStatus === 'COMPLETED'
  const isPending = currentStatus === 'PENDING'
  const isSubmitted = currentStatus === 'SUBMITTED'
  const isRejected = currentStatus === 'REJECTED'
  const isLessonLogOpen = isPending || isSubmitted || isRejected

  const hasActiveOccurrence = Boolean(slot.occurrence_id) && slot.occurrence_status !== 'REVOKED'
  const isOperationalBlock = slot.block_source === 'operational' || Boolean(slot.operational_block_id)
  const occurrenceDecided = Boolean(slot.occurrence_decided_at)
  const hasOccurrence = hasActiveOccurrence || currentStatus === 'OCCURRENCE'

  let isFuture = false
  if (slot.ends_at) {
    isFuture = new Date(slot.ends_at) > new Date(referenceDate || defaultReferenceDate)
  } else if (slot.date && slot.timeslot?.end_time) {
    const endDateTime = new Date(`${slot.date}T${slot.timeslot.end_time}`)
    isFuture = endDateTime > new Date(referenceDate || defaultReferenceDate)
  } else {
    isFuture = !slot.is_past
  }

  const canCreateOccurrence = !readOnly && (!isTutorial || allowedActions.includes('CREATE_OCCURRENCE'))
  const canEditApprovedLog = !readOnly && (!isTutorial || allowedActions.includes('UPDATE_LESSON_LOG'))
  // Teachers change a lesson only while it is not approved; administrators can also correct an approved one.
  const canCorrectApprovedLog = lessonLogsEnabled && isCompleted && isAdmin && canEditApprovedLog
  const canEditForm = lessonLogsEnabled && (canCorrectApprovedLog || (isLessonLogOpen && canCreateOccurrence))
  const canResubmitLesson = lessonLogsEnabled && isSubmitted && !isAdmin && canCreateOccurrence
  const canMarkLessonGiven = lessonLogsEnabled && !isTutorial && isLessonLogOpen && canCreateOccurrence && (isAdmin || !isSubmitted)

  // A lesson the timetable counted by itself can still turn out to be an absence (F1-R09).
  const canReportCountedLesson = isCompleted && slot.counted_automatically === true && slot.can_create_occurrence === true
  const canReportAbsence = (isLessonLogOpen || canReportCountedLesson) && canCreateOccurrence && !isOperationalBlock
  const showLogForm = lessonLogsEnabled || Boolean(slot.lesson_log_summary || slot.lesson_log_notes)
  const now = new Date(referenceDate || defaultReferenceDate)
  const canEditPublishedLesson = isAdmin
    && Boolean(slot.scheduler_lesson_id)
    && slot.block_source !== 'operational'
    && Boolean(slot.starts_at)
    && new Date(slot.starts_at) > now
    && currentStatus === 'PENDING'
    && !slot.occurrence_id
  const canMoveLesson = Boolean(onMove) && canEditPublishedLesson
  const canRemoveLesson = Boolean(onRemove) && canEditPublishedLesson
  const isBusy = isSaving || removePending
  const jointNames = jointClasses.map((item) => item.name).filter(Boolean).join(', ')

  const handleRemove = async () => {
    if (!canRemoveLesson || removePending) return
    setErrorMessage('')
    setRemovePending(true)
    try {
      const result = await onRemove(slot)
      const shortDay = Array.isArray(result?.notices) && result.notices.includes('SHORT_DAY')
      toast.success(
        `Aula removida. As horas ficaram por colocar.${shortDay ? ' O dia da turma fica curto.' : ''}`,
      )
      setShowRemoveConfirm(false)
      onClose()
    } catch (err) {
      setShowRemoveConfirm(false)
      setErrorMessage(lessonEditErrorMessage(err, 'Não foi possível remover a aula.', 'remove'))
    } finally {
      setRemovePending(false)
    }
  }

  const statusInfo = getLessonLogStatus(currentStatus)

  return (
    <CModal
      key={isSaving ? 'saving' : 'idle'}
      visible
      onClose={() => { if (!isBusy) onClose() }}
      alignment="center"
      scrollable
      backdrop={isBusy ? 'static' : true}
      keyboard={!isBusy}
      aria-labelledby={titleId}
      data-tutorial-target="lesson-log-modal"
    >
      <CModalHeader closeButton={!isBusy}>
        <CModalTitle id={titleId}>
          Registo de Aula
          {!isPending && (
            <CBadge color={statusInfo.badge} className="ms-2 align-middle">
              {statusInfo.label}
            </CBadge>
          )}
        </CModalTitle>
      </CModalHeader>

      <CModalBody>
        {/* Slot metadata */}
        <div className="mb-3 rounded px-3 py-2 small lesson-log-meta">
          <div><strong>Data:</strong> {formatDateLong(slot.date)}</div>
          <div><strong>Horário:</strong> {slot.timeslot ? `${slot.timeslot.start_time} – ${slot.timeslot.end_time}` : '—'}</div>
          <div><strong>Disciplina:</strong> {slot.subject?.name ?? '—'}</div>
          <div><strong>Turma:</strong> {slot.class_info?.name ?? '—'}</div>
          {isAdmin && <div><strong>Docente:</strong> {slot.teacher?.name ?? '—'}</div>}
          {slot.room && <div><strong>Sala:</strong> {slot.room?.name}</div>}
        </div>

        {/* Single permission-aware occurrence warning */}
        {hasOccurrence && (
          <div className="mb-3">
            <FeedbackBanner tone={occurrenceDecided ? 'info' : 'warning'}>
              {isAdmin ? (
                <>
                  Esta aula tem uma ocorrência. Consulte ou reverta em Faltas e Ocorrências.{' '}
                  {hasActiveOccurrence && (
                    <Link to={`/absences?occurrence_id=${slot.occurrence_id}`}>Abrir ocorrência</Link>
                  )}
                </>
              ) : (
                'Esta aula tem uma ocorrência. A Direção gere a decisão e a reversão.'
              )}
            </FeedbackBanner>
          </div>
        )}

        {errorMessage && (
          <div className="mb-3"><FeedbackBanner tone="danger">{errorMessage}</FeedbackBanner></div>
        )}

        {!lessonLogsEnabled && canReportAbsence && (
          <div className="mb-3">
            <FeedbackBanner tone="info">Os sumários estão desligados nesta escola. Só pode comunicar uma falta.</FeedbackBanner>
          </div>
        )}

        {lessonLogsEnabled && isFuture && isPending && (
          <div className="mb-3">
            <FeedbackBanner tone="info">
              Só pode concluir esta aula depois do seu término. Pode preencher o sumário e criar ocorrência antecipadamente.
            </FeedbackBanner>
          </div>
        )}

        {isSubmitted && !isAdmin && (
          <div className="mb-3">
            <FeedbackBanner tone="info">A aguardar aprovação do administrador.</FeedbackBanner>
          </div>
        )}

        {isRejected && (
          <div className="mb-3">
            <FeedbackBanner tone="warning">
              Rejeitada pelo administrador{slot.rejection_reason ? `: ${slot.rejection_reason}` : '.'}
            </FeedbackBanner>
          </div>
        )}

        {isCompleted && slot.counted_automatically && (
          <div className="mb-3">
            <FeedbackBanner tone="info"><strong>Contada automaticamente</strong>. Nenhum professor registou esta aula.</FeedbackBanner>
          </div>
        )}

        {isCompleted && !isAdmin && !slot.counted_automatically && (
          <div className="mb-3">
            <FeedbackBanner tone="success">{lessonApprovalEnabled ? 'Aula aprovada.' : 'Aula registada.'}</FeedbackBanner>
          </div>
        )}

        {canCorrectApprovedLog && !slot.counted_automatically && (
          <div className="mb-3">
            <FeedbackBanner tone="success">Aula registada. Pode editar o sumário e notas.</FeedbackBanner>
          </div>
        )}

        {/* Turmas presentes numa aula conjunta */}
        {lessonLogsEnabled && isJointLesson && (
          <fieldset className="mb-3">
            <legend className="h6">Turmas presentes</legend>
            {jointClasses.map((item) => {
              const present = !absentClassIds.includes(item.id)
              return (
                <div key={item.id}>
                  <CFormCheck
                    id={`joint-present-${item.id}`}
                    label={item.name}
                    checked={present}
                    disabled={!canEditForm}
                    onChange={() => handlePresentToggle(item.id)}
                  />
                  {!present && (
                    <div className="text-muted small ms-4">
                      A turma fica com uma ocorrência pendente. A direção decide a falta.
                    </div>
                  )}
                </div>
              )
            })}
          </fieldset>
        )}

        {/* Lesson log form */}
        {showLogForm && <>
        <div className="mb-3">
          <label htmlFor="lessonSummary" className="form-label fw-semibold">Sumário</label>
          <CFormTextarea
            id="lessonSummary"
            rows={3}
            placeholder="Sumário descritivo da aula…"
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            disabled={!canEditForm}
            maxLength={MAX_SUMMARY_LENGTH}
            aria-describedby="lesson-log-privacy-note"
          />
          <div className="text-muted text-end small mt-1">
            {summary.length}/{MAX_SUMMARY_LENGTH}
          </div>
        </div>
        <div className="mb-3">
          <label htmlFor="lessonNotes" className="form-label fw-semibold">Notas opcionais</label>
          <CFormTextarea
            id="lessonNotes"
            rows={2}
            placeholder="Anotações para uso interno ou partilha com direção…"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            disabled={!canEditForm}
            maxLength={MAX_NOTES_LENGTH}
            aria-describedby="lesson-log-privacy-note"
          />
          <div className="text-muted text-end small mt-1">
            {notes.length}/{MAX_NOTES_LENGTH}
          </div>
        </div>
        <p id="lesson-log-privacy-note" className="form-text mb-0">
          Não inclua nomes de alunos, dados de saúde, necessidades educativas ou outros dados sensíveis. Registe apenas informação operacional necessária.
        </p>
        </>}
      </CModalBody>

      {showOccurrenceConfirm && (
        <div className="mx-3 mb-0">
          <FeedbackBanner
            tone="warning"
            action={(
              <div className="d-flex gap-2">
                <CButton color="secondary" variant="outline" size="sm" onClick={() => setShowOccurrenceConfirm(false)} disabled={isBusy}>
                  Cancelar
                </CButton>
                <CButton
                  color="danger" size="sm"
                  onClick={() => { setShowOccurrenceConfirm(false); void handleSubmit('OCCURRENCE') }}
                  disabled={isBusy}
                >
                  {isSaving && <CSpinner size="sm" className="me-1" />}
                  Sim, criar ocorrência
                </CButton>
              </div>
            )}
          >
            <strong>Criar ocorrência?</strong>{' '}
            Esta ação irá gerar uma ocorrência que requer intervenção administrativa. Tem a certeza?
          </FeedbackBanner>
        </div>
      )}

      {showRemoveConfirm && canRemoveLesson && (
        <div className="mx-3 mb-0">
          <FeedbackBanner
            tone="warning"
            action={(
              <div className="d-flex gap-2 flex-wrap">
                <CButton
                  color="secondary"
                  variant="outline"
                  size="sm"
                  onClick={() => setShowRemoveConfirm(false)}
                  disabled={removePending}
                >
                  Cancelar
                </CButton>
                <CButton
                  color="danger"
                  size="sm"
                  onClick={() => { void handleRemove() }}
                  disabled={removePending}
                >
                  {removePending && <CSpinner size="sm" className="me-1" />}
                  Remover aula
                </CButton>
              </div>
            )}
          >
            <strong>Remover esta aula?</strong>{' '}
            As horas voltam a ficar por colocar e a próxima geração dá-lhes lugar.
            {isJointLesson && jointNames ? ` Sai do horário de todas as turmas: ${jointNames}.` : ''}
          </FeedbackBanner>
        </div>
      )}

      <CModalFooter className="lesson-log-modal__footer">
        <div className="d-flex gap-2 flex-wrap">
          <CButton color="secondary" variant="outline" onClick={onClose} disabled={isBusy}>
            Cancelar
          </CButton>
          {canMoveLesson && (
            <CButton
              color="secondary"
              variant="outline"
              onClick={() => { onClose(); onMove(slot) }}
              disabled={isBusy}
            >
              Mover aula
            </CButton>
          )}
          {canRemoveLesson && !showRemoveConfirm && (
            <CButton
              color="danger"
              variant="outline"
              onClick={() => { setErrorMessage(''); setShowRemoveConfirm(true) }}
              disabled={isBusy}
            >
              Remover aula
            </CButton>
          )}
        </div>

        <div className="d-flex gap-2">
          {isSaving && <CSpinner size="sm" className="align-self-center" />}

          {(isLessonLogOpen || canReportCountedLesson) && canCreateOccurrence && (
            <CButton
              color="danger"
              variant="outline"
              onClick={() => setShowOccurrenceConfirm(true)}
              disabled={isOperationalBlock || isBusy}
              title="Criar ocorrência para este bloco"
            >
              <CIcon icon={cilXCircle} className="me-1" />
              Criar ocorrência
            </CButton>
          )}

          {canMarkLessonGiven && (
            <CButton
              color="primary"
              onClick={() => handleSubmit('COMPLETED')}
              disabled={isFuture || isBusy}
              title="Marcar aula como dada"
            >
              <CIcon icon={cilCheckCircle} className="me-1" />
              Aula dada
            </CButton>
          )}

          {(canCorrectApprovedLog || canResubmitLesson) && (
            <CButton
              color="primary"
              onClick={() => handleSubmit('COMPLETED')}
              disabled={isBusy}
              title="Guardar alterações ao sumário e notas"
            >
              <CIcon icon={cilSave} className="me-1" />
              Guardar alterações
            </CButton>
          )}
        </div>
      </CModalFooter>
    </CModal>
  )
}

export default LessonLogModal
