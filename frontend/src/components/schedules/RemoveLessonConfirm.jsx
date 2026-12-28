import { useEffect, useRef } from 'react'
import { CButton, CSpinner } from '@coreui/react'
import FeedbackBanner from '../FeedbackBanner'

const RemoveLessonConfirm = ({
  jointNames = '',
  pending = false,
  onCancel,
  onConfirm,
  className = '',
}) => {
  const textRef = useRef(null)

  useEffect(() => {
    textRef.current?.focus()
  }, [])

  return (
    <div className={className}>
      <FeedbackBanner
        tone="warning"
        action={(
          <div className="d-flex gap-2 flex-wrap">
            <CButton
              color="secondary"
              variant="outline"
              size="sm"
              onClick={onCancel}
              disabled={pending}
            >
              Cancelar
            </CButton>
            <CButton
              color="danger"
              size="sm"
              onClick={onConfirm}
              disabled={pending}
            >
              {pending && <CSpinner size="sm" className="me-1" />}
              Remover aula
            </CButton>
          </div>
        )}
      >
        <div ref={textRef} tabIndex={-1}>
          <strong>Remover esta aula?</strong>{' '}
          As horas voltam a ficar por colocar e a próxima geração dá-lhes lugar.
          {jointNames ? ` Sai do horário de todas as turmas: ${jointNames}.` : ''}
        </div>
      </FeedbackBanner>
    </div>
  )
}

export default RemoveLessonConfirm
