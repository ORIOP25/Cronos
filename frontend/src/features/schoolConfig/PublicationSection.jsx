import { useState } from 'react'
import { CFormSwitch } from '@coreui/react'
import { toast } from 'react-hot-toast'
import ConfirmationModal from '../../components/ConfirmationModal'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useSchedulerPublication, useSetPublicationSettings } from '../scheduling/data'

const SWITCH_LABEL = 'Publicar por períodos'

export default function PublicationSection() {
  const publicationQuery = useSchedulerPublication(true)
  const settingsMutation = useSetPublicationSettings()
  const [optimisticEnabled, setOptimisticEnabled] = useState(null)
  const [confirmDisable, setConfirmDisable] = useState(false)
  const publication = publicationQuery.data
  const enabled = optimisticEnabled ?? Boolean(publication?.enabled)
  const isSaving = settingsMutation.isPending

  if (publicationQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">A carregar as opções de publicação…</div>
  }

  if (publicationQuery.isError) {
    return (
      <div className="alert alert-danger" role="alert">
        {getApiErrorMessage(publicationQuery.error, 'Não foi possível carregar as opções de publicação.')}
      </div>
    )
  }

  if (!publication) return null

  const save = (nextEnabled) => {
    settingsMutation.reset()
    setOptimisticEnabled(nextEnabled)
    settingsMutation.mutate({ enabled: nextEnabled }, {
      onSuccess: () => {
        setOptimisticEnabled(null)
        setConfirmDisable(false)
        toast.success(
          nextEnabled
            ? 'Publicar por períodos ligado.'
            : 'Publicar por períodos desligado. O ano inteiro fica visível.',
        )
      },
      onError: () => {
        setOptimisticEnabled(null)
        setConfirmDisable(false)
      },
    })
  }

  const handleToggle = (event) => {
    if (event.target.checked) save(true)
    else setConfirmDisable(true)
  }

  return (
    <section aria-labelledby="publication-intro">
      <h2 id="publication-intro" className="h5">Visibilidade do horário</h2>
      <p id="publication-help" className="text-body-secondary">
        Com a opção desligada, todo o ano fica visível como hoje. Ligada, professores, alunos e links públicos veem só até ao último dia publicado.
      </p>

      <CFormSwitch
        id="publish-by-periods-enabled"
        label={SWITCH_LABEL}
        checked={enabled}
        disabled={isSaving}
        aria-describedby="publication-help"
        onChange={handleToggle}
      />

      {settingsMutation.isError && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(settingsMutation.error, 'Não foi possível guardar a opção Publicar por períodos.')}
        </div>
      )}

      <ConfirmationModal
        visible={confirmDisable}
        onClose={() => { if (!isSaving) setConfirmDisable(false) }}
        onConfirm={() => save(false)}
        title="Desligar Publicar por períodos?"
        message="O ano inteiro fica visível para professores, alunos e links públicos."
        confirmText="Desligar"
        pendingText="A desligar…"
        variant="warning"
        isLoading={isSaving}
      />
    </section>
  )
}
