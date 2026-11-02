import { useState } from 'react'
import { CFormSwitch } from '@coreui/react'
import ConfirmationModal from '../../components/ConfirmationModal'
import { getApiErrorMessage } from '../../utils/apiErrors'
import {
  usePublicTimetable,
  useRegeneratePublicTimetable,
  useSetPublicTimetableEnabled,
} from './data'

export function publicTimetableLink(token) {
  return `${globalThis.location.origin}/horario/${token}`
}

export default function PublicTimetableSection() {
  const settingsQuery = usePublicTimetable()
  const switchMutation = useSetPublicTimetableEnabled()
  const regenerateMutation = useRegeneratePublicTimetable()
  const [confirmingNewLink, setConfirmingNewLink] = useState(false)
  const [copied, setCopied] = useState(false)
  const settings = settingsQuery.data
  const isSaving = switchMutation.isPending || regenerateMutation.isPending
  const failure = switchMutation.error ?? regenerateMutation.error

  if (settingsQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">A carregar o horário público…</div>
  }

  if (settingsQuery.isError) {
    return <div className="alert alert-danger" role="alert">
      {getApiErrorMessage(settingsQuery.error, 'Não foi possível carregar o horário público.')}
    </div>
  }

  if (!settings) return null

  const link = settings.token ? publicTimetableLink(settings.token) : null

  const changeEnabled = (event) => {
    setCopied(false)
    regenerateMutation.reset()
    switchMutation.mutate(event.target.checked)
  }

  const copyLink = async () => {
    await globalThis.navigator?.clipboard?.writeText(link)
    setCopied(true)
  }

  const generateNewLink = () => {
    setCopied(false)
    switchMutation.reset()
    regenerateMutation.mutate(undefined, { onSettled: () => setConfirmingNewLink(false) })
  }

  return (
    <section aria-labelledby="public-timetable-intro">
      <h2 id="public-timetable-intro" className="h5">Horário das turmas para os alunos</h2>
      <p className="text-body-secondary">
        Quem tiver o link vê o horário aprovado de cada turma, sem conta. Mostra só a disciplina e a sala, nunca os professores.
      </p>

      <CFormSwitch
        id="public-timetable-enabled"
        label="Mostrar o horário das turmas num link público"
        checked={settings.enabled}
        disabled={isSaving}
        onChange={changeEnabled}
      />

      {settings.enabled && link && (
        <div className="mt-4">
          <p className="mb-2 fw-semibold">Link para partilhar</p>
          <p className="text-break"><code>{link}</code></p>
          <div className="d-flex flex-wrap gap-2">
            <button className="btn btn-primary" type="button" onClick={copyLink}>Copiar link</button>
            <button
              className="btn btn-outline-secondary"
              type="button"
              disabled={isSaving}
              onClick={() => setConfirmingNewLink(true)}
            >
              Gerar novo link
            </button>
          </div>
          {copied && <p className="small text-success mt-2" role="status">Link copiado.</p>}
        </div>
      )}

      {failure && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(failure, 'Não foi possível guardar o horário público.')}
        </div>
      )}

      <ConfirmationModal
        visible={confirmingNewLink}
        onClose={() => setConfirmingNewLink(false)}
        onConfirm={generateNewLink}
        title="Gerar novo link"
        message="O link atual deixa de funcionar. Quem o tiver guardado precisa do novo link."
        confirmText="Gerar novo link"
        variant="warning"
        isLoading={regenerateMutation.isPending}
        pendingText="A gerar o novo link…"
      />
    </section>
  )
}
