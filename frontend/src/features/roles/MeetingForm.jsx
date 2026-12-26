import { useId, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import {
  CButton,
  CCol,
  CFormCheck,
  CFormInput,
  CFormSelect,
  CModal,
  CModalBody,
  CModalFooter,
  CModalHeader,
  CModalTitle,
  CRow,
  CSpinner,
  CTable,
  CTableBody,
  CTableDataCell,
  CTableHead,
  CTableHeaderCell,
  CTableRow,
} from '@coreui/react'
import PortugueseDateInput from '../../components/PortugueseDateInput'
import { TimeField } from '../../components/TimeField'
import FeedbackBanner from '../../components/FeedbackBanner'
import { TXT } from '../../utils/terminology'
import { formatDate, formatTimeRange } from '../../utils/formatUtils'
import { formatTimeOfDay, normalizeTimeOfDay } from '../../utils/timeOfDay'
import { getApiErrorCode } from '../../utils/apiErrors'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import {
  useCreateMeeting,
  usePreviewMeetingChange,
  useUpdateMeeting,
} from './data'
import { getMeetingErrorMessage } from './errors'

const PARTICIPANT_OPTIONS = [
  { value: 'LISTED', label: 'Um grupo' },
  { value: 'ALL', label: 'Todos' },
  { value: 'ALL_EXCEPT', label: 'Todos menos alguns' },
]

const emptyForm = () => ({
  title: '',
  date: '',
  startTime: '',
  endTime: '',
  buildingId: '',
  roleTypeId: '',
  participantMode: 'LISTED',
  teacherIds: [],
})

const formFromMeeting = (meeting) => {
  if (!meeting) return emptyForm()
  return {
    title: meeting.title ?? '',
    date: meeting.date ?? '',
    startTime: formatTimeOfDay(meeting.start_time ?? ''),
    endTime: formatTimeOfDay(meeting.end_time ?? ''),
    buildingId: meeting.building_id ? String(meeting.building_id) : '',
    roleTypeId: meeting.role_type_id ? String(meeting.role_type_id) : '',
    participantMode: meeting.participant_mode ?? 'LISTED',
    teacherIds: [...(meeting.teacher_ids ?? [])],
  }
}

function validateMeetingForm(form) {
  if (!form.title.trim()) return 'Indique o título da reunião.'
  if (!form.date) return 'Indique a data da reunião.'
  const start = normalizeTimeOfDay(form.startTime)
  const end = normalizeTimeOfDay(form.endTime)
  if (!start) return 'Indique a hora de início.'
  if (!end) return 'Indique a hora de fim.'
  if (start >= end) return 'A hora de fim tem de ser depois da hora de início.'
  return ''
}

function meetingPayload(form) {
  return {
    title: form.title.trim(),
    date: form.date,
    start_time: normalizeTimeOfDay(form.startTime),
    end_time: normalizeTimeOfDay(form.endTime),
    building_id: form.buildingId ? Number(form.buildingId) : null,
    role_type_id: form.roleTypeId ? Number(form.roleTypeId) : null,
    participant_mode: form.participantMode,
    teacher_ids: form.participantMode === 'ALL' ? [] : form.teacherIds,
  }
}

/**
 * Formulário de reunião (criar e editar). Guardar pede sempre a pré-visualização
 * das aulas publicadas afetadas; quando existem, mostra-as e só escreve depois
 * da confirmação com a impressão digital devolvida pelo servidor.
 */
export default function MeetingForm({
  meeting = null,
  roleTypes = [],
  buildings = [],
  teachers = [],
  onSaved,
  onCancel,
}) {
  const formId = useId()
  const createMutation = useCreateMeeting()
  const updateMutation = useUpdateMeeting()
  const previewMutation = usePreviewMeetingChange()
  const attemptScope = useAttemptScope()
  const busyRef = useRef(false)

  const [form, setForm] = useState(() => formFromMeeting(meeting))
  const [formError, setFormError] = useState('')
  const [previewState, setPreviewState] = useState(null)
  const [pendingPayload, setPendingPayload] = useState(null)
  const [staleNotice, setStaleNotice] = useState('')

  const isBusy = previewMutation.isPending || createMutation.isPending || updateMutation.isPending
  const showBuilding = buildings.length >= 2
  const showTeacherPicker = form.participantMode !== 'ALL'

  const updateField = (field, value) => {
    setFormError('')
    setForm((current) => ({ ...current, [field]: value }))
  }

  const toggleTeacher = (teacherId) => {
    setForm((current) => ({
      ...current,
      teacherIds: current.teacherIds.includes(teacherId)
        ? current.teacherIds.filter((id) => id !== teacherId)
        : [...current.teacherIds, teacherId],
    }))
  }

  const submitWrite = (payload, fingerprint) => {
    if (busyRef.current) return
    busyRef.current = true
    setFormError('')
    const body = { ...payload, confirmation_fingerprint: fingerprint ?? null }
    const attempt = attemptScope.capture()
    const callbacks = {
      onSuccess: () => {
        busyRef.current = false
        if (!attemptScope.isCurrent(attempt)) return
        setPreviewState(null)
        setStaleNotice('')
        setPendingPayload(null)
        toast.success(meeting ? 'Reunião atualizada.' : 'Reunião criada.')
        if (!meeting) {
          setForm(emptyForm())
          setFormError('')
        }
        onSaved?.()
      },
      onError: (error) => {
        busyRef.current = false
        if (!attemptScope.isCurrent(attempt)) return
        const code = getApiErrorCode(error)
        if (code === 'MEETING_STALE' || code === 'MEETING_CONFIRMATION_REQUIRED') {
          setPreviewState(null)
          setStaleNotice('As aulas afetadas mudaram. Confirme a nova pré-visualização.')
          previewPayload(payload, { askAgain: true })
          return
        }
        setPreviewState(null)
        setFormError(getMeetingErrorMessage(error, 'Não foi possível guardar a reunião.'))
      },
    }
    if (meeting) updateMutation.mutate({ id: meeting.id, ...body }, callbacks)
    else createMutation.mutate(body, callbacks)
  }

  function previewPayload(payload, { askAgain = false } = {}) {
    if (busyRef.current) return
    busyRef.current = true
    setFormError('')
    previewMutation.reset()
    const attempt = attemptScope.capture()
    previewMutation.mutate(
      {
        operation: meeting ? 'update' : 'create',
        meeting_id: meeting?.id ?? null,
        ...payload,
      },
      {
        onSuccess: (data) => {
          busyRef.current = false
          if (!attemptScope.isCurrent(attempt)) return
          setPendingPayload(payload)
          if (
            data.requires_confirmation
            || askAgain
            || data.affected_group_lessons?.length > 0
          ) {
            setPreviewState(data)
          } else {
            setPreviewState(null)
            submitWrite(payload, data.confirmation_fingerprint ?? null)
          }
        },
        onError: (error) => {
          busyRef.current = false
          if (!attemptScope.isCurrent(attempt)) return
          setFormError(getMeetingErrorMessage(error, 'Não foi possível pré-visualizar a reunião.'))
        },
      },
    )
  }

  const handleSubmit = (event) => {
    event.preventDefault()
    if (busyRef.current || isBusy) return
    const validation = validateMeetingForm(form)
    if (validation) {
      setFormError(validation)
      return
    }
    setStaleNotice('')
    previewPayload(meetingPayload(form))
  }

  const confirmWrite = () => {
    if (busyRef.current || isBusy || !previewState || !pendingPayload) return
    submitWrite(pendingPayload, previewState.confirmation_fingerprint ?? null)
  }

  const closePreview = () => {
    if (busyRef.current || isBusy) return
    setPreviewState(null)
    setStaleNotice('')
    setPendingPayload(null)
  }

  const cancelForm = () => {
    if (isBusy) return
    setFormError('')
    setStaleNotice('')
    onCancel?.()
  }

  const title = meeting ? 'Editar reunião' : 'Nova reunião'

  return (
    <>
      <section className="mb-4" aria-label={title}>
        <h3 className="h6 fw-bold py-2 mb-2">{title}</h3>
        <form onSubmit={handleSubmit}>
          <CRow className="g-3">
            <CCol md={4}>
              <CFormInput
                id={`meeting-title-${formId}`}
                label="Título"
                value={form.title}
                maxLength={150}
                disabled={isBusy}
                onChange={(event) => updateField('title', event.target.value)}
              />
            </CCol>
            <CCol md={2}>
              <label htmlFor={`meeting-date-${formId}`} className="form-label">Data</label>
              <PortugueseDateInput
                id={`meeting-date-${formId}`}
                value={form.date}
                disabled={isBusy}
                onChange={(value) => updateField('date', value)}
              />
            </CCol>
            <CCol md={2}>
              <TimeField
                id={`meeting-start-${formId}`}
                label="Hora de início"
                value={form.startTime}
                disabled={isBusy}
                onChange={(value) => updateField('startTime', value)}
              />
            </CCol>
            <CCol md={2}>
              <TimeField
                id={`meeting-end-${formId}`}
                label="Hora de fim"
                value={form.endTime}
                disabled={isBusy}
                onChange={(value) => updateField('endTime', value)}
              />
            </CCol>
            {showBuilding && (
              <CCol md={2}>
                <CFormSelect
                  id={`meeting-building-${formId}`}
                  label="Edifício"
                  value={form.buildingId}
                  disabled={isBusy}
                  onChange={(event) => updateField('buildingId', event.target.value)}
                >
                  <option value="">Sem edifício</option>
                  {buildings.map((building) => (
                    <option key={building.id} value={String(building.id)}>{building.name}</option>
                  ))}
                </CFormSelect>
              </CCol>
            )}
            <CCol md={3}>
              <CFormSelect
                id={`meeting-role-type-${formId}`}
                label="Tipo de cargo"
                value={form.roleTypeId}
                disabled={isBusy}
                onChange={(event) => updateField('roleTypeId', event.target.value)}
              >
                <option value="">Sem tipo de cargo</option>
                {roleTypes.filter((roleType) => !roleType.is_archived).map((roleType) => (
                  <option key={roleType.id} value={String(roleType.id)}>{roleType.name}</option>
                ))}
              </CFormSelect>
            </CCol>
            <CCol md={3}>
              <CFormSelect
                id={`meeting-participants-${formId}`}
                label="Participantes"
                value={form.participantMode}
                disabled={isBusy}
                onChange={(event) => updateField('participantMode', event.target.value)}
              >
                {PARTICIPANT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </CFormSelect>
            </CCol>
          </CRow>

          {showTeacherPicker && (
            <fieldset className="border rounded p-2 mt-3" aria-label={form.participantMode === 'LISTED' ? 'Professores participantes' : 'Professores excluídos'}>
              <legend className="fs-6 fw-semibold px-2 mb-1">
                {form.participantMode === 'LISTED' ? 'Professores participantes' : 'Professores excluídos'}
              </legend>
              {teachers.length === 0 ? (
                <span className="small text-muted">Sem professores registados.</span>
              ) : (
                <div className="d-flex flex-wrap gap-3">
                  {teachers.map((teacher) => (
                    <CFormCheck
                      key={teacher.id}
                      id={`meeting-teacher-${formId}-${teacher.id}`}
                      label={teacher.name}
                      checked={form.teacherIds.includes(teacher.id)}
                      disabled={isBusy}
                      onChange={() => toggleTeacher(teacher.id)}
                    />
                  ))}
                </div>
              )}
            </fieldset>
          )}

          {formError && <div className="mt-3"><FeedbackBanner tone="danger">{formError}</FeedbackBanner></div>}

          <div className="d-flex flex-wrap gap-2 mt-3">
            <CButton type="submit" color="primary" disabled={isBusy}>
              {isBusy && <CSpinner size="sm" className="me-1" />}
              {previewMutation.isPending
                ? 'A analisar'
                : isBusy
                  ? 'A guardar…'
                  : 'Pré-visualizar e guardar'}
            </CButton>
            {meeting && onCancel && (
              <CButton type="button" color="secondary" variant="outline" onClick={cancelForm} disabled={isBusy}>
                Cancelar edição
              </CButton>
            )}
          </div>
        </form>
      </section>

      <CModal
        visible={Boolean(previewState)}
        onClose={closePreview}
        size="lg"
        backdrop="static"
        keyboard={!isBusy}
      >
        <CModalHeader>
          <CModalTitle>Confirmar alteração do horário</CModalTitle>
        </CModalHeader>
        <CModalBody>
          {staleNotice && <div className="mb-3"><FeedbackBanner tone="warning">{staleNotice}</FeedbackBanner></div>}
          <div className="mb-3"><FeedbackBanner tone="warning">{previewState?.message}</FeedbackBanner></div>
          {previewState?.affected_lessons?.length > 0 && (
            <CTable small responsive>
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell>Turma</CTableHeaderCell>
                  <CTableHeaderCell>Data</CTableHeaderCell>
                  <CTableHeaderCell>Disciplina</CTableHeaderCell>
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {previewState.affected_lessons.map((lesson) => (
                  <CTableRow key={`${lesson.lesson_id}-${lesson.class_id}`}>
                    <CTableDataCell>{lesson.class_name ?? 'Turma'}</CTableDataCell>
                    <CTableDataCell className="text-nowrap">{formatDate(lesson.date)}</CTableDataCell>
                    <CTableDataCell>{lesson.subject_name ?? 'Disciplina'}</CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          )}
          {previewState?.affected_group_lessons?.length > 0 && (
            <div>
              <div className="small fw-semibold mb-1">Aulas de grupo à mesma hora</div>
              <ul className="small mb-0 ps-3" aria-label="Aulas de grupo à mesma hora">
                {previewState.affected_group_lessons.map((lesson, index) => (
                  <li key={`${lesson.group_id}-${index}`}>
                    {`${lesson.group_name} · ${(lesson.class_names ?? []).join(', ')} · ${formatDate(lesson.date)} · ${formatTimeRange(lesson.start_time, lesson.end_time)}`}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </CModalBody>
        <CModalFooter>
          <CButton color="secondary" variant="outline" onClick={closePreview} disabled={isBusy}>
            {TXT.CANCEL}
          </CButton>
          <CButton color="primary" onClick={confirmWrite} disabled={isBusy}>
            {isBusy ? 'A guardar…' : 'Confirmar e guardar'}
          </CButton>
        </CModalFooter>
      </CModal>
    </>
  )
}
