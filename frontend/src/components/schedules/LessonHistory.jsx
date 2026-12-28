import { useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton } from '@coreui/react'
import FeedbackBanner from '../FeedbackBanner'
import FailureState from '../FailureState'
import StatePanel from '../StatePanel'
import { useLessonEdits, useUndoLessonEdit } from '../../features/scheduling/data'
import { formatDateTime, formatDayMonth, formatWeekday, normalizeTimeLabel } from '../../utils/formatUtils'
import { lessonEditErrorMessage } from '../../utils/lessonEditLabels'

function prettySlot(lesson) {
  if (!lesson) return ''
  return [
    formatWeekday(lesson.date),
    formatDayMonth(lesson.date),
    normalizeTimeLabel(lesson.start_time),
  ].filter(Boolean).join(', ')
}

const classNamesOf = (lesson) => (lesson?.class_names ?? []).join(', ')

function lessonSentence(row) {
  const { before, after, action } = row
  if (action === 'CREATE') {
    const lesson = after ?? before
    return `${lesson?.subject_name ?? ''} de ${classNamesOf(lesson)} criada em ${prettySlot(lesson)}`
  }
  if (action === 'REMOVE') {
    const lesson = before ?? after
    return `${lesson?.subject_name ?? ''} de ${classNamesOf(lesson)} removida de ${prettySlot(lesson)}`
  }
  const sameHour = Boolean(before && after)
    && before.date === after.date
    && before.start_time === after.start_time
    && before.end_time === after.end_time
  const subject = after?.subject_name ?? before?.subject_name ?? ''
  const classes = classNamesOf(after ?? before)
  if (sameHour) {
    return `${subject} de ${classes} mudou da ${before.room_name ?? '—'} para a ${after.room_name ?? '—'}`
  }
  return `${subject} de ${classes} passou de ${prettySlot(before)} para ${prettySlot(after)}`
}

function undoneSentence(row) {
  const lesson = row.after ?? row.before
  const subject = `${lesson?.subject_name ?? ''} de ${classNamesOf(lesson)}`
  if (row.action === 'CREATE') return `Remoção desfeita: ${subject}, ${prettySlot(lesson)}`
  if (row.action === 'REMOVE') return `Criação desfeita: ${subject}, ${prettySlot(lesson)}`
  return `Mudança desfeita: ${subject} voltou a ${prettySlot(lesson)}`
}

// Undoing an undo repeats the first change: removed, undone, and removed again.
function isUndo(row, edits) {
  if (row.undoes == null) return false
  const undone = edits.find((edit) => edit.id === row.undoes)
  return !undone || !isUndo(undone, edits)
}

const sentenceOf = (row, edits) => (
  isUndo(row, edits) ? undoneSentence(row) : lessonSentence(row)
)

const undoName = (row) => {
  const lesson = row.after ?? row.before
  return `Desfazer ${lesson?.subject_name ?? 'aula'}, ${prettySlot(lesson)}`
}

const LessonHistory = () => {
  const [open, setOpen] = useState(false)
  const [visibleCount, setVisibleCount] = useState(5)
  const [undoError, setUndoError] = useState('')
  const { data, isLoading, isError, refetch } = useLessonEdits(open)
  const undoMutation = useUndoLessonEdit()
  const summaryRef = useRef(null)

  const edits = Array.isArray(data) ? data : []
  const visible = edits.slice(0, visibleCount)

  const handleUndo = async (row) => {
    if (undoMutation.isPending) return
    setUndoError('')
    try {
      await undoMutation.mutateAsync(row.id)
      toast.success('Mudança desfeita.')
      summaryRef.current?.focus()
    } catch (err) {
      setUndoError(lessonEditErrorMessage(err, 'Não foi possível desfazer a mudança.', 'undo'))
    }
  }

  return (
    <section className="lesson-history" aria-label="Mudanças feitas à mão">
      <details open={open}>
        <summary
          ref={summaryRef}
          onClick={(event) => {
            event.preventDefault()
            setOpen((previous) => !previous)
            setUndoError('')
          }}
        >
          Mudanças feitas à mão
        </summary>
        {open && (
          <div className="lesson-history__body">
            {undoError && (
              <div className="lesson-history__banner">
                <FeedbackBanner tone="danger">{undoError}</FeedbackBanner>
              </div>
            )}
            {isLoading || (!data && !isError) ? (
              <StatePanel state="loading" title="A carregar as mudanças" compact />
            ) : isError ? (
              <FailureState
                variant="inline"
                presentation={{
                  title: 'Não foi possível carregar as mudanças',
                  message: 'Verifique a ligação e tente novamente.',
                }}
                onRetry={() => refetch?.()}
              />
            ) : edits.length === 0 ? (
              <p className="lesson-history__empty mb-0">Ainda não há mudanças feitas à mão.</p>
            ) : (
              <>
                <ul className="lesson-history__list">
                  {visible.map((row) => (
                    <li key={row.id} className="lesson-history__row">
                      <div className="lesson-history__copy">
                        <p className="lesson-history__sentence mb-0">{sentenceOf(row, edits)}</p>
                        <p className="lesson-history__meta mb-0">
                          {`por ${row.changed_by ?? 'Direção'}, ${formatDateTime(row.changed_at)}`}
                        </p>
                      </div>
                      {row.can_undo && (
                        <CButton
                          type="button"
                          color="secondary"
                          variant="outline"
                          size="sm"
                          aria-label={undoName(row)}
                          disabled={undoMutation.isPending}
                          onClick={() => { void handleUndo(row) }}
                        >
                          Desfazer
                        </CButton>
                      )}
                    </li>
                  ))}
                </ul>
                {edits.length > visibleCount && (
                  <CButton
                    type="button"
                    color="secondary"
                    variant="outline"
                    size="sm"
                    className="mt-3"
                    onClick={() => setVisibleCount((count) => count + 5)}
                  >
                    Mostrar mais
                  </CButton>
                )}
              </>
            )}
          </div>
        )}
      </details>
    </section>
  )
}

export default LessonHistory
