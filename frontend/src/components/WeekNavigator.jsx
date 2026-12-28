import { CButton } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilArrowLeft, cilArrowRight } from '@coreui/icons'
import { addDays, formatWeekRange, getCurrentWeekMonday } from '../utils/formatUtils'

const WeekNavigator = ({ value, onChange, min = '', max = '' }) => (
  <div role="group" className="d-flex align-items-center gap-2" aria-label="Navegação semanal">
    <CButton color="secondary" variant="outline" size="sm" onClick={() => onChange(addDays(value, -7))} disabled={Boolean(min) && value <= min} aria-label="Semana anterior"><CIcon icon={cilArrowLeft} /></CButton>
    <span className="small fw-semibold text-center" style={{ minWidth: 'min(200px, 38vw)' }}>{formatWeekRange(value)}</span>
    <CButton color="secondary" variant="outline" size="sm" onClick={() => onChange(addDays(value, 7))} disabled={Boolean(max) && value >= max} aria-label="Próxima semana"><CIcon icon={cilArrowRight} /></CButton>
    <CButton color="secondary" variant="outline" size="sm" onClick={() => onChange(getCurrentWeekMonday())}>Hoje</CButton>
  </div>
)

export default WeekNavigator
