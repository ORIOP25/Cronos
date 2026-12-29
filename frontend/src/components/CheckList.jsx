import { useId, useState } from 'react'
import { CFormCheck, CFormInput } from '@coreui/react'
import { listState } from './listState'

const FILTER_FROM = 9
const searchable = (text) => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase('pt-PT')

export default function CheckList({ legend, items, selected, onChange, disabled, list }) {
  const id = useId()
  const [filter, setFilter] = useState('')
  const selectedIds = new Set(selected)
  const shown = items.filter((item) => searchable(item.name).includes(searchable(filter.trim())))
  let content = listState(list)
  if (content) {
    // Loading or failed: nothing to choose yet.
  } else if (items.length === 0) {
    content = <span className="small text-body-secondary">Sem registos.</span>
  } else {
    content = (
      <>
        {items.length >= FILTER_FROM && (
          <CFormInput
            type="search"
            className="mb-2"
            aria-label={`Filtrar ${legend.split(' (')[0].toLocaleLowerCase('pt-PT')}`}
            placeholder="Procurar por nome"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') event.preventDefault() }}
          />
        )}
        <div className="d-flex flex-wrap gap-3 overflow-auto" style={{ maxHeight: '12rem' }}>
          {shown.map((item) => (
            <CFormCheck
              key={item.id}
              id={`${id}-${item.id}`}
              label={item.name}
              checked={selectedIds.has(item.id)}
              disabled={disabled}
              onChange={() => onChange(selectedIds.has(item.id)
                ? selected.filter((value) => value !== item.id)
                : [...selected, item.id])}
            />
          ))}
        </div>
      </>
    )
  }
  return (
    <fieldset className="border rounded p-2 mt-3">
      <legend className="fs-6 fw-semibold float-none w-auto px-2 mb-1">{legend}</legend>
      {content}
    </fieldset>
  )
}
