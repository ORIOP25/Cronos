import { getApiErrorCode, getApiErrorMessage } from '../../utils/apiErrors'

/** The server words the refusal of a rule in plain Portuguese: show it as it is. */
export function getRuleErrorMessage(error, fallback) {
  const message = error?.response?.data?.detail?.message
  if (getApiErrorCode(error)?.startsWith('SCHOOL_RULE_') && message) return message
  return getApiErrorMessage(error, fallback)
}
