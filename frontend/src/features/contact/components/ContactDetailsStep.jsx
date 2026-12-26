import { useEffect, useRef } from 'react'

export default function ContactDetailsStep({ answers, errors, onChange, onNext }) {
  const formRef = useRef(null)
  const pendingFocusRef = useRef(false)
  useEffect(() => {
    if (!pendingFocusRef.current) return
    pendingFocusRef.current = false
    formRef.current?.querySelector('[aria-invalid="true"]')?.focus()
  }, [errors])
  const handleSubmit = (event) => {
    pendingFocusRef.current = true
    onNext(event)
  }
  return (
    <form ref={formRef} className="cronos-questionnaire__step" onSubmit={handleSubmit} noValidate>
      <h2>Como podemos entrar em contacto?</h2>
      <div className="cronos-questionnaire__fields">
        <Field id="name" label="Nome" autoComplete="name" value={answers.name} error={errors.name} onChange={onChange} />
        <Field id="email" type="email" label="Email" autoComplete="email" value={answers.email} error={errors.email} onChange={onChange} />
        <Field id="phone" type="tel" label="Telefone" autoComplete="tel" value={answers.phone} onChange={onChange} />
      </div>
      <button type="submit" className="cronos-button">Continuar</button>
    </form>
  )
}

function Field({ id, type = 'text', label, autoComplete, value, error, onChange }) {
  const errorId = `${id}-error`
  return (
    <label className="cronos-questionnaire__field" htmlFor={id}>
      <span>{label}{id === 'name' || id === 'email' ? ' *' : ''}</span>
      <input id={id} name={id} type={type} autoComplete={autoComplete} value={value} required={id === 'name' || id === 'email'} aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined} onChange={(event) => onChange(id, event.target.value)} />
      {error && <small id={errorId} role="alert">{error}</small>}
    </label>
  )
}
