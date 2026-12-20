// frontend/src/constants.js
// Cores definidas com CSS variables (--rs-pref-*) no index.css

// Marcas da escola. A pontuação é a que a API guarda: Aulas 2, Adicionais 0,
// Cargos 3. Em branco (null) não tem linha: o professor não pode nesse tempo.
export const AVAILABILITY_SCORES = { AULAS: 2, ADICIONAIS: 0, CARGOS: 3, BLANK: null }

const MARK_LEVELS = {
  2: { label: 'Aulas', color: 'var(--rs-pref-preferred)' },
  0: { label: 'Adicionais', color: 'var(--rs-pref-avoid)' },
  3: { label: 'Cargos', color: 'var(--rs-pref-roles)' },
  blank: { label: 'Em branco', color: 'var(--rs-pref-blank)' },
}

/** Rótulo e cor de uma marca; `null` ou `undefined` é em branco. */
export const markInfo = (score) => MARK_LEVELS[score ?? 'blank']

export const DAY_LABELS = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo']
