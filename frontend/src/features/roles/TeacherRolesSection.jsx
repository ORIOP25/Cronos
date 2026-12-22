import { useMemo, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import {
  CBadge,
  CButton,
  CFormCheck,
  CFormInput,
  CFormSelect,
  CSpinner,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilPlus, cilTrash } from '@coreui/icons'
import { DAY_LABELS } from '../../constants'
import { normalizeTimeLabel } from '../../utils/formatUtils'
import { TXT } from '../../utils/terminology'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import ConfirmationModal from '../../components/ConfirmationModal'
import FeedbackBanner from '../../components/FeedbackBanner'
import { AvailabilityBuildingTabs } from '../../components/AvailabilityGrid'
import { useBuildings, useClasses, useCourses, useTimeslots } from '../catalog/data'
import { useTeacherAvailability } from '../operations/data'
import {
  useCreateTeacherRole,
  useDeleteTeacherRole,
  useRoleSettings,
  useRoleTypes,
  useTeacherRoles,
  useUpdateTeacherRole,
} from './data'
import { getRoleErrorMessage } from './errors'

const HOURS_FORMAT = new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 2 })

const hoursFromMinutes = (minutes) => (Number(minutes) || 0) / 60
const formatHours = (hours) => HOURS_FORMAT.format(hours)

function hoursInputFromMinutes(minutes) {
  const hours = hoursFromMinutes(minutes)
  return Number.isInteger(hours) ? String(hours) : String(Number(hours.toFixed(2)))
}

const slotKey = (week, timeslotId) => `${week}:${timeslotId}`

function slotLabel(timeslot, week, showWeek, buildingName) {
  const day = DAY_LABELS[timeslot.day_of_week] ?? `Dia ${Number(timeslot.day_of_week) + 1}`
  const range = `${day} ${normalizeTimeLabel(timeslot.start_time)}–${normalizeTimeLabel(timeslot.end_time)}`
  const label = buildingName ? `${buildingName} · ${range}` : range
  return showWeek ? `Semana ${week} · ${label}` : label
}

function missingSlotLabel(timeslotId, week, showWeek) {
  const range = `Bloco ${timeslotId} (não carregado)`
  return showWeek ? `Semana ${week} · ${range}` : range
}

const emptyForm = () => ({
  roleTypeId: '',
  hoursPerYear: '',
  protected: false,
  classId: '',
  courseId: '',
  slots: {},
})

const formFromRole = (role) => ({
  roleTypeId: String(role.role_type_id ?? ''),
  hoursPerYear: hoursInputFromMinutes(role.annual_minutes),
  protected: Boolean(role.protected),
  classId: role.class_id ? String(role.class_id) : '',
  courseId: role.course_id ? String(role.course_id) : '',
  slots: Object.fromEntries(
    (role.slots ?? []).map((slot) => [slotKey(slot.week ?? 1, slot.timeslot_id), true]),
  ),
})

function rolePayload(form, editingRole = null) {
  const hours = Number(String(form.hoursPerYear).replace(',', '.'))
  const slots = form.protected
    ? Object.keys(form.slots)
      .filter((key) => form.slots[key])
      .map((key) => {
        const [week, timeslotId] = key.split(':').map(Number)
        return { timeslot_id: timeslotId, week }
      })
      .sort((left, right) => left.week - right.week || left.timeslot_id - right.timeslot_id)
    : []
  const payload = {
    role_type_id: Number(form.roleTypeId),
    annual_minutes: Math.round(hours * 60),
    protected: Boolean(form.protected),
    slots,
  }
  const classId = form.classId ? Number(form.classId) : null
  const courseId = form.courseId ? Number(form.courseId) : null
  if (!editingRole) {
    return { ...payload, class_id: classId, course_id: courseId }
  }
  if (classId !== (editingRole.class_id ?? null)) payload.class_id = classId
  if (courseId !== (editingRole.course_id ?? null)) payload.course_id = courseId
  return payload
}

function validateRoleForm(form) {
  if (!form.roleTypeId) return 'Escolha o tipo de cargo.'
  const hours = Number(String(form.hoursPerYear).replace(',', '.'))
  if (!Number.isFinite(hours) || hours <= 0 || Math.round(hours * 60) <= 0) {
    return 'Indique as horas por ano.'
  }
  return ''
}

/**
 * Secção "Cargos" do modal do membro. As horas são escritas por ano e a API
 * guarda minutos anuais; as horas por semana derivam das semanas por ano.
 */
export default function TeacherRolesSection({ teacherId, canEdit = false }) {
  const rolesQuery = useTeacherRoles(teacherId)
  const roleTypesQuery = useRoleTypes({ enabled: Boolean(teacherId) })
  const settingsQuery = useRoleSettings({ enabled: Boolean(teacherId) })
  const classesQuery = useClasses({ enabled: Boolean(teacherId) })
  const coursesQuery = useCourses()
  const buildingsQuery = useBuildings()
  const buildings = useMemo(() => buildingsQuery.data ?? [], [buildingsQuery.data])
  const gridBuildings = useMemo(
    () => buildings.filter((building) => building.has_own_grid !== false),
    [buildings],
  )
  const showBuildingTabs = gridBuildings.length >= 2
  const buildingsReady = !buildingsQuery.isLoading && !buildingsQuery.isError
  const [selectedBuildingId, setSelectedBuildingId] = useState(null)
  const activeBuilding = gridBuildings.find((building) => building.id === selectedBuildingId)
    ?? gridBuildings[0]
    ?? null
  const buildingId = showBuildingTabs ? activeBuilding?.id : undefined
  const timeslotsQuery = useTimeslots({
    ...(buildingId ? { buildingId } : {}),
    enabled: Boolean(teacherId) && canEdit && buildingsReady,
  })
  const availabilityQuery = useTeacherAvailability({
    teacherId,
    enabled: Boolean(teacherId) && canEdit,
  })
  const createMutation = useCreateTeacherRole()
  const updateMutation = useUpdateTeacherRole()
  const deleteMutation = useDeleteTeacherRole()
  const attemptScope = useAttemptScope()
  const busyRef = useRef(false)

  const [form, setForm] = useState(null)
  const [editingRole, setEditingRole] = useState(null)
  const [formError, setFormError] = useState('')
  const [listError, setListError] = useState('')
  const [deleteTarget, setDeleteTarget] = useState(null)
  // Slots of buildings already left, so a saved slot keeps its real label.
  const [seenSlots, setSeenSlots] = useState({})

  const roles = rolesQuery.data ?? []
  const roleTypes = useMemo(
    () => (roleTypesQuery.data ?? []).filter((roleType) => !roleType.is_archived),
    [roleTypesQuery.data],
  )
  const classes = useMemo(() => classesQuery.data ?? [], [classesQuery.data])
  const courses = useMemo(() => coursesQuery.data ?? [], [coursesQuery.data])
  const activeClasses = useMemo(() => classes.filter((item) => !item.is_archived), [classes])
  const activeCourses = useMemo(() => courses.filter((item) => !item.is_archived), [courses])
  const timeslots = useMemo(
    () => [...(timeslotsQuery.data ?? [])].sort((left, right) => (
      left.day_of_week - right.day_of_week
      || normalizeTimeLabel(left.start_time).localeCompare(normalizeTimeLabel(right.start_time))
      || left.id - right.id
    )),
    [timeslotsQuery.data],
  )
  const loadedSlotIds = useMemo(() => new Set(timeslots.map((timeslot) => timeslot.id)), [timeslots])
  const unloadedSlotsByWeek = useMemo(() => {
    const byWeek = {}
    Object.keys(form?.slots ?? {}).forEach((key) => {
      if (!form.slots[key]) return
      const [week, timeslotId] = key.split(':').map(Number)
      if (loadedSlotIds.has(timeslotId)) return
      byWeek[week] ??= []
      byWeek[week].push(timeslotId)
    })
    Object.values(byWeek).forEach((ids) => ids.sort((left, right) => left - right))
    return byWeek
  }, [form, loadedSlotIds])
  const weeksPerYear = settingsQuery.data?.role_weeks_per_year ?? 40
  const alternating = Boolean(availabilityQuery.data?.alternation_start)
  const roleHasWeekTwo = editingRole?.slots?.some((slot) => (slot.week ?? 1) === 2) ?? false
  const weeks = alternating || roleHasWeekTwo ? [1, 2] : [1]
  const showWeek = weeks.length > 1
  const isSaving = createMutation.isPending || updateMutation.isPending || deleteMutation.isPending

  const selectBuilding = (nextBuildingId) => {
    setSeenSlots((current) => ({
      ...current,
      ...Object.fromEntries(timeslots.map((timeslot) => [
        timeslot.id,
        { timeslot, buildingName: activeBuilding?.name },
      ])),
    }))
    setSelectedBuildingId(nextBuildingId)
  }

  const openCreateForm = () => {
    setFormError('')
    setListError('')
    setEditingRole(null)
    setForm(emptyForm())
  }

  const openEditForm = (role) => {
    setFormError('')
    setListError('')
    setEditingRole(role)
    setForm(formFromRole(role))
  }

  const closeForm = () => {
    if (isSaving) return
    setForm(null)
    setEditingRole(null)
    setFormError('')
  }

  const submitForm = async (event) => {
    event.preventDefault()
    if (!canEdit || !form || busyRef.current || isSaving) return
    const validation = validateRoleForm(form)
    if (validation) {
      setFormError(validation)
      return
    }
    const payload = rolePayload(form, editingRole)
    const attempt = attemptScope.capture()
    busyRef.current = true
    setFormError('')
    setListError('')
    try {
      if (editingRole) {
        await updateMutation.mutateAsync({ teacherId, roleId: editingRole.id, payload })
      } else {
        await createMutation.mutateAsync({ teacherId, payload })
      }
      if (!attemptScope.isCurrent(attempt)) return
      toast.success(editingRole ? 'Cargo atualizado.' : 'Cargo adicionado.')
      setForm(null)
      setEditingRole(null)
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setFormError(getRoleErrorMessage(error, 'Não foi possível guardar o cargo.'))
    } finally {
      busyRef.current = false
    }
  }

  const confirmRemove = async () => {
    if (!deleteTarget || busyRef.current || isSaving) return
    const attempt = attemptScope.capture()
    busyRef.current = true
    setListError('')
    try {
      await deleteMutation.mutateAsync({ teacherId, roleId: deleteTarget.id })
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Cargo removido.')
      if (editingRole?.id === deleteTarget.id) {
        setForm(null)
        setEditingRole(null)
      }
      setDeleteTarget(null)
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setDeleteTarget(null)
      setListError(getRoleErrorMessage(error, 'Não foi possível remover o cargo.'))
    } finally {
      busyRef.current = false
    }
  }

  const roleNameOf = (role) => role.role_type_name
    ?? roleTypes.find((roleType) => roleType.id === role.role_type_id)?.name
    ?? 'Cargo'

  const linkLabelOf = (role) => {
    const linkedClass = role.class_id ? activeClasses.find((item) => item.id === role.class_id) : null
    const linkedCourse = role.course_id ? activeCourses.find((item) => item.id === role.course_id) : null
    const parts = [
      role.class_id ? (linkedClass ? `Turma ${linkedClass.name}` : 'Turma arquivada') : '',
      role.course_id ? (linkedCourse ? `Curso ${linkedCourse.name}` : 'Curso arquivado') : '',
    ].filter(Boolean)
    return parts.length ? parts.join(' · ') : 'Sem turma nem curso'
  }

  let listContent
  if (rolesQuery.isLoading) {
    listContent = <p className="text-muted small mb-0" role="status">A carregar cargos…</p>
  } else if (rolesQuery.isError) {
    listContent = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => rolesQuery.refetch()}>Tentar novamente</CButton>}
      >
        Não foi possível carregar os cargos deste professor.
      </FeedbackBanner>
    )
  } else if (roles.length === 0) {
    listContent = <p className="text-muted small mb-0">Sem cargos registados para este professor.</p>
  } else {
    listContent = (
      <div className="table-responsive">
        <table className="table align-middle mb-0">
          <thead>
            <tr>
              <th>Tipo</th>
              <th>Horas</th>
              <th>Proteção</th>
              <th>Turma ou curso</th>
              {canEdit && <th className="text-end">Ações</th>}
            </tr>
          </thead>
          <tbody>
            {roles.map((role) => {
              const name = roleNameOf(role)
              const annualHours = hoursFromMinutes(role.annual_minutes)
              const weeklyHours = annualHours / weeksPerYear
              return (
                <tr key={role.id}>
                  <td className="fw-semibold">{name}</td>
                  <td>
                    <span>{`${formatHours(annualHours)} h por ano`}</span>
                    <span className="text-muted">{` · ${formatHours(weeklyHours)} h por semana`}</span>
                  </td>
                  <td>
                    <CBadge color={role.protected ? 'dark' : 'secondary'}>
                      {role.protected ? 'Protegido' : 'Não protegido'}
                    </CBadge>
                  </td>
                  <td>{linkLabelOf(role)}</td>
                  {canEdit && (
                    <td className="text-end text-nowrap">
                      <CButton
                        type="button"
                        color="primary"
                        variant="ghost"
                        size="sm"
                        aria-label={`Editar cargo ${name}`}
                        title={TXT.EDIT}
                        disabled={isSaving}
                        onClick={() => openEditForm(role)}
                      >
                        <CIcon icon={cilPencil} />
                      </CButton>
                      <CButton
                        type="button"
                        color="danger"
                        variant="ghost"
                        size="sm"
                        aria-label={`Remover cargo ${name}`}
                        title={TXT.REMOVE}
                        disabled={isSaving}
                        onClick={() => setDeleteTarget(role)}
                      >
                        <CIcon icon={cilTrash} />
                      </CButton>
                    </td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    )
  }

  return (
    <section className="border rounded p-3" aria-labelledby={`teacher-roles-title-${teacherId}`}>
      <div className="d-flex justify-content-between align-items-center gap-2 mb-2">
        <h5 id={`teacher-roles-title-${teacherId}`} className="h6 fw-bold mb-0">Cargos</h5>
        {canEdit && (
          <CButton
            type="button"
            color="primary"
            variant="outline"
            size="sm"
            disabled={isSaving || form !== null}
            onClick={openCreateForm}
          >
            <CIcon icon={cilPlus} className="me-1" />
            Adicionar cargo
          </CButton>
        )}
      </div>
      <p className="small text-muted mb-3">
        As horas de cargo nunca contam como aulas. As horas por semana resultam das horas por ano divididas pelas semanas por ano da escola.
      </p>

      {listError && <div className="mb-3"><FeedbackBanner tone="danger">{listError}</FeedbackBanner></div>}
      {listContent}

      {form !== null && (
        <form className="mt-3 border-top pt-3" onSubmit={submitForm} aria-label={editingRole ? 'Editar cargo' : 'Novo cargo'}>
          <h6 className="fw-bold mb-3">{editingRole ? 'Editar cargo' : 'Novo cargo'}</h6>
          <div className="row g-3">
            <div className="col-md-6">
              <CFormSelect
                id={`teacher-role-type-${teacherId}`}
                label="Tipo de cargo"
                value={form.roleTypeId}
                disabled={isSaving}
                onChange={(event) => setForm((current) => ({ ...current, roleTypeId: event.target.value }))}
              >
                <option value="">Selecione o tipo de cargo</option>
                {roleTypes.map((roleType) => (
                  <option key={roleType.id} value={String(roleType.id)}>{roleType.name}</option>
                ))}
              </CFormSelect>
            </div>
            <div className="col-md-3">
              <CFormInput
                id={`teacher-role-hours-${teacherId}`}
                label="Horas por ano"
                type="number"
                min="0.25"
                step="any"
                value={form.hoursPerYear}
                disabled={isSaving}
                onChange={(event) => setForm((current) => ({ ...current, hoursPerYear: event.target.value }))}
              />
            </div>
            <div className="col-md-3">
              <CFormSelect
                id={`teacher-role-class-${teacherId}`}
                label="Turma"
                value={form.classId}
                disabled={isSaving}
                onChange={(event) => setForm((current) => ({ ...current, classId: event.target.value }))}
              >
                <option value="">Sem turma</option>
                {activeClasses.map((item) => (
                  <option key={item.id} value={String(item.id)}>{item.name}</option>
                ))}
                {form.classId && !activeClasses.some((item) => String(item.id) === form.classId) && (
                  <option value={form.classId}>Turma arquivada</option>
                )}
              </CFormSelect>
            </div>
            <div className="col-md-3">
              <CFormSelect
                id={`teacher-role-course-${teacherId}`}
                label="Curso"
                value={form.courseId}
                disabled={isSaving}
                onChange={(event) => setForm((current) => ({ ...current, courseId: event.target.value }))}
              >
                <option value="">Sem curso</option>
                {activeCourses.map((item) => (
                  <option key={item.id} value={String(item.id)}>{item.name}</option>
                ))}
                {form.courseId && !activeCourses.some((item) => String(item.id) === form.courseId) && (
                  <option value={form.courseId}>Curso arquivado</option>
                )}
              </CFormSelect>
            </div>
            <div className="col-12">
              <CFormCheck
                id={`teacher-role-protected-${teacherId}`}
                label="Protegido"
                checked={form.protected}
                disabled={isSaving}
                onChange={(event) => setForm((current) => ({ ...current, protected: event.target.checked }))}
              />
              <div className="form-text">
                Um cargo protegido ocupa sempre os horários escolhidos; nenhuma aula é marcada nesses blocos.
              </div>
            </div>
            {form.protected && (
              <div className="col-12">
                <fieldset className="border rounded p-2 m-0" aria-label="Horários do cargo">
                  <legend className="fs-6 fw-semibold px-2 mb-1">Horários do cargo</legend>
                  {buildingsQuery.isError && (
                    <FeedbackBanner tone="warning">Não foi possível carregar os edifícios.</FeedbackBanner>
                  )}
                  {showBuildingTabs && (
                    <AvailabilityBuildingTabs
                      buildings={gridBuildings}
                      selectedBuildingId={activeBuilding?.id}
                      onChange={selectBuilding}
                      disabled={isSaving}
                    />
                  )}
                  {(buildingsQuery.isLoading || timeslotsQuery.isLoading) && (
                    <p className="small text-muted mb-1" role="status">A carregar os blocos horários…</p>
                  )}
                  {timeslotsQuery.isError && (
                    <FeedbackBanner tone="warning">Não foi possível carregar os blocos horários.</FeedbackBanner>
                  )}
                  {!buildingsQuery.isLoading && !timeslotsQuery.isLoading && !timeslotsQuery.isError && timeslots.length === 0 && (
                    <p className="small text-muted mb-0">A escola ainda não tem blocos horários definidos.</p>
                  )}
                  {weeks.map((week) => (
                    <div key={week} className="mb-2">
                      {showWeek && <div className="fw-semibold small mb-1">{`Semana ${week}`}</div>}
                      <div className="d-flex flex-wrap gap-3">
                        {timeslots.map((timeslot) => {
                          const key = slotKey(week, timeslot.id)
                          const id = `teacher-role-${teacherId}-slot-${week}-${timeslot.id}`
                          return (
                            <CFormCheck
                              key={id}
                              id={id}
                              label={slotLabel(timeslot, week, showWeek)}
                              checked={Boolean(form.slots[key])}
                              disabled={isSaving}
                              onChange={(event) => setForm((current) => {
                                const slots = { ...current.slots }
                                if (event.target.checked) slots[key] = true
                                else delete slots[key]
                                return { ...current, slots }
                              })}
                            />
                          )
                        })}
                        {(unloadedSlotsByWeek[week] ?? []).map((timeslotId) => {
                          const key = slotKey(week, timeslotId)
                          const id = `teacher-role-${teacherId}-slot-${week}-${timeslotId}`
                          const seen = seenSlots[timeslotId]
                          return (
                            <CFormCheck
                              key={id}
                              id={id}
                              label={seen
                                ? slotLabel(seen.timeslot, week, showWeek, seen.buildingName)
                                : missingSlotLabel(timeslotId, week, showWeek)}
                              checked={Boolean(form.slots[key])}
                              disabled={isSaving}
                              onChange={(event) => setForm((current) => {
                                const slots = { ...current.slots }
                                if (event.target.checked) slots[key] = true
                                else delete slots[key]
                                return { ...current, slots }
                              })}
                            />
                          )
                        })}
                      </div>
                    </div>
                  ))}
                </fieldset>
              </div>
            )}
          </div>
          {formError && <div className="mt-3"><FeedbackBanner tone="danger">{formError}</FeedbackBanner></div>}
          <div className="d-flex gap-2 mt-3">
            <CButton type="submit" color="primary" disabled={isSaving}>
              {isSaving && <CSpinner size="sm" className="me-1" />}
              {isSaving ? 'A guardar…' : 'Guardar cargo'}
            </CButton>
            <CButton type="button" color="secondary" variant="outline" onClick={closeForm} disabled={isSaving}>
              {TXT.CANCEL}
            </CButton>
          </div>
        </form>
      )}

      <ConfirmationModal
        visible={deleteTarget !== null}
        onClose={() => { if (!deleteMutation.isPending) setDeleteTarget(null) }}
        onConfirm={() => { void confirmRemove() }}
        title="Remover cargo"
        message={deleteTarget ? `Remover o cargo “${roleNameOf(deleteTarget)}” deste professor? As horas deixam de contar no horário.` : ''}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        isLoading={deleteMutation.isPending}
      />
    </section>
  )
}
