import { useId, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CBadge, CButton, CModal, CModalBody, CModalHeader, CModalTitle } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilPlus, cilTrash } from '@coreui/icons'
import ConfirmationModal from '../../components/ConfirmationModal'
import FeedbackBanner from '../../components/FeedbackBanner'
import StatePanel from '../../components/StatePanel'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { getStudentGroupErrorMessage } from '../../utils/apiErrors'
import { formatDate, formatDurationMinutes } from '../../utils/formatUtils'
import { TXT } from '../../utils/terminology'
import { useDeleteGroup, useStudentGroups } from './data'
import StudentGroupForm, { UNCHANGED_UNTIL_UPDATE } from './StudentGroupForm'

const REASONS = {
  class_missing: 'Uma turma deste grupo foi removida. Edite o grupo, reveja as turmas e guarde.',
  teacher_archived: 'O professor foi arquivado. Edite o grupo e escolha outro professor.',
  room_archived: 'A sala foi arquivada. Edite o grupo e escolha outra sala.',
  subject_archived: 'A disciplina ligada foi arquivada. Edite o grupo e escolha outra disciplina ou «Sem ligação».',
  class_archived: 'Uma turma deste grupo está arquivada. Edite o grupo e retire essa turma.',
}

function periodText({ starts_on: start, ends_on: end }) {
  if (start && end) return `De ${formatDate(start)} a ${formatDate(end)}`
  if (start) return `Desde ${formatDate(start)}`
  return end ? `Até ${formatDate(end)}` : ''
}

function classText(row, subject) {
  const students = row.student_count === 1 ? '1 aluno' : `${row.student_count} alunos`
  return `${row.name}: ${students}${subject && !row.linked ? ' (fora da ligação)' : ''}`
}

function GroupRow({ group, disabled, onEdit, onDelete }) {
  const action = (text, icon, onClick, tone = 'primary') => (
    <CButton type="button" color={tone} variant="ghost" size="sm" disabled={disabled} onClick={onClick} aria-label={`${text}: ${group.name}`}>
      <CIcon icon={icon} className="me-1" aria-hidden="true" />
      {text}
    </CButton>
  )
  const perDay = group.lessons_per_day === 2 ? ', em 2 aulas seguidas' : ''
  return (
    <li className="list-group-item bg-transparent px-0 py-3">
      <div className="d-flex flex-wrap align-items-center gap-2 mb-1">
        <span className="fw-semibold">{group.name}</span>
        {group.needs_confirmation && <CBadge color="warning">Por confirmar</CBadge>}
      </div>
      <p className="small text-body-secondary mb-1">
        {[
          `Professor: ${group.teacher.name}`,
          `Sala: ${group.room.name}`,
          group.subject ? `Disciplina ligada: ${group.subject.name}` : 'Sem ligação',
          `${formatDurationMinutes(group.weekly_minutes)} por semana${perDay}`,
          periodText(group),
        ].filter(Boolean).join(' · ')}
      </p>
      <p className="small mb-0">{group.classes.map((row) => classText(row, group.subject)).join(' · ')}</p>
      {group.confirmation_reasons.map((reason) => (
        <p key={reason} className="text-warning-emphasis small mt-2 mb-0">{REASONS[reason]}</p>
      ))}
      <div className="d-flex flex-wrap gap-1 mt-2">
        {action(TXT.EDIT, cilPencil, () => onEdit(group))}
        {action(TXT.REMOVE, cilTrash, () => onDelete(group), 'danger')}
      </div>
    </li>
  )
}

/** The "Grupos" tab of the school rules page. */
export default function StudentGroups({ teachers, rooms, subjects, classes }) {
  const groups = useStudentGroups()
  const remove = useDeleteGroup()
  const attemptScope = useAttemptScope()
  const editorTitleId = useId()
  // `key` remounts the form when a saved group opens the next one.
  const [editor, setEditor] = useState(null)
  const [deleting, setDeleting] = useState(null)

  const open = (next) => setEditor((current) => ({ ...next, key: (current?.key ?? 0) + 1 }))
  const confirmDelete = async () => {
    const attempt = attemptScope.capture()
    try {
      await remove.mutateAsync(deleting.id)
      if (attemptScope.isCurrent(attempt)) toast.success('Grupo removido.')
    } catch (error) {
      if (attemptScope.isCurrent(attempt)) toast.error(getStudentGroupErrorMessage(error, 'Não foi possível remover o grupo.'))
    }
    setDeleting(null)
  }

  let content
  if (groups.isLoading) {
    content = <StatePanel state="loading" title="A carregar grupos…" compact />
  } else if (groups.isError) {
    content = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => groups.refetch()}>Tentar novamente</CButton>}
      >
        {getStudentGroupErrorMessage(groups.error, 'Não foi possível carregar os grupos.')}
      </FeedbackBanner>
    )
  } else if (!groups.data?.length) {
    content = (
      <StatePanel
        state="empty"
        title="Sem grupos"
        description="Crie um grupo para alunos de várias turmas que têm aulas juntos, por exemplo um grupo de língua."
        compact
      />
    )
  } else {
    content = (
      <ul className="list-group list-group-flush" aria-label="Lista de grupos">
        {groups.data.map((group) => (
          <GroupRow
            key={group.id}
            group={group}
            disabled={remove.isPending}
            onEdit={(item) => open({ group: item })}
            onDelete={setDeleting}
          />
        ))}
      </ul>
    )
  }

  return (
    <>
      <div className="d-flex justify-content-end mb-3">
        <CButton color="primary" className="d-flex align-items-center gap-2" onClick={() => open({})}>
          <CIcon icon={cilPlus} />
          Novo grupo
        </CButton>
      </div>

      {content}

      <CModal aria-labelledby={editorTitleId} visible={editor !== null} onClose={() => setEditor(null)} size="lg" backdrop="static" scrollable>
        <CModalHeader>
          <CModalTitle id={editorTitleId}>{editor?.group ? 'Editar grupo' : 'Novo grupo'}</CModalTitle>
        </CModalHeader>
        <CModalBody>
          {editor && (
            <StudentGroupForm
              key={editor.key}
              group={editor.group}
              initial={editor.initial}
              teachers={teachers}
              rooms={rooms}
              subjects={subjects}
              classes={classes}
              onSaved={(next) => (next ? open({ initial: next }) : setEditor(null))}
              onCancel={() => setEditor(null)}
            />
          )}
        </CModalBody>
      </CModal>

      <ConfirmationModal
        visible={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => { void confirmDelete() }}
        title="Remover grupo"
        message={`O grupo «${deleting?.name ?? ''}» será apagado. ${UNCHANGED_UNTIL_UPDATE}`}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        isLoading={remove.isPending}
      />
    </>
  )
}
