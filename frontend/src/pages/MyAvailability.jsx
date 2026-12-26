import { useEffect, useMemo, useState } from 'react'
import { toast } from 'react-hot-toast'
import PageHeader from '../components/PageHeader'
import FeedbackBanner from '../components/FeedbackBanner'
import StatePanel from '../components/StatePanel'
import AvailabilityWorkspace from '../components/AvailabilityWorkspace'
import { AvailabilityBuildingTabs, AvailabilityBuildingsError } from '../components/AvailabilityGrid'
import { useCurrentMember } from '../features/members/data'
import { useBuildings, useTimeslots } from '../features/catalog/data'
import { useMyAvailability, useMyPresence, useSaveAvailability } from '../features/operations/data'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { isApiErrorTransient } from '../utils/apiErrors'
import { TXT } from '../utils/terminology'
import { useAvailabilityDraft } from '../hooks/useAvailabilityDraft'

// The teacher sees the direction rule only when it differs from the default
// (lunch required, no minimum). It is plain text: no editing controls (D13).
const isNonDefaultPresence = (presence) => Boolean(presence)
  && (presence.lunch_required === false || presence.minimum_hours != null)

const hoursLabel = (value) => `${value} hora${value === 1 ? '' : 's'}`

const describePresenceRule = (presence) => {
  const parts = [`hora de almoço ${presence.lunch_required ? 'obrigatória' : 'dispensada'}`]
  if (presence.minimum_hours != null) {
    parts.push(`mínimo de ${hoursLabel(presence.minimum_hours)} por presença`)
    parts.push(`tempo máximo sem aulas de ${hoursLabel(presence.max_gap_hours)}`)
  }
  return `A direção definiu: ${parts.join('; ')}.`
}

const mapAvailabilityApiMessage = (err, context) => {
  const status = err?.response?.status
  if (status === 403) return context === 'load' ? 'Sem permissões para consultar a disponibilidade.' : 'Sem permissões para guardar a disponibilidade desta conta.'
  if (status === 404) return 'Perfil de professor não encontrado nesta escola.'
  if (status === 400) return 'Dados de disponibilidade inválidos. Atualize a página e tente novamente.'
  return context === 'load' ? 'Não foi possível carregar a disponibilidade. Tente novamente.' : 'Não foi possível guardar a disponibilidade. Tente novamente.'
}

export default function MyAvailability({ readOnly = false, allowedActions, warnOnUnsavedChanges = true }) {
  const buildingsQuery = useBuildings()
  const buildings = buildingsQuery.data ?? []
  const gridBuildings = buildings.filter((building) => building.has_own_grid !== false)
  const showBuildingTabs = gridBuildings.length >= 2
  const [selectedBuildingId, setSelectedBuildingId] = useState(null)
  const [dirty, setDirty] = useState(false)
  const activeBuilding = gridBuildings.find((building) => building.id === selectedBuildingId)
    ?? gridBuildings[0]
    ?? null
  const buildingId = showBuildingTabs ? activeBuilding?.id : undefined

  if (buildingsQuery.isLoading) {
    return (
      <div>
        <PageHeader title="Minha disponibilidade" />
        <StatePanel
          state="loading"
          title="A carregar disponibilidade"
          description="Estamos a preparar a grelha de disponibilidade."
        />
      </div>
    )
  }
  if (buildingsQuery.isError) {
    return (
      <div>
        <PageHeader title="Minha disponibilidade" />
        <AvailabilityBuildingsError onRetry={() => { void buildingsQuery.refetch() }} />
      </div>
    )
  }

  return (
    <>
      {showBuildingTabs && (
        <div className="mb-3">
          <AvailabilityBuildingTabs
            buildings={gridBuildings}
            selectedBuildingId={activeBuilding?.id}
            onChange={setSelectedBuildingId}
            disabled={dirty}
            disabledHint={dirty ? 'Guarde primeiro as alterações para mudar de edifício.' : ''}
          />
        </div>
      )}
      <MyAvailabilityEditor
        key={buildingId ?? 'default'}
        buildingId={buildingId}
        readOnly={readOnly}
        allowedActions={allowedActions}
        warnOnUnsavedChanges={warnOnUnsavedChanges}
        onDirtyChange={setDirty}
      />
    </>
  )
}

function MyAvailabilityEditor({
  buildingId,
  readOnly = false,
  allowedActions,
  warnOnUnsavedChanges = true,
  onDirtyChange,
}) {
  const { data: currentMember, isLoading: memberLoading } = useCurrentMember()
  const teacherId = currentMember?.teacher_id
  const [saveError, setSaveError] = useState('')
  const timeslotsQuery = useTimeslots(buildingId ? { buildingId } : undefined)
  const availabilityQuery = useMyAvailability({
    enabled: Boolean(teacherId),
    ...(buildingId ? { buildingId } : {}),
  })
  const presenceQuery = useMyPresence({ enabled: Boolean(teacherId) })
  const saveMutation = useSaveAvailability()
  const attemptScope = useAttemptScope()
  const isTutorial = Array.isArray(allowedActions)
  const canSave = !readOnly && (!isTutorial || allowedActions.includes('UPDATE_AVAILABILITY'))
  const timeslots = useMemo(() => timeslotsQuery.data ?? [], [timeslotsQuery.data])
  const draft = useAvailabilityDraft({
    timeslots,
    availability: availabilityQuery.data,
    kind: 'teacher',
    disabled: !canSave || saveMutation.isPending,
  })
  const { isDirty } = draft

  useEffect(() => {
    onDirtyChange?.(isDirty)
  }, [isDirty, onDirtyChange])

  useEffect(() => {
    const beforeUnload = (event) => {
      if (!warnOnUnsavedChanges || !isDirty) return
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', beforeUnload)
    return () => window.removeEventListener('beforeunload', beforeUnload)
  }, [isDirty, warnOnUnsavedChanges])

  const handleReset = () => {
    setSaveError('')
    draft.reset()
  }

  const handleSave = async () => {
    if (!canSave || !teacherId || !isDirty) return
    setSaveError('')
    const attempt = attemptScope.capture()
    const payload = draft.buildPayload()
    try {
      await saveMutation.mutateAsync({
        teacherId,
        payload,
        ...(buildingId ? { buildingId } : {}),
      })
      if (!attemptScope.isCurrent(attempt)) return
      draft.reset()
      toast.success('Disponibilidade guardada.')
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      const message = mapAvailabilityApiMessage(error, 'save')
      if (isApiErrorTransient(error)) toast.error(message)
      else setSaveError(message)
    }
  }

  const queryError = timeslotsQuery.error || availabilityQuery.error
  if (memberLoading || timeslotsQuery.isLoading || availabilityQuery.isLoading) return <div><PageHeader title="Minha disponibilidade" /><StatePanel state="loading" title="A carregar disponibilidade" description="Estamos a preparar a grelha de disponibilidade." /></div>
  if (!teacherId) return <div><PageHeader title="Minha disponibilidade" /><FeedbackBanner tone="danger">Conta de professor sem perfil associado. Contacte a administração para associar o perfil docente.</FeedbackBanner></div>
  if (queryError) return <div><PageHeader title="Minha disponibilidade" /><StatePanel state="error" title="Não foi possível carregar a grelha" description={mapAvailabilityApiMessage(queryError, 'load')} action={<button type="button" className="btn btn-outline-primary" onClick={() => { void timeslotsQuery.refetch(); void availabilityQuery.refetch() }}>Tentar novamente</button>} /></div>
  if (!timeslots.length) return <div><PageHeader title="Minha disponibilidade" /><StatePanel state="empty" title="A escola ainda não configurou blocos" description="A disponibilidade aparece depois de configurar a grelha horária." /></div>

  return (
    <div data-tutorial-target="availability-workspace">
      <PageHeader title="Minha disponibilidade" description="Escolha uma marca (Aulas, Adicionais ou Cargos) e pinte os blocos. Blocos em branco são horas em que não pode. Pode usar rato, toque ou teclado." />
      {isNonDefaultPresence(presenceQuery.data) && (
        <div className="text-muted mb-3" role="note" aria-label="Regra de presença">
          <p className="mb-0">{describePresenceRule(presenceQuery.data)}</p>
        </div>
      )}
      {saveError && (
        <div className="mb-3"><FeedbackBanner tone="danger">{saveError}</FeedbackBanner></div>
      )}
      <AvailabilityWorkspace
        draft={draft}
        timeslots={timeslots}
        kind="teacher"
        submitted={availabilityQuery.data?.submitted}
        disabled={!canSave || saveMutation.isPending}
        lunchRule={availabilityQuery.data}
      />
      <div className="form-actions mt-4">
        {isDirty && (
          <button type="button" className="btn btn-outline-secondary" onClick={handleReset} disabled={!canSave || saveMutation.isPending}>
            {TXT.DISCARD_CHANGES}
          </button>
        )}
        <button type="button" className="btn btn-primary" onClick={() => { void handleSave() }} disabled={!canSave || !isDirty || draft.isInvalid || saveMutation.isPending}>
          {saveMutation.isPending ? TXT.SAVING : 'Guardar disponibilidade'}
        </button>
      </div>
    </div>
  )
}
