import { useMemo, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton } from '@coreui/react'
import AvailabilityEditorModal from './AvailabilityEditorModal'
import { AvailabilityBuildingTabs, AvailabilityBuildingsErrorDialog } from './AvailabilityGrid'
import ClassAvailabilityCopyView from './ClassAvailabilityCopyView'
import ConfirmationModal from './ConfirmationModal'
import FeedbackBanner from './FeedbackBanner'
import {
  useBuildings,
  useClassAvailability,
  useCopyClassAvailability,
  useSaveClassAvailability,
  useTimeslots,
} from '../features/catalog/data'
import { getApiErrorMessage, isApiErrorTransient } from '../utils/apiErrors'

/**
 * Direção edita a disponibilidade semanal de uma turma.
 * A grelha e a cópia partilham a mesma janela do editor de disponibilidade.
 */
export default function ClassAvailabilityModal({ schoolClass, onDate, onClose }) {
  const classId = schoolClass?.id
  const [view, setView] = useState('grid')
  const [selectedIds, setSelectedIds] = useState([])
  const [copyError, setCopyError] = useState('')
  const [confirmVisible, setConfirmVisible] = useState(false)
  const targetLabel = selectedIds.length === 1 ? 'turma' : 'turmas'
  const buildingsQuery = useBuildings()
  const buildings = buildingsQuery.data ?? []
  const buildingsReady = !buildingsQuery.isLoading && !buildingsQuery.isError
  const gridBuildings = buildings.filter((building) => building.has_own_grid !== false)
  const showBuildingTabs = gridBuildings.length >= 2
  const [selectedBuildingId, setSelectedBuildingId] = useState(null)
  const activeBuilding = gridBuildings.find((building) => building.id === selectedBuildingId)
    ?? gridBuildings[0]
    ?? null
  const buildingId = showBuildingTabs ? activeBuilding?.id : undefined

  const timeslotsQuery = useTimeslots({
    onDate,
    ...(buildingId ? { buildingId } : {}),
    ...(buildingsReady ? {} : { enabled: false }),
  })
  const availabilityQuery = useClassAvailability({
    classId,
    onDate,
    ...(buildingId ? { buildingId } : {}),
    ...(buildingsReady ? {} : { enabled: false }),
  })
  const saveMutation = useSaveClassAvailability()
  const copyMutation = useCopyClassAvailability()
  const timeslots = useMemo(() => timeslotsQuery.data ?? [], [timeslotsQuery.data])

  if (!schoolClass) return null
  if (buildingsQuery.isError) {
    return (
      <AvailabilityBuildingsErrorDialog
        title={`Disponibilidade — ${schoolClass.name}`}
        onRetry={() => { void buildingsQuery.refetch() }}
        onClose={onClose}
      />
    )
  }
  if (buildingsQuery.isLoading) return null

  const selectBuilding = (nextBuildingId) => {
    setSelectedBuildingId(nextBuildingId)
    setView('grid')
    setSelectedIds([])
    setCopyError('')
    setConfirmVisible(false)
  }

  const openCopyView = () => {
    setSelectedIds([])
    setCopyError('')
    setView('copy')
  }

  const backToGrid = () => {
    setConfirmVisible(false)
    setView('grid')
  }

  const toggleTarget = (id) => setSelectedIds((current) => (
    current.includes(id) ? current.filter((value) => value !== id) : [...current, id]
  ))

  const handleCopy = async () => {
    setCopyError('')
    try {
      const result = await copyMutation.mutateAsync({
        classId,
        targetClassIds: selectedIds,
        ...(onDate ? { onDate } : {}),
        ...(buildingId ? { buildingId } : {}),
      })
      const applied = result?.updated_class_ids?.length ?? selectedIds.length
      setConfirmVisible(false)
      setView('grid')
      toast.success(`Disponibilidade aplicada a ${applied} ${applied === 1 ? 'turma' : 'turmas'}.`)
    } catch (error) {
      setConfirmVisible(false)
      const message = getApiErrorMessage(error, 'Não foi possível aplicar a disponibilidade.')
      if (isApiErrorTransient(error)) toast.error(message)
      else setCopyError(message)
    }
  }

  const copyBody = view === 'copy' ? (
    <>
      {copyError && <div className="mb-3"><FeedbackBanner tone="danger">{copyError}</FeedbackBanner></div>}
      <ClassAvailabilityCopyView
        originClassId={classId}
        selectedIds={selectedIds}
        onToggle={toggleTarget}
      />
      <ConfirmationModal
        visible={confirmVisible}
        onClose={() => setConfirmVisible(false)}
        onConfirm={() => { void handleCopy() }}
        title="Aplicar disponibilidade"
        message={`Vai substituir a disponibilidade de ${selectedIds.length} ${targetLabel} pela grelha de ${schoolClass.name}.`}
        confirmText="Aplicar"
        variant="primary"
        isLoading={copyMutation.isPending}
        pendingText="A aplicar…"
      />
    </>
  ) : null

  const copyFooter = view === 'copy' ? (
    <>
      <CButton color="secondary" variant="outline" onClick={backToGrid} disabled={copyMutation.isPending}>
        Voltar
      </CButton>
      <CButton
        color="primary"
        onClick={() => setConfirmVisible(true)}
        disabled={selectedIds.length === 0 || copyMutation.isPending}
      >
        Aplicar a {selectedIds.length} {targetLabel}
      </CButton>
    </>
  ) : null

  const savingBuilding = saveMutation.isPending || copyMutation.isPending

  return (
    <AvailabilityEditorModal
      key={buildingId ?? 'default'}
      title={`Disponibilidade — ${schoolClass.name}`}
      intro="Os alunos não usam a aplicação. Esta grelha só afeta os horários gerados a partir de agora."
      onDate={onDate}
      timeslots={timeslots}
      availability={availabilityQuery.data}
      kind="class"
      isLoading={timeslotsQuery.isLoading || availabilityQuery.isLoading}
      isError={Boolean(timeslotsQuery.error || availabilityQuery.error)}
      isSaving={saveMutation.isPending}
      successMessage="Disponibilidade da turma guardada."
      buildingTabs={showBuildingTabs ? ({ isDirty }) => (
        <AvailabilityBuildingTabs
          buildings={gridBuildings}
          selectedBuildingId={activeBuilding?.id}
          onChange={selectBuilding}
          disabled={isDirty || savingBuilding}
          disabledHint={isDirty ? 'Guarde primeiro as alterações para mudar de edifício.' : ''}
        />
      ) : undefined}
      onSave={(payload) => saveMutation.mutateAsync({
        classId,
        payload,
        ...(onDate ? { onDate } : {}),
        ...(buildingId ? { buildingId } : {}),
      })}
      onClose={copyMutation.isPending ? undefined : onClose}
      footerStart={({ isDirty }) => (
        <>
          <CButton
            color="secondary"
            variant="outline"
            onClick={openCopyView}
            disabled={isDirty}
            aria-describedby={isDirty ? 'class-availability-copy-hint' : undefined}
          >
            Aplicar a outras turmas…
          </CButton>
          {isDirty && (
            <span id="class-availability-copy-hint" className="small text-muted">
              Guarde primeiro as alterações.
            </span>
          )}
        </>
      )}
      bodyOverride={copyBody}
      footerOverride={copyFooter}
    />
  )
}
