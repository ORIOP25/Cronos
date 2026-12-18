import { useState } from 'react'
import { CFormSwitch } from '@coreui/react'
import { Link } from 'react-router-dom'
import { useCurrentMember } from '../members/data'
import ConfirmationModal from '../../components/ConfirmationModal'
import { lessonCreditOf, lessonSwitchesOf, waitingLessonsOf } from '../operations/lessonApprovals'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { formatDate, formatDurationMinutes } from '../../utils/formatUtils'
import { useSaveLessonSwitches } from './data'

const APPROVAL_NEEDS_LOGS = 'Ligue primeiro os sumários para poder ligar a aprovação de aulas.'

function creditMessage({ lessons, minutes }) {
  const subject = lessons === 1 ? '1 aula passada vai contar como dada' : `${lessons} aulas passadas vão contar como dadas`
  return `${subject}, num total de ${formatDurationMinutes(minutes)}.`
}

function WaitingLessons({ lessons }) {
  return (
    <div className="alert alert-warning mt-4" role="alert">
      <p className="mb-2">Ainda há aulas à espera de aprovação. Decida-as antes de desligar.</p>
      <ul className="mb-3">
        {lessons.map((lesson) => (
          <li key={`${lesson.kind}-${lesson.date}-${lesson.start_time}-${lesson.teacher_name}-${lesson.class_names.join()}`}>
            {formatDate(lesson.date)}, {lesson.start_time} · {lesson.class_names.join(', ')} · {lesson.subject_name} · {lesson.teacher_name}
          </li>
        ))}
      </ul>
      <Link className="btn btn-primary btn-sm" to="/lesson-approvals">Decidir estas aulas</Link>
    </div>
  )
}

export default function LessonSwitchesSection() {
  const memberQuery = useCurrentMember()
  const saveMutation = useSaveLessonSwitches()
  const { lessonLogsEnabled, lessonApprovalEnabled } = lessonSwitchesOf(memberQuery.data)
  const [credit, setCredit] = useState(null)
  const waitingLessons = waitingLessonsOf(saveMutation.error)

  if (memberQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">A carregar as opções…</div>
  }

  const save = (payload) => {
    saveMutation.reset()
    saveMutation.mutate(payload, {
      onError: (error) => {
        const lessonCredit = lessonCreditOf(error)
        setCredit(lessonCredit && { payload, ...lessonCredit })
      },
      onSuccess: () => setCredit(null),
    })
  }

  return (
    <section aria-labelledby="lesson-switches-intro">
      <h2 id="lesson-switches-intro" className="h5">Como a escola regista as aulas</h2>

      <div className="mb-4">
        <CFormSwitch
          id="lesson-logs-enabled"
          label="Sumários no Cronos"
          checked={lessonLogsEnabled}
          disabled={saveMutation.isPending}
          aria-describedby="lesson-logs-help"
          onChange={(event) => save({ lesson_logs_enabled: event.target.checked })}
        />
        <p id="lesson-logs-help" className="text-body-secondary mb-0">
          Os professores registam no Cronos cada aula dada; desligado, o Cronos só mostra o horário e as faltas continuam a ser comunicadas.
          <br /><span className="small">Recomendado: ligado.</span>
        </p>
      </div>

      <div>
        <CFormSwitch
          id="lesson-approval-enabled"
          label="Aprovação de aulas"
          checked={lessonApprovalEnabled}
          disabled={!lessonLogsEnabled || saveMutation.isPending}
          aria-describedby="lesson-approval-help"
          onChange={(event) => save({ lesson_approval_enabled: event.target.checked })}
        />
        <p id="lesson-approval-help" className="text-body-secondary mb-0">
          Cada aula registada por um professor só conta depois de a direção a aprovar; desligado, conta logo.
          <br /><span className="small">Recomendado: ligado.</span>
          {!lessonLogsEnabled && <><br /><span className="small">{APPROVAL_NEEDS_LOGS}</span></>}
        </p>
      </div>

      {waitingLessons && <WaitingLessons lessons={waitingLessons} />}

      <ConfirmationModal
        visible={credit !== null}
        title="Contar as aulas passadas como dadas?"
        message={credit && (
          <>
            <p>{creditMessage(credit)}</p>
            <p className="mb-0">Se cancelar, os sumários ficam ligados e nada é guardado.</p>
          </>
        )}
        confirmText="Desligar e contar as aulas"
        variant="primary"
        isLoading={saveMutation.isPending}
        onClose={() => { saveMutation.reset(); setCredit(null) }}
        onConfirm={() => save({ ...credit.payload, confirm_lesson_credit: true })}
      />

      {saveMutation.isError && !waitingLessons && !lessonCreditOf(saveMutation.error) && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(saveMutation.error, 'Não foi possível guardar. Tente novamente.')}
        </div>
      )}
    </section>
  )
}
