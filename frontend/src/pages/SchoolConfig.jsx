import { useState } from 'react'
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
  { key: 'public-timetable', label: 'Horário público', heading: 'Horário público', component: PublicTimetableSection },
]

const SchoolConfig = () => {
  const { organization } = useOrganization()
  const [activeTab, setActiveTab] = useState('settings')
  const activeSection = TAB_DEFINITIONS.find((tab) => tab.key === activeTab) ?? TAB_DEFINITIONS[0]
  const ActiveSection = activeSection.component

  return (
    <div>
      <PageHeader title="Configuração" context={organization?.name} />
      <CTabs activeItemKey={activeTab} onChange={setActiveTab}>
        <CTabList variant="tabs" className="mb-4">
          {TAB_DEFINITIONS.map((tab) => (
            <CTab key={tab.key} itemKey={tab.key}>{tab.label}</CTab>
          ))}
        </CTabList>
        <CCard className="border-0 shadow-sm">
          <CCardHeader className="bg-white fw-bold py-3">{activeSection.heading}</CCardHeader>
          <CCardBody className="p-4"><ActiveSection /></CCardBody>
        </CCard>
      </CTabs>
    </div>
  )
}

export default SchoolConfig
