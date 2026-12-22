import { CBadge, CButton } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilCheckCircle, cilCopy, cilMediaPause, cilMediaPlay, cilPencil, cilTrash } from '@coreui/icons'
import { TXT } from '../../utils/terminology'
import { lostTarget } from './ruleModel'

const STATUS_BADGES = {
  ACTIVE: ['Ativa', 'success'],
  OFF: ['Desligada', 'secondary'],
  TO_CONFIRM: ['Por confirmar', 'warning'],
}
const STATE_LABELS = { NOT_STARTED: 'Ainda não começou', IN_FORCE: 'Em vigor', ENDED: 'Terminou' }

function createdText(rule) {
  const author = rule.created_by_name ? ` por ${rule.created_by_name}` : ''
  return `Criada${author} em ${new Date(rule.created_at).toLocaleDateString('pt-PT')}`
}

export default function RuleRow({ rule, disabled, onEdit, onCopy, onStatus, onDelete }) {
  const [label, color] = STATUS_BADGES[rule.effective_status]
  const action = (text, icon, onClick, tone = 'primary') => (
    <CButton type="button" color={tone} variant="ghost" size="sm" disabled={disabled} onClick={onClick} aria-label={`${text}: ${rule.sentence}`}>
      <CIcon icon={icon} className="me-1" aria-hidden="true" />
      {text}
    </CButton>
  )
  return (
    <li className="list-group-item bg-transparent px-0 py-3">
      <p className="fw-semibold mb-1">{rule.sentence}</p>
      <div className="d-flex flex-wrap align-items-center gap-2 small text-body-secondary">
        <CBadge color={color}>{label}</CBadge>
        {(rule.effective_status === 'ACTIVE' || rule.state === 'ENDED') && <span>{STATE_LABELS[rule.state]}</span>}
        <span>{createdText(rule)}</span>
      </div>
      {lostTarget(rule) && (
        <p className="text-warning-emphasis small mt-2 mb-0">Esta regra perdeu um destinatário. Edite-a ou desligue-a.</p>
      )}
      <div className="d-flex flex-wrap gap-1 mt-2">
        {rule.status === 'TO_CONFIRM' && !lostTarget(rule) && action('Confirmar', cilCheckCircle, () => onStatus(rule, 'ACTIVE'))}
        {action(TXT.EDIT, cilPencil, () => onEdit(rule))}
        {action('Copiar', cilCopy, () => onCopy(rule))}
        {rule.status === 'OFF'
          ? action('Ligar', cilMediaPlay, () => onStatus(rule, 'ACTIVE'))
          : action('Desligar', cilMediaPause, () => onStatus(rule, 'OFF'))}
        {action(TXT.REMOVE, cilTrash, () => onDelete(rule), 'danger')}
      </div>
    </li>
  )
}
