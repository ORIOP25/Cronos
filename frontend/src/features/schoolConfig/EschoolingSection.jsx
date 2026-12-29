import { useState } from 'react'
import { CFormSwitch } from '@coreui/react'
import { toast } from 'react-hot-toast'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useEschoolingSettings, useSetEschoolingSettings } from '../exports/data'

const SWITCH_LABEL = 'Passar horários para o eSchooling'

export default function EschoolingSection() {
  const settingsQuery = useEschoolingSettings()
  const settingsMutation = useSetEschoolingSettings()
  const [optimisticEnabled, setOptimisticEnabled] = useState(null)
  const settings = settingsQuery.data
  const enabled = optimisticEnabled ?? Boolean(settings?.enabled)
  const isSaving = settingsMutation.isPending

  if (settingsQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">A carregar as opções do eSchooling…</div>
  }

  if (settingsQuery.isError) {
    return (
      <div className="alert alert-danger" role="alert">
        {getApiErrorMessage(settingsQuery.error, 'Não foi possível carregar as opções do eSchooling.')}
      </div>
    )
  }

  if (!settings) return null

  const save = (nextEnabled) => {
    settingsMutation.reset()
    setOptimisticEnabled(nextEnabled)
    settingsMutation.mutate({ enabled: nextEnabled }, {
      onSuccess: () => {
        setOptimisticEnabled(null)
        toast.success(
          nextEnabled
            ? 'Passar horários para o eSchooling ligado.'
            : 'Passar horários para o eSchooling desligado.',
        )
      },
      onError: () => {
        setOptimisticEnabled(null)
      },
    })
  }

  return (
    <section aria-labelledby="eschooling-intro">
      <h2 id="eschooling-intro" className="h5">Preparação para o eSchooling</h2>
      <p id="eschooling-help" className="text-body-secondary">
        Com a opção desligada, a área do eSchooling não aparece em Exportar. Ligada, Exportar mostra as aulas, os códigos em falta e as mudanças desde a última passagem.
      </p>

      <CFormSwitch
        id="eschooling-export-enabled"
        label={SWITCH_LABEL}
        checked={enabled}
        disabled={isSaving}
        aria-describedby="eschooling-help"
        onChange={(event) => save(event.target.checked)}
      />

      {settingsMutation.isError && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(settingsMutation.error, 'Não foi possível guardar a opção do eSchooling.')}
        </div>
      )}
    </section>
  )
}
