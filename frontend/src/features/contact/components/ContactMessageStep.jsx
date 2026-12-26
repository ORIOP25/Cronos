import { cilArrowRight } from '@coreui/icons'
import CIconModule from '@coreui/icons-react'
import TurnstileWidget from './TurnstileWidget'
import { publicIdentity } from '../../marketing/content/publicIdentity'

const CIcon = CIconModule.CIcon ?? CIconModule.default ?? CIconModule

export default function ContactMessageStep({ answers, website, error, pending, resetVersion, onChange, onWebsiteChange, onSubmit, onTurnstileSuccess, onTurnstileExpired, onTurnstileError }) {
  return (
    <form className="cronos-questionnaire__step" onSubmit={onSubmit}>
      <h2>Quer acrescentar algum detalhe?</h2>
      <label className="cronos-questionnaire__field" htmlFor="message">
        <span>Mensagem, opcional</span>
        <textarea id="message" rows="5" value={answers.message} onChange={(event) => onChange('message', event.target.value)} />
      </label>
      <input className="cronos-questionnaire__honeypot" tabIndex="-1" autoComplete="off" aria-hidden="true" value={website} onChange={(event) => onWebsiteChange(event.target.value)} />
      <TurnstileWidget resetVersion={resetVersion} onSuccess={onTurnstileSuccess} onExpired={onTurnstileExpired} onError={onTurnstileError} />
      {error && <p className="cronos-questionnaire__error" role="alert">{error} <a href={`mailto:${publicIdentity.email}`}>Contacte-nos por email.</a></p>}
      <button type="submit" className="cronos-button" disabled={pending}>
        {pending ? 'A enviar…' : 'Pedir demonstração'}
        {!pending && <CIcon icon={cilArrowRight} />}
      </button>
      <p className="cronos-questionnaire__privacy">Os seus dados são usados apenas para responder a este pedido. Consulte a <a href="/privacidade" target="_blank" rel="noopener noreferrer">Política de Privacidade</a>.</p>
    </form>
  )
}
