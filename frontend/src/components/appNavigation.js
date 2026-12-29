import {
  cilAccountLogout,
  cilCalendar,
  cilChartLine,
  cilChartPie,
  cilCheckCircle,
  cilCloudDownload,
  cilEducation,
  cilLibrary,
  cilList,
  cilPeople,
  cilRoom,
  cilSettings,
  cilSpeedometer,
  cilUser,
} from '@coreui/icons'
import { ROUTE_MY_SCHEDULES } from '../roleAccess'

export const ADMIN_NAVIGATION = Object.freeze([
  { path: '/dashboard', label: 'Painel', icon: cilSpeedometer },
  { path: '/schedules', label: 'Horários', icon: cilCalendar },
  { path: '/progression', label: 'Progressão', icon: cilChartLine },
  { path: '/absences', label: 'Faltas', icon: cilCheckCircle },
  { path: '/lesson-approvals', label: 'Aprovação de aulas', icon: cilCalendar },
  { path: '/exports', label: 'Exportar', icon: cilCloudDownload },
  { section: 'Pedagogia' },
  { path: '/courses', label: 'Cursos', icon: cilEducation },
  { path: '/members', label: 'Equipa', icon: cilPeople },
  { path: '/subjects', label: 'Disciplinas', icon: cilLibrary },
  { section: 'Escola' },
  { path: '/rooms', label: 'Salas', icon: cilRoom },
  { path: '/school-rules', label: 'Regras', icon: cilList },
  { path: '/config', label: 'Configuração', icon: cilSettings },
])

/** Hides the approvals entry when the school turned lesson approval off. */
export function visibleNavigation(items, { lessonApprovalEnabled = true } = {}) {
  return items.filter((item) => lessonApprovalEnabled || item.path !== '/lesson-approvals')
}

export const TEACHER_NAVIGATION = Object.freeze([
  { path: '/my-availability', label: 'Minha disponibilidade', icon: cilUser },
  { path: ROUTE_MY_SCHEDULES, label: 'Meus horários', icon: cilCalendar },
  { path: '/my-progress', label: 'Meu progresso', icon: cilChartPie },
])

export const SIGN_OUT_ICON = cilAccountLogout
