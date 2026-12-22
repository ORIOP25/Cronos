// Mirrors backend/app/core/subject_blocks.py: same limits, default and messages.
export const TECHNOLOGICAL_BLOCK_DEFAULT = {
  block_min: 2,
  block_max: 4,
  block_day_max: 4,
  block_single_shift: true,
}

export const BLOCK_ERROR_MESSAGES = {
  SUBJECT_BLOCK_RANGE: 'Os tempos por bloco e por dia têm de estar entre 1 e 12.',
  SUBJECT_BLOCK_ORDER: 'O mínimo de tempos seguidos não pode passar o máximo, e nenhum dos dois pode passar o máximo de tempos por dia.',
}

/** The broken rule of these limits, or null. An absent limit means no rule. */
export function blockErrorCode(limits) {
  const present = limits.filter((value) => value !== null)
  if (present.some((value) => !Number.isInteger(value) || value < 1 || value > 12)) return 'SUBJECT_BLOCK_RANGE'
  return present.some((value, index) => index > 0 && value < present[index - 1]) ? 'SUBJECT_BLOCK_ORDER' : null
}
