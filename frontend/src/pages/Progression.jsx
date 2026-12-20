import { Fragment, useState } from 'react'
import { toast } from 'react-hot-toast'
import {
  CBadge,
  CButton,
  CCard,
  CCardBody,
  CTable,
  CTableBody,
  CTableDataCell,
  CTableHead,
  CTableHeaderCell,
  CTableRow,
  CTab,
  CTabList,
  CTabs,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilChartLine, cilPeople } from '@coreui/icons'
import PageHeader from '../components/PageHeader'
import FeedbackBanner from '../components/FeedbackBanner'
import StatePanel from '../components/StatePanel'
import { DeadlineAuthorizationsList } from '../components/schedules/DraftPanel'
import { useProgression } from '../features/progression/data'
import {
  useDeadlineAuthorizations,
  useGrantDeadlineAuthorizations,
  useRevokeDeadlineAuthorization,
  useSchedulerStatus,
} from '../features/scheduling/data'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { getApiErrorMessage } from '../utils/apiErrors'

const DESKTOP_QUERY = '(min-width: 768px)'
const ONE_DECIMAL = new Intl.NumberFormat('pt-PT', {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
})

const RISK_LABELS = {
  ON_TRACK: 'Acaba a tempo',
  NEEDS_EXTENSION: 'Precisa de mais dias',
  DOES_NOT_FIT: 'Não cabe',
}
const RISK_COLORS = {
  ON_TRACK: 'success',
  NEEDS_EXTENSION: 'warning',
  DOES_NOT_FIT: 'danger',
}
const CAUSE_LABELS = {
  CLASS_WITHOUT_FREE_HOURS: 'Turma sem horas livres',
  TEACHER_WITHOUT_FREE_HOURS: 'Professor sem horas livres',
  MODULE_WITHOUT_TEACHER: 'Módulo sem professor',
  NO_SCHOOL_DAYS: 'Sem dias letivos',
}
const AUTHORIZABLE_RISKS = new Set(['NEEDS_EXTENSION', 'DOES_NOT_FIT'])

function formatHours(minutes) {
  const value = Number(minutes)
  return Number.isFinite(value) ? `${ONE_DECIMAL.format(value / 60)} h` : '—'
}

function formatWeeks(weeks) {
  const value = Number(weeks)
  return Number.isFinite(value) ? ONE_DECIMAL.format(value) : '—'
}

function paceText(requiredWeeklyHours, noSchoolDays) {
  if (noSchoolDays) return 'Sem dias letivos'
  const value = Number(requiredWeeklyHours)
  return requiredWeeklyHours != null && Number.isFinite(value)
    ? `${ONE_DECIMAL.format(value)} h/sem`
    : '—'
}

function RiskBadge({ status }) {
  return (
    <CBadge color={RISK_COLORS[status] ?? 'secondary'}>
      {RISK_LABELS[status] ?? status}
    </CBadge>
  )
}

function CauseList({ causes }) {
  if (!causes?.length) return null
  return (
    <div className="d-flex flex-wrap gap-1 mt-1">
      {causes.map((cause) => (
        <CBadge key={cause} color="secondary">{CAUSE_LABELS[cause] ?? cause}</CBadge>
      ))}
    </div>
  )
}

function PaceSummary({ classItem }) {
  return (
    <>
      <div>{paceText(classItem.required_weekly_hours, classItem.no_school_days)}</div>
      {classItem.above_35_hours && (
        <CBadge color="info">Acima de 35 h/sem</CBadge>
      )}
      <div className="text-muted">Semanas que faltam: {formatWeeks(classItem.weeks_left)}</div>
    </>
  )
}

function AuthorizeAction({ classItem, isAuthorizing, onAuthorize }) {
  if (!AUTHORIZABLE_RISKS.has(classItem.risk_status)) return null
  if (classItem.deadline_authorized) return <CBadge color="info">Mais dias autorizados</CBadge>
  return (
    <CButton
      color="primary"
      variant="outline"
      data-testid={`authorize-class-${classItem.class_id}`}
      disabled={isAuthorizing}
      onClick={() => onAuthorize(classItem.class_id)}
    >
      Autorizar mais dias
    </CButton>
  )
}

function ModuleProgress({ module }) {
  const teacherLabel = module.teacher_id == null
    ? 'Sem professor'
    : `${module.teacher_name ?? 'Professor'}${module.teacher_active ? '' : ' (inativo)'}`
  return (
    <div className="border-top py-2 small">
      <div className="fw-semibold">{module.module_name}</div>
      <div className="text-muted">{teacherLabel}</div>
      <div>
        {formatHours(module.total_minutes)} do ano · {formatHours(module.executed_minutes)} dadas ·{' '}
        {formatHours(module.remaining_minutes)} por dar
        {module.missing_minutes != null && <> · Em falta: {formatHours(module.missing_minutes)}</>}
      </div>
    </div>
  )
}

function SubjectProgress({ subject }) {
  return (
    <div className="mb-3">
      <div className="fw-semibold">
        {subject.subject_name}{' '}
        <span className="text-muted fw-normal small">
          {formatHours(subject.total_minutes)} do ano · {formatHours(subject.executed_minutes)} dadas ·{' '}
          {formatHours(subject.remaining_minutes)} por dar
          {subject.missing_minutes != null && <> · Em falta: {formatHours(subject.missing_minutes)}</>}
        </span>
      </div>
      <div className="mt-1">
        {(subject.modules ?? []).map((module) => (
          <ModuleProgress key={module.module_id} module={module} />
        ))}
      </div>
    </div>
  )
}

function ClassDetail({ classItem, detailId }) {
  const subjects = classItem.subjects ?? []
  return (
    <div id={detailId} data-testid={`progression-class-detail-${classItem.class_id}`}>
      {subjects.length === 0 ? (
        <div className="text-muted small">Sem disciplinas nesta turma.</div>
      ) : (
        subjects.map((subject) => <SubjectProgress key={subject.subject_id} subject={subject} />)
      )}
    </div>
  )
}

function ClassTable({ classes, expandedClassId, onToggle, isAuthorizing, onAuthorize }) {
  return (
    <CTable hover responsive className="mb-0 align-middle">
      <CTableHead color="light">
        <CTableRow>
          <CTableHeaderCell>Turma</CTableHeaderCell>
          <CTableHeaderCell>Risco</CTableHeaderCell>
          <CTableHeaderCell>Horas</CTableHeaderCell>
          <CTableHeaderCell>Ritmo e semanas</CTableHeaderCell>
          <CTableHeaderCell className="text-end">Ação</CTableHeaderCell>
        </CTableRow>
      </CTableHead>
      <CTableBody>
        {classes.map((classItem) => {
          const isExpanded = expandedClassId === classItem.class_id
          const detailId = `progression-class-detail-${classItem.class_id}`
          return (
            <Fragment key={classItem.class_id}>
              <CTableRow>
                <CTableDataCell>
                  <CButton
                    color="link"
                    className="px-0 fw-semibold text-start"
                    aria-expanded={isExpanded}
                    aria-controls={detailId}
                    data-testid={`expand-class-${classItem.class_id}`}
                    onClick={() => onToggle(classItem.class_id)}
                  >
                    {classItem.class_name}
                  </CButton>
                  <CauseList causes={classItem.risk_causes} />
                </CTableDataCell>
                <CTableDataCell>
                  <RiskBadge status={classItem.risk_status} />
                </CTableDataCell>
                <CTableDataCell className="small">
                  <div>
                    {formatHours(classItem.total_minutes)} do ano ·{' '}
                    {formatHours(classItem.executed_minutes)} dadas ·{' '}
                    {formatHours(classItem.remaining_minutes)} por dar
                  </div>
                  {classItem.missing_minutes != null && (
                    <div className="text-muted">Em falta: {formatHours(classItem.missing_minutes)}</div>
                  )}
                </CTableDataCell>
                <CTableDataCell className="small">
                  <PaceSummary classItem={classItem} />
                </CTableDataCell>
                <CTableDataCell className="text-end">
                  <AuthorizeAction
                    classItem={classItem}
                    isAuthorizing={isAuthorizing}
                    onAuthorize={onAuthorize}
                  />
                </CTableDataCell>
              </CTableRow>
              {isExpanded && (
                <CTableRow className="bg-body-tertiary">
                  <CTableDataCell colSpan={5}>
                    <ClassDetail classItem={classItem} detailId={detailId} />
                  </CTableDataCell>
                </CTableRow>
              )}
            </Fragment>
          )
        })}
      </CTableBody>
    </CTable>
  )
}

function ClassCards({ classes, isAuthorizing, onAuthorize }) {
  return (
    <div className="compact-list">
      {classes.map((classItem) => (
        <details key={classItem.class_id} className="compact-disclosure">
          <summary>
            <div>
              <div className="fw-semibold">{classItem.class_name}</div>
              <div className="small text-muted">
                {paceText(classItem.required_weekly_hours, classItem.no_school_days)}
              </div>
            </div>
            <RiskBadge status={classItem.risk_status} />
          </summary>
          <div className="compact-disclosure__body">
            <CauseList causes={classItem.risk_causes} />
            <div className="small mt-2">
              <div>
                {formatHours(classItem.total_minutes)} do ano ·{' '}
                {formatHours(classItem.executed_minutes)} dadas ·{' '}
                {formatHours(classItem.remaining_minutes)} por dar
              </div>
              {classItem.missing_minutes != null && (
                <div className="text-muted">Em falta: {formatHours(classItem.missing_minutes)}</div>
              )}
              <PaceSummary classItem={classItem} />
            </div>
            <div className="my-2">
              <AuthorizeAction
                classItem={classItem}
                isAuthorizing={isAuthorizing}
                onAuthorize={onAuthorize}
              />
            </div>
            <ClassDetail
              classItem={classItem}
              detailId={`progression-class-detail-mobile-${classItem.class_id}`}
            />
          </div>
        </details>
      ))}
    </div>
  )
}

function TeacherList({ teachers }) {
  if (teachers.length === 0) {
    return <StatePanel state="empty" compact title="Ainda não há professores com módulos." />
  }
  return (
    <CTable hover responsive className="mb-0 align-middle">
      <CTableHead color="light">
        <CTableRow>
          <CTableHeaderCell>Professor</CTableHeaderCell>
          <CTableHeaderCell>Horas do ano</CTableHeaderCell>
          <CTableHeaderCell>Dadas</CTableHeaderCell>
          <CTableHeaderCell>Por dar</CTableHeaderCell>
          <CTableHeaderCell>Ritmo necessário</CTableHeaderCell>
          <CTableHeaderCell className="text-end">Turmas</CTableHeaderCell>
        </CTableRow>
      </CTableHead>
      <CTableBody>
        {teachers.map((teacher) => (
          <CTableRow key={teacher.teacher_id} data-testid={`progression-teacher-${teacher.teacher_id}`}>
            <CTableDataCell className="fw-semibold">{teacher.teacher_name}</CTableDataCell>
            <CTableDataCell>{formatHours(teacher.total_minutes)}</CTableDataCell>
            <CTableDataCell>{formatHours(teacher.executed_minutes)}</CTableDataCell>
            <CTableDataCell>{formatHours(teacher.remaining_minutes)}</CTableDataCell>
            <CTableDataCell>
              {paceText(teacher.required_weekly_hours, false)}
              {teacher.above_35_hours && (
                <> <CBadge color="info">Acima de 35 h/sem</CBadge></>
              )}
            </CTableDataCell>
            <CTableDataCell className="text-end">{teacher.class_ids?.length ?? 0}</CTableDataCell>
          </CTableRow>
        ))}
      </CTableBody>
    </CTable>
  )
}

function Progression() {
  const isDesktop = useMediaQuery(DESKTOP_QUERY)
  const [activeTab, setActiveTab] = useState('classes')
  const [expandedClassId, setExpandedClassId] = useState(null)
  const { data, isLoading, isError, error } = useProgression()
  const authorizationsQuery = useDeadlineAuthorizations()
  const grantAuthorizations = useGrantDeadlineAuthorizations()
  const revokeAuthorization = useRevokeDeadlineAuthorization()
  const { data: schedulerStatus } = useSchedulerStatus()

  const classes = data?.classes ?? []
  const teachers = data?.teachers ?? []
  const authorizations = authorizationsQuery.data?.items ?? []

  const authorizeClass = async (classId) => {
    try {
      await grantAuthorizations.mutateAsync([classId])
    } catch (err) {
      toast.error(getApiErrorMessage(err, 'Não foi possível autorizar mais dias.'))
    }
  }

  const revokeClass = async (classId) => {
    try {
      await revokeAuthorization.mutateAsync(classId)
    } catch (err) {
      toast.error(getApiErrorMessage(err, 'Não foi possível retirar a autorização.'))
    }
  }

  const toggleClass = (classId) => {
    setExpandedClassId((current) => (current === classId ? null : classId))
  }

  const header = <PageHeader title="Progressão" />

  if (isLoading && !data) {
    return (
      <div className="p-4">
        {header}
        <StatePanel
          state="loading"
          title="A carregar a progressão"
          description="A calcular as horas e o risco de cada turma."
        />
      </div>
    )
  }

  if (isError) {
    return (
      <div className="p-4">
        {header}
        <FeedbackBanner tone="danger">
          {getApiErrorMessage(error, 'Não foi possível carregar a progressão.')}
        </FeedbackBanner>
      </div>
    )
  }

  return (
    <div className="p-4">
      {header}
      {data?.is_estimate && (
        <div className="mb-3" data-testid="progression-estimate-notice">
          <FeedbackBanner tone="info">
            Ainda não há horário publicado. Estes valores são uma estimativa.
          </FeedbackBanner>
        </div>
      )}
      {authorizationsQuery.isError && (
        <div className="mb-3">
          <FeedbackBanner tone="warning">
            Não foi possível carregar as autorizações de prazo.
          </FeedbackBanner>
        </div>
      )}
      <DeadlineAuthorizationsList
        authorizations={authorizations}
        onRevokeAuthorization={revokeClass}
        isRevoking={revokeAuthorization.isPending}
        allowRevoke
        hasPendingProposal={Boolean(schedulerStatus?.pending_proposal)}
      />
      <CTabs activeItemKey={activeTab} onChange={setActiveTab}>
        <CTabList variant="underline-border" className="mb-3">
          <CTab itemKey="classes">
            <CIcon icon={cilChartLine} className="me-1" />
            Turmas
          </CTab>
          <CTab itemKey="teachers">
            <CIcon icon={cilPeople} className="me-1" />
            Professores
          </CTab>
        </CTabList>
        <CCard className="border-0 shadow-sm">
          <CCardBody>
            {activeTab === 'classes' ? (
              classes.length === 0 ? (
                <StatePanel state="empty" title="Ainda não há turmas com módulos." />
              ) : isDesktop ? (
                <ClassTable
                  classes={classes}
                  expandedClassId={expandedClassId}
                  onToggle={toggleClass}
                  isAuthorizing={grantAuthorizations.isPending}
                  onAuthorize={authorizeClass}
                />
              ) : (
                <ClassCards
                  classes={classes}
                  isAuthorizing={grantAuthorizations.isPending}
                  onAuthorize={authorizeClass}
                />
              )
            ) : (
              <TeacherList teachers={teachers} />
            )}
          </CCardBody>
        </CCard>
      </CTabs>
    </div>
  )
}

export default Progression
