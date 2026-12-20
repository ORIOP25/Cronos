import AvailabilityGrid from './AvailabilityGrid'
import AvailabilityToolbar from './AvailabilityToolbar'
import { AlternationControls, LunchPerDay } from './TeacherAvailabilityOptions'

/**
 * Toolbar, grid and (teachers only) alternation and lunch of one availability draft.
 * `submitted === false` means no proposal yet: the resource is available at any hour.
 */
export default function AvailabilityWorkspace({ draft, timeslots, kind, submitted, disabled, lunchRule, toolbarChildren }) {
  const isTeacher = kind === 'teacher'
  const grid = (
    <AvailabilityGrid
      timeslots={timeslots}
      availabilityMap={draft.draftMap}
      onChange={draft.handleGridChange}
      selectedMode={draft.selectedScore}
      onFillDay={draft.fillDay}
      disabled={disabled}
    />
  )
  return (
    <>
      {submitted === false && (
        <p className="small text-muted" role="note">
          Sem proposta: disponível a qualquer hora. Ao guardar a grelha, passa a valer só o que estiver marcado.
        </p>
      )}
      {isTeacher && <AlternationControls draft={draft} disabled={disabled} />}
      <AvailabilityToolbar
        selectedScore={draft.selectedScore}
        onSelect={draft.setSelectedScore}
        changedCount={draft.changedCount}
        disabled={disabled}
        includeCargos={isTeacher}
      >
        {toolbarChildren}
      </AvailabilityToolbar>
      {isTeacher && draft.alternationStart !== null
        ? <div role="tabpanel" aria-label={`Semana ${draft.week}`}>{grid}</div>
        : grid}
      {isTeacher && <LunchPerDay draft={draft} timeslots={timeslots} disabled={disabled} settings={lunchRule} />}
    </>
  )
}
