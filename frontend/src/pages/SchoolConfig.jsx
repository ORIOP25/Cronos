import { useSearchParams } from 'react-router-dom'
import {
  CCard,
  CCardBody,
  CCardHeader,
  CTab,
  CTabList,
  CTabs,
} from '@coreui/react'
import { useOrganization } from '@clerk/react'
import PageHeader from '../components/PageHeader'
import ClassHoursSection from '../features/schoolConfig/ClassHoursSection'
import LessonSwitchesSection from '../features/schoolConfig/LessonSwitchesSection'
import PublicationSection from '../features/schoolConfig/PublicationSection'
import EschoolingSection from '../features/schoolConfig/EschoolingSection'
import FreeRoomsSection from '../features/schoolConfig/FreeRoomsSection'
import PublicTimetableSection from '../features/schoolConfig/PublicTimetableSection'
import SchedulePrioritiesSection from '../features/schoolConfig/SchedulePrioritiesSection'
import RolesMeetingsSection from '../features/roles/RolesMeetingsSection'
import {
  CalendarSection,
  GridSection,
  RoomTypesSection,
  SettingsSection,
} from '../features/schoolConfig/SchoolConfigSections'

const TAB_DEFINITIONS = [
  { key: 'settings', label: 'Período letivo', heading: 'Definição do período letivo', component: SettingsSection },
  { key: 'calendar', label: 'Calendário e interrupções', heading: 'Calendário e interrupções', component: CalendarSection },
  { key: 'grid', label: 'Grelha horária', heading: 'Definição da grelha horária', component: GridSection },
  { key: 'class-hours', label: 'Horas das turmas', heading: 'Horas das turmas', component: ClassHoursSection },
  { key: 'room-types', label: 'Tipos de sala', heading: 'Tipos de sala', component: RoomTypesSection },
  { key: 'roles', label: 'Cargos e reuniões', heading: 'Cargos e reuniões', component: RolesMeetingsSection },
  { key: 'priorities', label: 'Prioridades do horário', heading: 'Prioridades do horário', component: SchedulePrioritiesSection },
  { key: 'lesson-switches', label: 'Sumários e aprovação', heading: 'Sumários e aprovação de aulas', component: LessonSwitchesSection },
  { key: 'publication', label: 'Publicar por períodos', heading: 'Publicar por períodos', component: PublicationSection },
  { key: 'eschooling', label: 'eSchooling', heading: 'Passar horários para o eSchooling', component: EschoolingSection },
  { key: 'public-timetable', label: 'Horário público', heading: 'Horário público', component: PublicTimetableSection },
  { key: 'free-rooms', label: 'Salas livres', heading: 'Salas livres', component: FreeRoomsSection },
]
const TAB_KEYS = new Set(TAB_DEFINITIONS.map((tab) => tab.key))
const DEFAULT_TAB = 'settings'

const SchoolConfig = () => {
  const { organization } = useOrganization()
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedTab = searchParams.get('tab')
  const activeTab = TAB_KEYS.has(requestedTab) ? requestedTab : DEFAULT_TAB
  const activeSection = TAB_DEFINITIONS.find((tab) => tab.key === activeTab) ?? TAB_DEFINITIONS[0]
  const ActiveSection = activeSection.component

  const handleTabChange = (tab) => {
    if (!TAB_KEYS.has(tab)) return
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous)
      if (tab === DEFAULT_TAB) next.delete('tab')
      else next.set('tab', tab)
      return next
    })
  }

  return (
    <div>
      <PageHeader title="Configuração" context={organization?.name} />
      <CTabs activeItemKey={activeTab} onChange={handleTabChange}>
        <CTabList variant="tabs" className="mb-4">
          {TAB_DEFINITIONS.map((tab) => (
            <CTab key={tab.key} itemKey={tab.key}>{tab.label}</CTab>
          ))}
        </CTabList>
        <CCard className="border-0 shadow-sm">
          <CCardHeader className="fw-bold py-3">
            <h2 className="h6 mb-0">{activeSection.heading}</h2>
          </CCardHeader>
          <CCardBody className="p-4"><ActiveSection /></CCardBody>
        </CCard>
      </CTabs>
    </div>
  )
}

export default SchoolConfig
