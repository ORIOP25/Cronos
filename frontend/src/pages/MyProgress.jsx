import { useMemo } from 'react'
import { CProgress } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilBook, cilEducation } from '@coreui/icons'
import PageHeader from '../components/PageHeader'
import FeedbackBanner from '../components/FeedbackBanner'
import ProgressiveDetails from '../components/ProgressiveDetails'
import StatePanel from '../components/StatePanel'
import { useCurrentMember } from '../features/members/data'
import { useTeacherProgress } from '../features/operations/data'
import { formatGradeLevel } from '../utils/presentation'

function SubjectRow({ subject }) {
  const clamped = Math.min(Math.max(Number(subject.overall_percentage) || 0, 0), 100)

  return (
    <div className="progress-subject-row">
      <div className="progress-subject-row__info">
        <div className="fw-semibold text-truncate">
          <CIcon icon={cilBook} className="me-1 text-muted" aria-hidden="true" />
          {subject.subject_name}
        </div>
        <div className="small text-muted">
          {subject.completed_hours}h / {subject.total_hours}h
        </div>
      </div>
      <div className="progress-subject-row__bar">
        <CProgress
          value={clamped}
          color={clamped < 50 ? 'warning' : 'success'}
          height={6}
          className="flex-grow-1"
          aria-label={`Progresso de ${subject.subject_name}`}
        />
        <span className="progress-subject-row__pct">
          {subject.overall_percentage}%
        </span>
      </div>
    </div>
  )
}

function ClassCard({ classData }) {
  const avg = useMemo(() => {
    const subjects = classData.subjects
    if (!subjects || subjects.length === 0) return 0
    const totalHours = subjects.reduce((sum, s) => sum + (Number(s.total_hours) || 0), 0)
    if (totalHours <= 0) return 0
    const completedHours = subjects.reduce((sum, s) => sum + (Number(s.completed_hours) || 0), 0)
    return Math.min(100, Math.round((completedHours / totalHours) * 100))
  }, [classData.subjects])

  return (
    <ProgressiveDetails
      className="compact-disclosure"
      summary={(
        <>
          <div className="d-flex align-items-center gap-2">
            <CIcon icon={cilEducation} className="text-muted" aria-hidden="true" />
            <div>
              <div className="fw-semibold">{classData.class_name}</div>
              <div className="small text-muted d-flex flex-wrap gap-2">
                <span>{classData.course_name || '—'}</span>
                <span>{formatGradeLevel(classData.grade_level)}</span>
              </div>
            </div>
          </div>
          <span className="small fw-semibold text-muted">Média: {avg}%</span>
        </>
      )}
    >
      <div className="compact-disclosure__body">
        {classData.subjects && classData.subjects.length > 0 ? (
          classData.subjects.map((subject) => (
            <SubjectRow key={subject.subject_id} subject={subject} />
          ))
        ) : (
          <div className="text-center py-3 small text-muted">
            Sem disciplinas atribuídas nesta turma.
          </div>
        )}
      </div>
    </ProgressiveDetails>
  )
}

function MyProgress() {
  const { data: currentMember } = useCurrentMember()
  const teacherId = currentMember?.teacher_id
  const { data: progressData, isLoading, isError, error } = useTeacherProgress({
    enabled: Boolean(teacherId),
  })

  const classes = progressData || []
  let content
  if (!teacherId) {
    content = (
      <FeedbackBanner tone="danger">
        Conta de professor sem perfil associado. Contacte a administração para associar o perfil docente.
      </FeedbackBanner>
    )
  } else if (isLoading) {
    content = <StatePanel state="loading" title="A carregar o seu progresso curricular…" />
  } else if (isError) {
    content = (
      <FeedbackBanner tone="danger">
        {error?.response?.status === 403
          ? 'Sem permissões para consultar o progresso curricular.'
          : 'Não foi possível carregar o progresso. Tente novamente em alguns minutos.'}
      </FeedbackBanner>
    )
  } else if (classes.length === 0) {
    content = <StatePanel state="empty" compact title="Não está atribuído a nenhuma turma ou disciplina." />
  } else {
    content = (
      <div className="compact-list">
        {classes.map((classData) => <ClassCard key={classData.class_id} classData={classData} />)}
      </div>
    )
  }

  return (
    <div>
      <PageHeader title="Meu progresso" />
      {content}
    </div>
  )
}

export default MyProgress
