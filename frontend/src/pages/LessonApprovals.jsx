import { useId, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import {
  CBadge, CButton, CCard, CCardBody, CCol, CFormInput, CFormTextarea, CModal, CModalBody,
  CModalFooter, CModalHeader, CModalTitle, CRow, CSpinner,
  CTable, CTableBody, CTableDataCell, CTableHead, CTableHeaderCell, CTableRow,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilCheckCircle, cilPeople, cilXCircle } from '@coreui/icons'
import PageHeader from '../components/PageHeader'
import FeedbackBanner from '../components/FeedbackBanner'
import ConfirmationModal from '../components/ConfirmationModal'
import StatePanel from '../components/StatePanel'
import { useCurrentMember } from '../features/members/data'
import { useDecideLessonApprovals, useLessonApprovals } from '../features/operations/data'
import {
  buildLessonDecisionPayload,
  groupPendingLessonsByTeacher,
  hasRejectionReason,
  lessonSwitchesOf,
} from '../features/operations/lessonApprovals'
import { formatDate } from '../utils/formatUtils'
import { getApiErrorMessage } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { useMediaQuery } from '../hooks/useMediaQuery'

const EMPTY_LIST = []
const REJECTION_REASON_MAX_LENGTH = 500
const LIST_FAILURE_MESSAGE = 'Não foi possível carregar as aulas a aguardar aprovação.'
const DECISION_FAILURE_MESSAGE = 'Não foi possível registar a decisão. Tente novamente.'
const LESSON_LIST_LABEL = 'Aulas a aguardar aprovação'
// Below this width the lessons stack as blocks; the table would need sideways scrolling.
const TABLE_MEDIA_QUERY = '(min-width: 768px)'

function lessonCountLabel(count) {
  return `${count} ${count === 1 ? 'aula' : 'aulas'}`
}

function lessonDateTimeLabel(item) {
  return `${formatDate(item.date)} ${item.start_time}`
}

const DecisionButtons = ({ item, disabled, onReject, onApprove }) => (
  <div className="d-flex flex-wrap justify-content-end gap-2">
    <CButton
      color="secondary" variant="outline" size="sm"
      disabled={disabled}
      aria-label={`Rejeitar aula de ${lessonDateTimeLabel(item)}`}
      onClick={() => onReject(item)}
    >
      Rejeitar
    </CButton>
    <CButton
      color="primary" size="sm"
      disabled={disabled}
      aria-label={`Aprovar aula de ${lessonDateTimeLabel(item)}`}
      onClick={() => onApprove(item)}
    >
      Aprovar
    </CButton>
  </div>
)

/**
 * Administrator view of the lessons that teachers sent for approval.
 * Read-only views (tutorial steps) pass readOnly or allowedActions and get no decision actions.
 */
const LessonApprovals = ({ readOnly = false, allowedActions } = {}) => {
  const { data: pendingLessons = EMPTY_LIST, isLoading, isError, error: listError } = useLessonApprovals()
  const decideMutation = useDecideLessonApprovals()
  const attemptScope = useAttemptScope()
  const rejectionTitleId = useId()
  const [teacherSearch, setTeacherSearch] = useState('')
  const [selectedTeacherId, setSelectedTeacherId] = useState(null)
  const [showApproveAll, setShowApproveAll] = useState(false)
  const [rejection, setRejection] = useState(null)
  const [rejectionReason, setRejectionReason] = useState('')
  const [decisionError, setDecisionError] = useState('')

  const canDecide = !readOnly && !Array.isArray(allowedActions)
  const { lessonApprovalEnabled } = lessonSwitchesOf(useCurrentMember().data)
  const isDeciding = decideMutation.isPending
  const showsTable = useMediaQuery(TABLE_MEDIA_QUERY)

  const teachers = useMemo(() => groupPendingLessonsByTeacher(pendingLessons), [pendingLessons])
  const visibleTeachers = useMemo(() => {
    const query = teacherSearch.trim().toLocaleLowerCase('pt-PT')
    return teachers.filter((teacher) => teacher.teacherName.toLocaleLowerCase('pt-PT').includes(query))
  }, [teachers, teacherSearch])
  const selectedTeacher = visibleTeachers.find((teacher) => teacher.teacherId === selectedTeacherId)
    ?? visibleTeachers[0]
    ?? null

  const runDecision = async ({ decision, items, reason }) => {
    setDecisionError('')
    const attempt = attemptScope.capture()
    try {
      await decideMutation.mutateAsync(buildLessonDecisionPayload({ decision, items, reason }))
      if (!attemptScope.isCurrent(attempt)) return false
      const single = items.length === 1
      toast.success(decision === 'APPROVE'
        ? (single ? 'Aula aprovada.' : 'Aulas aprovadas.')
        : (single ? 'Aula rejeitada.' : 'Aulas rejeitadas.'))
      return true
    } catch (err) {
      if (attemptScope.isCurrent(attempt)) setDecisionError(getApiErrorMessage(err, DECISION_FAILURE_MESSAGE))
      return false
    }
  }

  const closeRejection = () => {
    setRejection(null)
    setRejectionReason('')
  }

  const handleRejectionConfirm = async () => {
    const succeeded = await runDecision({ decision: 'REJECT', items: rejection.items, reason: rejectionReason })
    if (succeeded) closeRejection()
  }

  const handleApproveAllConfirm = async () => {
    await runDecision({ decision: 'APPROVE', items: selectedTeacher.items })
    setShowApproveAll(false)
  }

  const rejectionCount = rejection?.items.length ?? 0
  const renderDecisions = (item) => (
    <DecisionButtons
      item={item}
      disabled={isDeciding}
      onReject={(lesson) => setRejection({ items: [lesson] })}
      onApprove={(lesson) => runDecision({ decision: 'APPROVE', items: [lesson] })}
    />
  )

  if (canDecide && !lessonApprovalEnabled) {
    return (
      <div>
        <PageHeader title="Aprovação de aulas" />
        <FeedbackBanner tone="info">
          A aprovação de aulas está desativada nesta escola.{' '}
          <Link to="/config">Abrir a configuração</Link>
        </FeedbackBanner>
      </div>
    )
  }

  return (
    <div data-tutorial-target="lesson-approvals-workspace">
      <PageHeader title="Aprovação de aulas" />

      {isError && (
        <div className="mb-4"><FeedbackBanner tone="danger">{getApiErrorMessage(listError, LIST_FAILURE_MESSAGE)}</FeedbackBanner></div>
      )}

      {decisionError && rejection === null && (
        <div className="mb-4"><FeedbackBanner tone="danger">{decisionError}</FeedbackBanner></div>
      )}

      {!isLoading && !isError && teachers.length === 0 ? (
        <StatePanel state="empty" compact title="Não há aulas a aguardar aprovação." />
      ) : (
        <CRow className="g-4">
          <CCol lg={4} xl={3}>
            <CCard className="h-100">
              <CCardBody className="p-3">
                <div className="d-flex align-items-center gap-2 mb-3">
                  <CIcon icon={cilPeople} className="text-primary" />
                  <span className="fw-semibold">Professores</span>
                  <CBadge color="light" className="ms-auto text-dark">{visibleTeachers.length}</CBadge>
                </div>

                <label htmlFor="lesson-approval-teacher-search" className="form-label">Pesquisar professor</label>
                <CFormInput
                  id="lesson-approval-teacher-search"
                  type="search"
                  value={teacherSearch}
                  onChange={(event) => setTeacherSearch(event.target.value)}
                  className="mb-3"
                />

                {isLoading && (
                  <StatePanel state="loading" compact title="A carregar aulas…" />
                )}
                {!isLoading && visibleTeachers.length === 0 && (
                  <FeedbackBanner tone="info">Nenhum professor encontrado.</FeedbackBanner>
                )}

                <div>
                  {visibleTeachers.map((teacher) => (
                    <button
                      key={teacher.teacherId}
                      type="button"
                      onClick={() => setSelectedTeacherId(teacher.teacherId)}
                      className="teacher-list-row"
                      aria-pressed={teacher.teacherId === selectedTeacher?.teacherId}
                    >
                      <div className="d-flex justify-content-between align-items-center">
                        <span className="fw-semibold">{teacher.teacherName}</span>
                        <CBadge color="warning">{teacher.count}</CBadge>
                      </div>
                    </button>
                  ))}
                </div>
              </CCardBody>
            </CCard>
          </CCol>

          <CCol lg={8} xl={9}>
            <CCard className="h-100">
              <CCardBody className="p-3">
                {selectedTeacher ? (
                  <>
                    <div className="d-flex justify-content-between align-items-start flex-wrap gap-3 mb-3">
                      <div>
                        <h2 className="h4 mb-1 fw-bold">{selectedTeacher.teacherName}</h2>
                        <div className="text-muted small">{lessonCountLabel(selectedTeacher.count)} a aguardar aprovação</div>
                      </div>

                      {canDecide && (
                        <div className="d-flex gap-2">
                          <CButton
                            color="secondary" variant="outline" size="sm"
                            disabled={isDeciding}
                            onClick={() => setRejection({ items: selectedTeacher.items })}
                          >
                            <CIcon icon={cilXCircle} className="me-1" />
                            Rejeitar todas
                          </CButton>
                          <CButton color="primary" size="sm" disabled={isDeciding} onClick={() => setShowApproveAll(true)}>
                            <CIcon icon={cilCheckCircle} className="me-1" />
                            Aprovar todas
                          </CButton>
                        </div>
                      )}
                    </div>

                    {showsTable ? (
                      <CTable small responsive className="zen-table align-middle mb-0" aria-label={LESSON_LIST_LABEL}>
                        <CTableHead>
                          <CTableRow>
                            <CTableHeaderCell scope="col">Data</CTableHeaderCell>
                            <CTableHeaderCell scope="col">Hora</CTableHeaderCell>
                            <CTableHeaderCell scope="col">Turma(s)</CTableHeaderCell>
                            <CTableHeaderCell scope="col">Disciplina</CTableHeaderCell>
                            <CTableHeaderCell scope="col">Sumário</CTableHeaderCell>
                            {canDecide && <CTableHeaderCell scope="col"><span className="visually-hidden">Decisão</span></CTableHeaderCell>}
                          </CTableRow>
                        </CTableHead>
                        <CTableBody>
                          {selectedTeacher.items.map((item) => (
                            <CTableRow key={`${item.kind}:${item.id}`}>
                              <CTableDataCell>{formatDate(item.date)}</CTableDataCell>
                              <CTableDataCell className="text-nowrap">{item.start_time} – {item.end_time}</CTableDataCell>
                              <CTableDataCell>{(item.class_names ?? []).join(', ')}</CTableDataCell>
                              <CTableDataCell>{item.subject_name}</CTableDataCell>
                              <CTableDataCell style={{ whiteSpace: 'pre-wrap' }}>{item.summary || '—'}</CTableDataCell>
                              {canDecide && <CTableDataCell>{renderDecisions(item)}</CTableDataCell>}
                            </CTableRow>
                          ))}
                        </CTableBody>
                      </CTable>
                    ) : (
                      <ul className="list-unstyled mb-0" role="list" aria-label={LESSON_LIST_LABEL}>
                        {selectedTeacher.items.map((item) => (
                          <li key={`${item.kind}:${item.id}`} className="border rounded p-3 mb-2">
                            <div className="d-flex justify-content-between flex-wrap gap-1">
                              <span className="fw-semibold">{formatDate(item.date)}</span>
                              <span className="text-nowrap">{item.start_time} – {item.end_time}</span>
                            </div>
                            <div className="text-muted small">{item.subject_name} · {(item.class_names ?? []).join(', ')}</div>
                            <p className="mt-2 mb-0" style={{ whiteSpace: 'pre-wrap' }}>{item.summary || '—'}</p>
                            {canDecide && <div className="mt-2">{renderDecisions(item)}</div>}
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                ) : (
                  <StatePanel
                    state="empty"
                    compact
                    title="Selecione um professor da lista para ver as aulas a aguardar aprovação."
                  />
                )}
              </CCardBody>
            </CCard>
          </CCol>
        </CRow>
      )}

      <ConfirmationModal
        visible={showApproveAll}
        onClose={() => { if (!isDeciding) setShowApproveAll(false) }}
        onConfirm={handleApproveAllConfirm}
        title="Aprovar todas as aulas"
        message={`Aprovar as ${lessonCountLabel(selectedTeacher?.count ?? 0)} de ${selectedTeacher?.teacherName ?? ''}? Ficam aprovadas e passam a contar para o progresso e para as horas.`}
        confirmText="Aprovar todas"
        pendingText="A aprovar…"
        isLoading={isDeciding}
        variant="primary"
      />

      <CModal
        key={isDeciding ? 'saving' : 'idle'}
        visible={rejection !== null}
        onClose={() => { if (!isDeciding) closeRejection() }}
        alignment="center"
        scrollable
        backdrop={isDeciding ? 'static' : true}
        keyboard={!isDeciding}
        aria-labelledby={rejectionTitleId}
      >
        <CModalHeader closeButton={!isDeciding}>
          <CModalTitle id={rejectionTitleId}>{rejectionCount === 1 ? 'Rejeitar aula' : `Rejeitar ${lessonCountLabel(rejectionCount)}`}</CModalTitle>
        </CModalHeader>
        <CModalBody>
          {decisionError && (
            <div className="mb-3"><FeedbackBanner tone="danger">{decisionError}</FeedbackBanner></div>
          )}
          <p className="small text-muted">
            O professor vê o motivo e pode corrigir a aula e enviá-la de novo.
          </p>
          <label htmlFor="lesson-rejection-reason" className="form-label fw-semibold">Motivo da rejeição</label>
          <CFormTextarea
            id="lesson-rejection-reason"
            rows={3}
            maxLength={REJECTION_REASON_MAX_LENGTH}
            value={rejectionReason}
            onChange={(event) => setRejectionReason(event.target.value)}
            disabled={isDeciding}
          />
          <div className="text-muted text-end small mt-1">{rejectionReason.length}/{REJECTION_REASON_MAX_LENGTH}</div>
        </CModalBody>
        <CModalFooter>
          <CButton color="secondary" variant="outline" onClick={closeRejection} disabled={isDeciding}>
            Cancelar
          </CButton>
          <CButton
            color="danger"
            onClick={handleRejectionConfirm}
            disabled={!hasRejectionReason(rejectionReason) || isDeciding}
          >
            {isDeciding && <CSpinner size="sm" className="me-1" />}
            Confirmar rejeição
          </CButton>
        </CModalFooter>
      </CModal>
    </div>
  )
}

export default LessonApprovals
