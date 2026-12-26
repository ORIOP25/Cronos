import { AVAILABILITY_SCORES, markInfo } from '../constants'

const { AULAS, ADICIONAIS, CARGOS, BLANK } = AVAILABILITY_SCORES

/** Cargos só existe nas grelhas dos professores. */
export default function AvailabilityToolbar({ selectedScore, onSelect, changedCount, disabled, includeCargos = false, children }) {
  const toolScores = includeCargos ? [AULAS, ADICIONAIS, CARGOS, BLANK] : [AULAS, ADICIONAIS, BLANK]
  return (
    <div className="availability-toolbar" role="toolbar" aria-label="Ferramentas de disponibilidade">
      <div className="availability-toolbar__tools">
        {toolScores.map((score) => {
          const info = markInfo(score)
          return (
            <button
              key={score ?? 'blank'}
              type="button"
              className={`availability-tool${selectedScore === score ? ' is-selected' : ''}`}
              aria-pressed={selectedScore === score}
              onClick={() => onSelect(score)}
              disabled={disabled}
            >
              <span className="availability-tool__swatch" style={{ backgroundColor: info.color }} aria-hidden="true" />
              {info.label}
            </button>
          )
        })}
      </div>
      {changedCount > 0 && (
        <div className="availability-toolbar__status" aria-live="polite">
          {changedCount} {changedCount === 1 ? 'bloco alterado' : 'blocos alterados'}
        </div>
      )}
      {children}
    </div>
  )
}
