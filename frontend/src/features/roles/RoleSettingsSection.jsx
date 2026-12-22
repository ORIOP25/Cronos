import { useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton, CForm, CFormInput, CSpinner } from '@coreui/react'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import FeedbackBanner from '../../components/FeedbackBanner'
import { useUpdateRoleSettings } from './data'
import { getRoleErrorMessage } from './errors'

function RoleSettingsForm({ settings }) {
  const updateMutation = useUpdateRoleSettings()
  const attemptScope = useAttemptScope()
  const busyRef = useRef(false)
  const [weeks, setWeeks] = useState(String(settings.role_weeks_per_year ?? 40))
  const [margin, setMargin] = useState(String(settings.role_margin_percent ?? 50))
  const [formError, setFormError] = useState('')

  const isSaving = updateMutation.isPending

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (busyRef.current || isSaving) return
    const weeksPerYear = Number(weeks)
    const marginPercent = Number(margin)
    if (!Number.isInteger(weeksPerYear) || weeksPerYear < 1) {
      setFormError('Indique um número inteiro de semanas por ano.')
      return
    }
    if (String(margin).trim() === '' || !Number.isInteger(marginPercent) || marginPercent < 0 || marginPercent > 100) {
      setFormError('A margem tem de estar entre 0 e 100.')
      return
    }
    const attempt = attemptScope.capture()
    busyRef.current = true
    setFormError('')
    try {
      await updateMutation.mutateAsync({
        role_weeks_per_year: weeksPerYear,
        role_margin_percent: marginPercent,
      })
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Parâmetros dos cargos guardados.')
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setFormError(getRoleErrorMessage(failure, 'Não foi possível guardar os parâmetros dos cargos.'))
    } finally {
      busyRef.current = false
    }
  }

  return (
    <CForm onSubmit={handleSubmit} aria-label="Parâmetros dos cargos">
      <div className="row g-3 align-items-end">
        <div className="col-md-4">
          <CFormInput
            id="role-weeks-per-year"
            label="Semanas por ano"
            type="number"
            min="1"
            step="1"
            value={weeks}
            disabled={isSaving}
            onChange={(event) => {
              setWeeks(event.target.value)
              setFormError('')
            }}
          />
        </div>
        <div className="col-md-4">
          <CFormInput
            id="role-margin-percent"
            label="Margem que pode ceder às aulas (%)"
            type="number"
            min="0"
            max="100"
            step="1"
            value={margin}
            disabled={isSaving}
            onChange={(event) => {
              setMargin(event.target.value)
              setFormError('')
            }}
          />
        </div>
        <div className="col-md-4">
          <CButton type="submit" color="primary" disabled={isSaving}>
            {isSaving && <CSpinner size="sm" className="me-1" />}
            Guardar parâmetros
          </CButton>
        </div>
      </div>
      {formError && <div className="mt-3"><FeedbackBanner tone="danger">{formError}</FeedbackBanner></div>}
    </CForm>
  )
}

export default function RoleSettingsSection({
  settings,
  isLoading,
  isError,
  error,
  refetch,
}) {
  let content
  if (isLoading) {
    content = <p className="text-muted small mb-0" role="status">A carregar parâmetros dos cargos…</p>
  } else if (isError) {
    content = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => refetch()}>Tentar novamente</CButton>}
      >
        {getApiErrorMessage(error, 'Não foi possível carregar os parâmetros dos cargos.')}
      </FeedbackBanner>
    )
  } else if (!settings) {
    content = null
  } else {
    content = (
      <RoleSettingsForm
        key={`${settings.role_weeks_per_year}:${settings.role_margin_percent}`}
        settings={settings}
      />
    )
  }

  return (
    <section aria-labelledby="role-settings-title">
      <h3 id="role-settings-title" className="h5">Parâmetros dos cargos</h3>
      <p className="text-body-secondary small">
        As horas por semana de cada cargo resultam das horas por ano divididas pelas semanas por ano. A margem indica a parte das horas de um cargo não protegido que pode ceder às aulas.
      </p>
      {content}
    </section>
  )
}
