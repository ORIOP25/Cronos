import { useId } from 'react'
import { Link } from 'react-router-dom'
import { CCol, CFormCheck, CFormInput, CFormSelect, CRow } from '@coreui/react'
import { HOURS_MODES, ROOM_KINDS } from './ruleModel'

const DAY_OPTIONS = [1, 2, 3, 4, 5]
const BLOCK_FIELDS = [
  ['blockMin', 'Mínimo de horas seguidas'],
  ['blockMax', 'Máximo de horas seguidas'],
  ['blockDayMax', 'Máximo de horas por dia'],
]

// Text, so that stored minutes that are not whole hours show as "1,67" instead of an empty field.
const HOURS_INPUT = { type: 'text', inputMode: 'numeric', step: undefined, min: undefined }

const Note = ({ children }) => <p className="small text-body-secondary mt-2 mb-0">{children}</p>

const ORDER_NOTE = 'Esta regra só muda a ordem das aulas. Não proíbe nenhuma aula.'

const ROOM_NOTES = {
  ROOM_REQUIRED: 'A aula só pode ser dada nestas salas. Outras aulas podem usá-las quando estão livres.',
  ROOM_PREFERRED: 'A aula prefere estas salas, por esta ordem; se estiverem ocupadas, pode usar outra sala adequada.',
  ROOM_RESERVED: 'Só quem a regra indica pode usar estas salas, mesmo quando estão livres.',
  ROOM_FORBIDDEN: 'Estas salas não podem ser usadas por quem a regra indica.',
}

/** The values of the rules that set a limit or an exception; who they reach is asked in RuleForm. */
export default function LimitFields({ form, set, disabled }) {
  const id = useId()
  const number = (field, label, limits = {}) => (
    <CCol sm={6} md={4} key={field}>
      <CFormInput
        id={`${id}-${field}`}
        type="number"
        inputMode="numeric"
        step="1"
        min="1"
        {...limits}
        label={label}
        value={form[field]}
        disabled={disabled}
        onChange={(event) => set(field)(event.target.value)}
      />
    </CCol>
  )
  const check = (field, label) => (
    <CFormCheck
      className="mt-3"
      id={`${id}-${field}`}
      label={label}
      checked={form[field]}
      disabled={disabled}
      onChange={(event) => set(field)(event.target.checked)}
    />
  )

  if (form.kind === 'FIXED_LESSON') {
    return (
      <>
        <CRow className="g-3 mt-0">{number('lessons', 'Número de aulas', { max: '12' })}</CRow>
        <Note>Vazio: a turma tem aula em todos os tempos entre as duas horas.</Note>
      </>
    )
  }
  if (form.kind === 'OUTSIDE_ACTIVITY') {
    return <Note>A atividade ocupa todos os tempos entre as duas horas, no local escolhido.</Note>
  }
  if (form.kind === 'TEACHER_HOURS') {
    const between = form.hoursMode === 'between'
    return (
      <>
        <CRow className="g-3 mt-0">
          <CCol sm={6} md={4}>
            <CFormSelect id={`${id}-mode`} label="Que limite" value={form.hoursMode} disabled={disabled} onChange={(event) => set('hoursMode')(event.target.value)}>
              {HOURS_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </CFormSelect>
          </CCol>
          {number('hours', between ? 'Mínimo de horas por semana' : 'Horas por semana', HOURS_INPUT)}
          {between && number('hoursMax', 'Máximo de horas por semana', HOURS_INPUT)}
        </CRow>
        {check('proportional', 'Nas semanas com menos dias de aulas, pedir só a parte proporcional')}
        <Note>O máximo nunca é ultrapassado. O mínimo é um pedido: se não der, a proposta diz o que falta.</Note>
      </>
    )
  }
  if (form.kind === 'TEACHER_DAYS') {
    return (
      <CRow className="g-3 mt-0">
        <CCol sm={6} md={4}>
          <CFormSelect id={`${id}-days`} label="No máximo quantos dias por semana" value={form.maxDays} disabled={disabled} onChange={(event) => set('maxDays')(event.target.value)}>
            <option value="">Escolha</option>
            {DAY_OPTIONS.map((days) => <option key={days} value={days}>{days === 1 ? '1 dia' : `${days} dias`}</option>)}
          </CFormSelect>
        </CCol>
      </CRow>
    )
  }
  if (form.kind === 'BALANCE_CLASSES') {
    return (
      <>
        <CRow className="g-3 mt-0">{number('maxDifference', 'Diferença máxima por semana (horas)', HOURS_INPUT)}</CRow>
        <Note>{ORDER_NOTE}</Note>
      </>
    )
  }
  if (form.kind === 'PRIORITY_CLASSES') return <Note>{ORDER_NOTE}</Note>
  if (form.kind === 'ROLE_MARGIN') {
    return (
      <>
        <CRow className="g-3 mt-0">{number('margin', 'Margem que pode ceder às aulas (%)', { min: '0', max: '100' })}</CRow>
        <Note>
          A margem é a parte das horas dos cargos não protegidos que o professor pode ceder às aulas. Com 100%, pode ceder todas.{' '}
          {/* A new tab, so that what was typed in this form is not lost. */}
          <Link to="/config" target="_blank" rel="noopener">
            Ver a margem geral em Configuração, «Cargos e reuniões» (abre num novo separador)
          </Link>
        </Note>
      </>
    )
  }
  if (form.kind === 'MAX_SIMULTANEOUS') {
    return (
      <CRow className="g-3 mt-0">
        {number('maxTeachers', 'Professores ao mesmo tempo, no máximo', { max: '50' })}
      </CRow>
    )
  }
  if (form.kind === 'SUBJECT_WINDOW') {
    return (
      <Note>A disciplina só pode ser dada nestes dias e horas. Nos outros dias da semana não tem aulas. Várias regras para a mesma disciplina somam-se.</Note>
    )
  }
  if (ROOM_KINDS.has(form.kind)) {
    return (
      <>
        {check('technologicalOnly', 'Só para as disciplinas tecnológicas da turma')}
        <Note>{ROOM_NOTES[form.kind]}</Note>
      </>
    )
  }
  if (form.kind === 'ROOM_EXCEPTION') {
    return (
      <>
        {check('otherRooms', 'Pode usar outras salas')}
        {check('withoutComputers', 'Não precisa de computadores')}
        <Note>Quando esta regra se aplica, a aula pode usar outras salas, dispensar computadores, ou as duas coisas.</Note>
      </>
    )
  }
  if (form.kind === 'BLOCK_EXCEPTION') {
    return (
      <>
        <CRow className="g-3 mt-0">
          {BLOCK_FIELDS.map(([field, label]) => number(field, label, { max: '12' }))}
        </CRow>
        {check('bothShifts', 'Pode usar a manhã e a tarde')}
        <Note>Só muda as disciplinas que já têm regras de blocos, e só nas datas desta regra.</Note>
      </>
    )
  }
  return null
}
