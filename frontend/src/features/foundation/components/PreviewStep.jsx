import { CCard, CCardBody } from '@coreui/react'
import FeedbackBanner from '../../../components/FeedbackBanner'
import { DAY_LABELS } from '../../../constants'
import { buildDailyTimeline } from '../foundationModel'

export function PreviewStep({ values, fieldErrors }) {
  const timeline = buildDailyTimeline(values)
  const slots = timeline?.slots ?? []
  const days = (values.days_of_week || [0, 1, 2, 3, 4]).map((d) => DAY_LABELS[d] || `Dia ${d}`)

  return (
    <div className="foundation-step-preview">
      <h4 tabIndex="-1" className="h5 mb-3 text-dark fw-bold">7. Pré-visualização da Grelha Horária</h4>
      <p className="text-muted small mb-4">
        Com base nos horários, durações e intervalos configurados, o Cronos gerará a seguinte estrutura diária de tempos letivos.
      </p>

      {fieldErrors.preview && (
        <div className="mb-4"><FeedbackBanner tone="danger">{fieldErrors.preview}</FeedbackBanner></div>
      )}

      <p className="text-muted small mb-3">
        Dias ativos: <span className="text-dark fw-medium">{days.join(', ')}</span>
      </p>

      <CCard className="border-0 shadow-sm bg-light mb-4">
        <CCardBody>
          <h6 className="fw-bold text-secondary mb-3">
            Estrutura diária de tempos letivos ({slots.length} por dia)
          </h6>
          {slots.length === 0 ? (
            <p className="text-muted small mb-0">Nenhum tempo letivo gerado. Verifique os horários e durações.</p>
          ) : (
            <div className="d-flex flex-column gap-2">
              {slots.map((slot) => (
                <div key={slot.id}>
                  <div
                    className="d-flex justify-content-between align-items-center p-2 bg-white rounded border border-light"
                  >
                    <span className="fw-semibold text-dark">
                      {slot.index}.º Tempo Letivo
                    </span>
                    <span className="tabular-nums text-dark fw-medium">
                      {slot.start} — {slot.end}
                    </span>
                  </div>
                  {slot.index < slots.length && slot.breakAfter > 0 && (
                    <div className="text-end small text-muted mt-1 pe-2">
                      Pausa de {slot.breakAfter} min
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </CCardBody>
      </CCard>
    </div>
  )
}
