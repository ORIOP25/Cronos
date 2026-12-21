import { getApiErrorCode, getApiErrorMessage } from '../../utils/apiErrors'

const ROLE_ERROR_MESSAGES = {
  role_type_fixed: 'Os tipos de cargo do sistema não podem ser alterados nem removidos.',
  role_type_name_taken: 'Já existe um tipo de cargo com este nome.',
  role_type_code_taken: 'Já existe um tipo de cargo com este código.',
  resource_in_use: 'Este tipo de cargo está a ser usado por cargos ou reuniões. Remova essas utilizações primeiro.',
  MEETING_INVALID: 'Verifique os dados da reunião e tente novamente.',
  MEETING_CONFIRMATION_REQUIRED: 'A reunião ocupa aulas publicadas. Pré-visualize e confirme a alteração.',
  MEETING_STALE: 'As aulas afetadas mudaram desde a pré-visualização. Repita a pré-visualização.',
}

function serverDetailMessage(error) {
  const detail = error?.response?.data?.detail
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return null
  return typeof detail.message === 'string' && detail.message.trim() ? detail.message : null
}

function messageFor(error, fallback) {
  const code = getApiErrorCode(error)
  if (code && Object.hasOwn(ROLE_ERROR_MESSAGES, code)) return ROLE_ERROR_MESSAGES[code]
  const serverMessage = serverDetailMessage(error)
  if (serverMessage) return serverMessage
  return getApiErrorMessage(error, fallback)
}

export function getRoleErrorMessage(error, fallback = 'Não foi possível guardar o cargo.') {
  return messageFor(error, fallback)
}

export function getMeetingErrorMessage(error, fallback = 'Não foi possível guardar a reunião.') {
  return messageFor(error, fallback)
}

export function getRoleTypeErrorMessage(error, fallback = 'Não foi possível guardar o tipo de cargo.') {
  return messageFor(error, fallback)
}
