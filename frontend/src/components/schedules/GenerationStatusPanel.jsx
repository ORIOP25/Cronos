import { CSpinner } from '@coreui/react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useScheduleTaskStatus } from '../../features/scheduling/data'
import FailureState from '../FailureState'
import FeedbackBanner from '../FeedbackBanner'
import { getApiErrorPresentation } from '../../utils/apiErrors'
import { formatDurationMinutes } from '../../utils/formatUtils'
import { SCHEDULE_RULE_CAUSE_LABELS } from '../../utils/terminology'

const ACTIVE_STATUSES = new Set(['QUEUED', 'RUNNING', 'VALIDATING'])
const TERMINAL_STATUSES = new Set([
  'CANCELLED', 'FAILED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE',
])

const STATUS_LABELS = {
  QUEUED: 'Em fila',
  RUNNING: 'A organizar as aulas',
  VALIDATING: 'A validar a proposta',
  SUCCEEDED: 'Proposta pronta para revisão',
  CANCELLED: 'Geração cancelada',
  FAILED: 'Não foi possível concluir a geração',
  STALE: 'Os dados mudaram durante a geração',
  INFEASIBLE: 'Não é possível colocar todas as aulas com estas condições',
  INCONCLUSIVE: 'O cálculo parou antes de acabar',
}

const TERMINAL_MESSAGES = {
  CANCELLED: 'A geração foi cancelada. O horário ativo não foi alterado.',
  STALE: 'Os dados da escola mudaram durante a geração. Gere uma nova proposta.',
  INFEASIBLE:
    'Não é possível colocar todas as aulas com estas condições. Reveja disponibilidades, salas, professor atribuído ou datas.',
  INCONCLUSIVE:
    'Isto não significa que o horário seja impossível. Gere outra vez.',
  FAILED: 'Ocorreu um erro durante a geração. Tente novamente.',
}

const JOINT_NO_COMMON_TIME = 'JOINT_NO_COMMON_TIME'
const TEACHER_PRESENCE_RULES = 'TEACHER_PRESENCE_RULES'
const INSUFFICIENT_TEACHER_TIME = 'INSUFFICIENT_TEACHER_TIME'
const MODULE_WITHOUT_ACTIVE_TEACHER = 'MODULE_WITHOUT_ACTIVE_TEACHER'
const TRAVEL_BETWEEN_BUILDINGS = 'TRAVEL_BETWEEN_BUILDINGS'
const TEACHER_NO_MARKS_IN_BUILDING = 'TEACHER_NO_MARKS_IN_BUILDING'
const ROLE_CAPACITY = 'ROLE_CAPACITY'

const SCHEDULER_DIAGNOSIS_LABELS = {
  [TRAVEL_BETWEEN_BUILDINGS]: 'Viagem entre edifícios',
  [TEACHER_NO_MARKS_IN_BUILDING]: 'Professor sem disponibilidade marcada num edifício',
  [ROLE_CAPACITY]: 'Capacidade semanal reservada para cargos',
  ...SCHEDULE_RULE_CAUSE_LABELS,
}

const DIAGNOSIS_DESCRIPTIONS = {
  [MODULE_WITHOUT_ACTIVE_TEACHER]:
    'Há horas de módulos atribuídos a professores inativos que ficaram por colocar. Atribua um professor ativo para as poder colocar.',
}

const DIAGNOSIS_DETAILS = {
  [TRAVEL_BETWEEN_BUILDINGS]:
    ': o tempo de viagem entre edifícios impediu colocar algumas horas. Reveja a disponibilidade e os dias noutro edifício.',
  [TEACHER_NO_MARKS_IN_BUILDING]:
    ': peça ao professor que marque a disponibilidade nesse edifício.',
  [ROLE_CAPACITY]:
    ': as horas reservadas para cargos limitaram as aulas desta semana.',
  CLASS_HOUR_LIMIT:
    ': o máximo de horas das turmas impediu colocar algumas horas. Pode aumentar o máximo em Configuração, «Horas das turmas».',
  SHORT_DAY:
    ': algumas horas ficaram por colocar para não criar dias curtos. Reveja os mínimos em Configuração, «Horas das turmas».',
  CLASS_LUNCH:
    ': o almoço das turmas impediu colocar algumas horas. Reveja os turnos de almoço em Configuração, «Horas das turmas».',
  BLOCK_SHAPE: ': não foi possível colocar algumas horas com a duração de aula pedida.',
  SCHOOL_RULE: ': uma regra da escola impediu colocar algumas horas.',
  ROOM_RULE: ': uma regra de sala impediu colocar algumas horas.',
  ROOM_TOO_SMALL: ': não há sala com lugares suficientes para algumas aulas.',
}

const extraDiagnosisLines = (diagnostics, codes = []) => {
  const found = new Set()
  for (const code of codes) {
    if (Object.hasOwn(SCHEDULER_DIAGNOSIS_LABELS, code)) found.add(code)
  }
  for (const item of Array.isArray(diagnostics) ? diagnostics : []) {
    if (item?.code && Object.hasOwn(SCHEDULER_DIAGNOSIS_LABELS, item.code)) {
      found.add(item.code)
    }
  }
  return [...found].map((code) => ({
    code,
    label: SCHEDULER_DIAGNOSIS_LABELS[code],
    detail: DIAGNOSIS_DETAILS[code],
  }))
}

const ExtraDiagnosisList = ({ lines }) => {
  if (lines.length === 0) return null
  return (
    <ul className="mb-0 mt-1 ps-3">
      {lines.map((line) => (
        <li key={line.code}><strong>{line.label}</strong>{line.detail}</li>
      ))}
    </ul>
  )
}
// T09: the presence estimate is shown only in these no-schedule terminal states.
const PRESENCE_ADVISORY_STATUSES = new Set(['INFEASIBLE', 'FAILED', 'INCONCLUSIVE'])

const inactiveTeacherDiagnostic = (diagnostics) => (Array.isArray(diagnostics) ? diagnostics : [])
  .find((item) => item.code === MODULE_WITHOUT_ACTIVE_TEACHER)

// The joint message names every member class and the subject only when the read
// model resolved all of them. A deleted class or subject keeps the honest
// generic message instead of inventing a name.
const jointDiagnosisContext = (diagnostics) => {
  const rows = (Array.isArray(diagnostics) ? diagnostics : [])
    .filter((item) => item.code === JOINT_NO_COMMON_TIME)
  if (rows.length === 0) return null
  const subject = rows[0].subject_name
  const classNames = []
  const seen = new Set()
  for (const row of rows) {
    if (!row.class_id || !row.class_name) return null
    if (seen.has(row.class_id)) continue
    seen.add(row.class_id)
    classNames.push(row.class_name)
  }
  if (!subject || classNames.length < 2) return null
  return { classNames: classNames.join(', '), subject }
}

// A proven class diagnostic always carries the current name, the course and a
// positive deficit. An unresolved class (deleted after the failure) or one
// without a proven number never appears as a known name or as "0 min".
const provenClassDiagnostics = (diagnostics) => (Array.isArray(diagnostics) ? diagnostics : [])
  .filter((item) => (
    item.class_id
    && item.class_name
    && item.course_id
    && typeof item.minimum_missing_minutes === 'number'
    && Number.isFinite(item.minimum_missing_minutes)
    && item.minimum_missing_minutes > 0
  ))

// A teacher row without a current name belongs to a deleted teacher or to another
// organization, so the panel never lists it.
const provenTeacherDiagnostics = (diagnostics) => (Array.isArray(diagnostics) ? diagnostics : [])
  .filter((item) => (
    item.code === INSUFFICIENT_TEACHER_TIME
    && item.teacher_name
    && typeof item.minimum_missing_minutes === 'number'
    && Number.isFinite(item.minimum_missing_minutes)
    && item.minimum_missing_minutes > 0
  ))

const TeacherDiagnosticLine = ({ diagnostic }) => (
  <li>
    <Link to={`/members?teacher_id=${diagnostic.teacher_id}&panel=availability`}>
      {diagnostic.teacher_name}
    </Link>
    {`: faltam pelo menos ${formatDurationMinutes(Math.ceil(diagnostic.minimum_missing_minutes))}.`}
  </li>
)

const DiagnosticLine = ({ diagnostic }) => {
  const isIntersection = diagnostic.code === 'INSUFFICIENT_INTERSECTION' && diagnostic.subject_name
  return (
    <li>
      <Link to={`/courses/${diagnostic.course_id}/classes/${diagnostic.class_id}`}>
        {diagnostic.class_name}
      </Link>
      {isIntersection ? ` · ${diagnostic.subject_name}` : ''}
      {`: faltam pelo menos ${formatDurationMinutes(Math.ceil(diagnostic.minimum_missing_minutes))}`}
      {isIntersection ? ' em que a turma e o professor estejam livres.' : '.'}
    </li>
  )
}

const GenerationStatusPanel = ({ jobId }) => {
  const { data: job, isLoading, isError, error, refetch } = useScheduleTaskStatus(jobId)
  const jobStatus = job?.status
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (jobStatus !== 'QUEUED') return undefined
    const timer = globalThis.setInterval(() => setNow(Date.now()), 5000)
    return () => globalThis.clearInterval(timer)
  }, [jobStatus])

  if (isLoading || (!job && !isError)) {
    return (
      <div className="mb-4">
        <FeedbackBanner tone="info">
          <span className="d-inline-flex align-items-center gap-2">
            <CSpinner size="sm" />
            A aguardar…
          </span>
        </FeedbackBanner>
      </div>
    )
  }

  if (isError) {
    const presentation = getApiErrorPresentation(error, 'schedule.load')
    const status = error?.response?.status
    return (
      <FailureState
        presentation={presentation}
        onRetry={status === 403 ? undefined : status === 401 ? undefined : () => void refetch()}
        navigationTo={status === 401 ? '/login' : undefined}
        navigationLabel={status === 401 ? 'Entrar novamente' : undefined}
        variant="inline"
      />
    )
  }
  const status = jobStatus ?? ''
  const isActive = ACTIVE_STATUSES.has(status)
  if (status === 'SUCCEEDED') {
    const isPartial = job.result_code === 'PARTIAL'
    const inactiveCause = isPartial ? inactiveTeacherDiagnostic(job.diagnostics) : null
    const extraLines = isPartial ? extraDiagnosisLines(job.diagnostics, [job.result_code]) : []
    return (
      <div className="mb-4">
        <FeedbackBanner tone={isPartial ? 'warning' : 'success'}>
          {isPartial ? (
            <>
              <strong>Horário gerado com horas por colocar.</strong>{' '}
              Reveja a proposta abaixo.
              {inactiveCause && (
                <>
                  {' '}
                  {DIAGNOSIS_DESCRIPTIONS[MODULE_WITHOUT_ACTIVE_TEACHER]}
                </>
              )}
              <ExtraDiagnosisList lines={extraLines} />
            </>
          ) : (
            <strong>{STATUS_LABELS.SUCCEEDED}</strong>
          )}
        </FeedbackBanner>
      </div>
    )
  }
  if (TERMINAL_STATUSES.has(status)) {
    const isStaleLike = status === 'CANCELLED' || status === 'STALE'
    const isInconclusive = status === 'INCONCLUSIVE'
    const jobCodes = [job.result_code, job.stop_reason]
    const roomBlocked = !isInconclusive
      && (jobCodes.includes('NO_ELIGIBLE_ROOM') || jobCodes.includes('JOINT_ROOM_CAPACITY'))
    const protectedConflict = status === 'INFEASIBLE' && job.diagnostics?.some(
      (item) => item.code === 'PROTECTED_AVAILABILITY_CONFLICT',
    )
    const jointDiagnostics = status === 'INFEASIBLE'
      ? (Array.isArray(job.diagnostics) ? job.diagnostics : [])
          .filter((item) => item.code === JOINT_NO_COMMON_TIME)
      : []
    const jointContext = status === 'INFEASIBLE' ? jointDiagnosisContext(job.diagnostics) : null
    const jointNoCommonTime = !isInconclusive
      && (jobCodes.includes(JOINT_NO_COMMON_TIME) || jointDiagnostics.length > 0)
    // The presence estimate is an extra advisory rendered alongside the primary
    // diagnosis; it never replaces a proven room, protected, joint or class
    // message, and it appears only in the statuses T09 allows.
    const presenceAdvisory = PRESENCE_ADVISORY_STATUSES.has(status)
      ? (Array.isArray(job.diagnostics) ? job.diagnostics : [])
          .filter((item) => item.code === TEACHER_PRESENCE_RULES)
      : []
    const presenceNames = presenceAdvisory.map((item) => item.teacher_name).filter(Boolean)
    const classDiagnostics = status === 'INFEASIBLE' && !roomBlocked
      ? provenClassDiagnostics(job.diagnostics)
      : []
    const teacherDiagnostics = status === 'INFEASIBLE' && !roomBlocked
      ? provenTeacherDiagnostics(job.diagnostics)
      : []
    const inactiveDiagnostic = inactiveTeacherDiagnostic(job.diagnostics)
    const extraLines = !isStaleLike ? extraDiagnosisLines(job.diagnostics, jobCodes) : []
    return (
      <div className="mb-4" data-testid="generation-terminal">
        <FeedbackBanner tone={isStaleLike ? 'warning' : 'danger'}>
          <strong>{STATUS_LABELS[status] || 'Estado da geração indisponível'}</strong>
          {' '}
          {roomBlocked ? (
            <>
              Existem turmas sem sala compatível com o tipo e a lotação.{' '}
              <Link to="/rooms">Abrir Salas</Link> para corrigir e voltar a gerar.
            </>
          ) : protectedConflict ? (
            <>
              Há aulas protegidas que coincidem com blocos em branco na disponibilidade.{' '}
              Reveja a disponibilidade ou a janela de proteção antes de voltar a gerar.{' '}
              <Link to="/config">Abrir Configuração</Link>.
            </>
          ) : jointNoCommonTime && !isStaleLike ? (
            <>
              <span>
                {jointContext
                  ? `As turmas ${jointContext.classNames} não têm horas livres em comum para ${jointContext.subject}.`
                  : 'As turmas da aula conjunta não têm horas livres em comum.'}
              </span>{' '}
              Reveja as disponibilidades das turmas e do professor.{' '}
              <Link to="/config">Abrir Configuração</Link>.
            </>
          ) : classDiagnostics.length > 0 || teacherDiagnostics.length > 0 ? (
            <>
              {classDiagnostics.length > 0 && (
                <>
                  Turmas sem tempo suficiente:
                  <ul className="mb-1 mt-1 ps-3">
                    {classDiagnostics.map((diagnostic) => (
                      <DiagnosticLine key={diagnostic.class_id} diagnostic={diagnostic} />
                    ))}
                  </ul>
                  {teacherDiagnostics.length === 0 && 'Reveja a disponibilidade destas turmas.'}
                </>
              )}
              {teacherDiagnostics.length > 0 && (
                <>
                  Professores sem tempo suficiente:
                  <ul className="mb-1 mt-1 ps-3">
                    {teacherDiagnostics.map((diagnostic) => (
                      <TeacherDiagnosticLine key={diagnostic.teacher_id} diagnostic={diagnostic} />
                    ))}
                  </ul>
                  Reveja a disponibilidade destes professores, das suas turmas ou as atribuições.
                </>
              )}
            </>
          ) : (
            <>
              {TERMINAL_MESSAGES[status] || ''}
              {inactiveDiagnostic && (
                <>
                  {' '}
                  {DIAGNOSIS_DESCRIPTIONS[MODULE_WITHOUT_ACTIVE_TEACHER]}
                </>
              )}
            </>
          )}
          <ExtraDiagnosisList lines={extraLines} />
          {presenceAdvisory.length > 0 && (
            <>
              {' '}
              <span>
                {presenceNames.length > 0
                  ? `Não foi possível cumprir as regras de presença. Professores com mínimo de horas: ${presenceNames.join(', ')}. Experimente baixar o mínimo, aumentar o tempo máximo sem aulas ou alargar a disponibilidade.`
                  : 'Não foi possível cumprir as regras de presença. Experimente baixar o mínimo, aumentar o tempo máximo sem aulas ou alargar a disponibilidade.'}
              </span>{' '}
              <Link to="/members">Abrir Equipa</Link>.
            </>
          )}
        </FeedbackBanner>
      </div>
    )
  }
  if (!isActive) {
    return <FailureState presentation={getApiErrorPresentation({}, 'schedule.generate')} variant="inline" />
  }
  const queuedTooLong = status === 'QUEUED'
    && job.queued_at
    && now - new Date(job.queued_at).getTime() >= 60_000
  return (
    <div className="mb-4">
      <FeedbackBanner tone="info">
        <span className="d-inline-flex align-items-center gap-2">
          {isActive && <CSpinner size="sm" />}
          <strong>{STATUS_LABELS[status]}</strong>
          {status === 'QUEUED' && job.queue_position > 1 && (
            <span className="small">· {job.queue_position}.º pedido em espera</span>
          )}
        </span>
        {queuedTooLong && (
          <>
            <br />
            A aguardar a conclusão de outro pedido. Pode sair desta página com segurança.
          </>
        )}
      </FeedbackBanner>
    </div>
  )
}

export default GenerationStatusPanel
