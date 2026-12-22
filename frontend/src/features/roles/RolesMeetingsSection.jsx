import { useMemo } from 'react'
import { useBuildings } from '../catalog/data'
import { useTeachers } from '../members/data'
import {
  useMeetings,
  useRoleSettings,
  useRoleTypes,
} from './data'
import MeetingsSection from './MeetingsSection'
import RoleSettingsSection from './RoleSettingsSection'
import RoleTypesSection from './RoleTypesSection'

export default function RolesMeetingsSection() {
  const roleTypesQuery = useRoleTypes()
  const roleSettingsQuery = useRoleSettings()
  const meetingsQuery = useMeetings()
  const buildingsQuery = useBuildings()
  const teachersQuery = useTeachers()

  const roleTypes = roleTypesQuery.data ?? []
  const teachers = useMemo(
    () => [...(teachersQuery.data ?? [])].sort((left, right) => left.name.localeCompare(right.name)),
    [teachersQuery.data],
  )

  return (
    <div className="d-grid gap-5">
      <RoleTypesSection
        roleTypes={roleTypes}
        isLoading={roleTypesQuery.isLoading}
        isError={roleTypesQuery.isError}
        error={roleTypesQuery.error}
        refetch={roleTypesQuery.refetch}
      />
      <RoleSettingsSection
        settings={roleSettingsQuery.data}
        isLoading={roleSettingsQuery.isLoading}
        isError={roleSettingsQuery.isError}
        error={roleSettingsQuery.error}
        refetch={roleSettingsQuery.refetch}
      />
      <MeetingsSection
        meetings={meetingsQuery.data ?? []}
        roleTypes={roleTypes}
        buildings={buildingsQuery.data ?? []}
        teachers={teachers}
        isLoading={meetingsQuery.isLoading}
        isError={meetingsQuery.isError}
        error={meetingsQuery.error}
        refetch={meetingsQuery.refetch}
      />
    </div>
  )
}
