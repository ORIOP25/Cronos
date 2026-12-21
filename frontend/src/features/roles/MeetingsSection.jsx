import { useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilTrash } from '@coreui/icons'
import { formatDate, normalizeTimeLabel } from '../../utils/formatUtils'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { TXT } from '../../utils/terminology'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import ConfirmationModal from '../../components/ConfirmationModal'
import FeedbackBanner from '../../components/FeedbackBanner'
import StatePanel from '../../components/StatePanel'
import MeetingForm from './MeetingForm'
import {
  useDeleteMeeting,
  usePreviewMeetingChange,
} from './data'
import { getMeetingErrorMessage } from './errors'

const PARTICIPANT_LABELS = {
  ALL: 'Todos',
  LISTED: 'Um grupo',
  ALL_EXCEPT: 'Todos menos alguns',
}

function previewMessage(meeting, preview) {
  if (!meeting) return ''
  const affected = preview?.affected_lessons ?? []
  return (
    <>
      <p>{preview?.message}</p>
      <p className="mb-0">
        {`A reunião “${meeting.title}” será eliminada. As aulas já retiradas não são repostas automaticamente.`}
      </p>
      {affected.length > 0 && (
        <ul className="mt-2 mb-0">
          {affected.map((lesson) => (
            <li key={`${lesson.lesson_id}-${lesson.class_id}`}>
              {`${lesson.class_name ?? 'Turma'} · ${formatDate(lesson.date)} · ${lesson.subject_name ?? 'Disciplina'}`}
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

export default function MeetingsSection({
  meetings = [],
  roleTypes = [],
  buildings = [],
  teachers = [],
  isLoading,
  isError,
  error,
  refetch,
}) {
  const previewMutation = usePreviewMeetingChange()
  const deleteMutation = useDeleteMeeting()
  const attemptScope = useAttemptScope()
  const deleteBusyRef = useRef(false)

  const [editingMeeting, setEditingMeeting] = useState(null)
  const [deleteState, setDeleteState] = useState(null)
  const [deleteError, setDeleteError] = useState('')

  const isDeleting = previewMutation.isPending || deleteMutation.isPending
  const multiBuilding = buildings.length >= 2
  const buildingsById = new Map(buildings.map((building) => [building.id, building]))
  const roleTypesById = new Map(roleTypes.map((roleType) => [roleType.id, roleType]))
  const sortedMeetings = [...meetings].sort((left, right) => (
    left.date.localeCompare(right.date)
    || normalizeTimeLabel(left.start_time).localeCompare(normalizeTimeLabel(right.start_time))
    || left.id - right.id
  ))

  const requestDelete = (meeting) => {
    if (deleteBusyRef.current || isDeleting) return
    deleteBusyRef.current = true
    setDeleteError('')
    previewMutation.reset()
    const attempt = attemptScope.capture()
    previewMutation.mutate(
      { operation: 'delete', meeting_id: meeting.id },
      {
        onSuccess: (data) => {
          deleteBusyRef.current = false
          if (!attemptScope.isCurrent(attempt)) return
          setDeleteState({ meeting, preview: data })
        },
        onError: (failure) => {
          deleteBusyRef.current = false
          if (!attemptScope.isCurrent(attempt)) return
          setDeleteError(getMeetingErrorMessage(failure, 'Não foi possível pré-visualizar a remoção da reunião.'))
        },
      },
    )
  }

  const confirmDelete = async () => {
    if (!deleteState || deleteBusyRef.current) return
    const meeting = deleteState.meeting
    const attempt = attemptScope.capture()
    deleteBusyRef.current = true
    try {
      await deleteMutation.mutateAsync(meeting.id)
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Reunião eliminada.')
      setDeleteState(null)
      if (editingMeeting?.id === meeting.id) setEditingMeeting(null)
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setDeleteState(null)
      setDeleteError(getMeetingErrorMessage(failure, 'Não foi possível remover a reunião.'))
    } finally {
      deleteBusyRef.current = false
    }
  }

  let listContent
  if (isLoading) {
    listContent = <p className="text-muted small mb-0" role="status">A carregar reuniões…</p>
  } else if (isError) {
    listContent = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => refetch()}>Tentar novamente</CButton>}
      >
        {getApiErrorMessage(error, 'Não foi possível carregar as reuniões.')}
      </FeedbackBanner>
    )
  } else if (sortedMeetings.length === 0) {
    listContent = <StatePanel state="empty" title="Sem reuniões registadas" description="Crie a primeira reunião da escola." compact />
  } else {
    listContent = (
      <div className="table-responsive">
        <table className="table align-middle mb-0">
          <thead>
            <tr>
              <th>Título</th>
              <th>Data</th>
              <th>Hora</th>
              <th>Participantes</th>
              <th>Local ou cargo</th>
              <th className="text-end">Ações</th>
            </tr>
          </thead>
          <tbody>
            {sortedMeetings.map((meeting) => {
              const building = buildingsById.get(meeting.building_id)
              const roleType = roleTypesById.get(meeting.role_type_id)
              const localParts = [
                multiBuilding && building ? building.name : '',
                roleType ? roleType.name : '',
              ].filter(Boolean)
              return (
                <tr key={meeting.id}>
                  <td className="fw-semibold">{meeting.title}</td>
                  <td className="text-nowrap">{formatDate(meeting.date)}</td>
                  <td className="text-nowrap">
                    {`${normalizeTimeLabel(meeting.start_time)}–${normalizeTimeLabel(meeting.end_time)}`}
                  </td>
                  <td>{PARTICIPANT_LABELS[meeting.participant_mode] ?? meeting.participant_mode}</td>
                  <td>{localParts.length ? localParts.join(' · ') : '—'}</td>
                  <td className="text-end text-nowrap">
                    <CButton
                      type="button"
                      color="primary"
                      variant="ghost"
                      size="sm"
                      aria-label={`Editar reunião ${meeting.title}`}
                      title={TXT.EDIT}
                      disabled={isDeleting || deleteMutation.isPending}
                      onClick={() => setEditingMeeting(meeting)}
                    >
                      <CIcon icon={cilPencil} />
                    </CButton>
                    <CButton
                      type="button"
                      color="danger"
                      variant="ghost"
                      size="sm"
                      aria-label={`Remover reunião ${meeting.title}`}
                      title={TXT.REMOVE}
                      disabled={isDeleting || deleteMutation.isPending}
                      onClick={() => requestDelete(meeting)}
                    >
                      <CIcon icon={cilTrash} />
                    </CButton>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    )
  }

  return (
    <section aria-labelledby="meetings-title">
      <h3 id="meetings-title" className="h5">Reuniões</h3>
      <p className="text-body-secondary small">
        Uma reunião ocupa os professores participantes à data e à hora indicadas. Se retirar aulas publicadas do horário, o Cronos mostra-as antes de guardar.
      </p>

      <MeetingForm
        key={editingMeeting ? `meeting-${editingMeeting.id}` : 'new-meeting'}
        meeting={editingMeeting}
        roleTypes={roleTypes}
        buildings={buildings}
        teachers={teachers}
        onSaved={() => { if (editingMeeting) setEditingMeeting(null) }}
        onCancel={editingMeeting ? () => setEditingMeeting(null) : undefined}
      />

      {deleteError && <div className="mb-3"><FeedbackBanner tone="danger">{deleteError}</FeedbackBanner></div>}
      {listContent}

      <ConfirmationModal
        visible={deleteState !== null}
        onClose={() => { if (!deleteMutation.isPending) setDeleteState(null) }}
        onConfirm={() => { void confirmDelete() }}
        title="Remover reunião"
        message={previewMessage(deleteState?.meeting, deleteState?.preview)}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        isLoading={deleteMutation.isPending}
      />
    </section>
  )
}
