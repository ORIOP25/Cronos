export const EXTERNAL_CODE_LABEL = 'Código do eSchooling'
export const EXTERNAL_CODE_MAX_LENGTH = 50

/**
 * The payload part for the eSchooling code: nothing when it did not change,
 * the trimmed code when filled, and null when it was emptied (blank saves as no code).
 */
export function externalCodeChange(current, initial) {
  const code = String(current ?? '').trim()
  return code === String(initial ?? '') ? {} : { external_code: code || null }
}
