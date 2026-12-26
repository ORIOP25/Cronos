import { ptPT } from '@clerk/localizations'
import { publicAsset } from './publicAsset'

export const BRAND_TAGLINE_LOGIN =
  'O software de gestão pensado para o Ensino Profissional. Horários dinâmicos, progresso curricular visível e substituições em 1 minuto.'

export const BRAND_TAGLINE_REGISTER =
  'Junte-se às escolas profissionais que já simplificaram a gestão de horários. Comece em minutos, sem complicações.'

export const CLERK_LOCALIZATION_PT = {
  ...ptPT,
  signIn: {
    ...ptPT.signIn,
    start: {
      ...ptPT.signIn.start,
      title: 'Entrar no Cronos',
      titleCombined: 'Entrar no Cronos',
      subtitle: 'Bem-vindo de volta. Entre para continuar.',
      subtitleCombined: 'Bem-vindo de volta. Entre para continuar.',
      actionText: 'Ainda não tem conta?',
      actionLink: 'Registar',
    },
    password: {
      ...ptPT.signIn.password,
      subtitle: 'para continuar no Cronos',
    },
    emailCode: {
      ...ptPT.signIn.emailCode,
      subtitle: 'para continuar no Cronos',
    },
    forgotPassword: {
      ...ptPT.signIn.forgotPassword,
      title: 'Recuperar palavra-passe',
      subtitle: 'Para redefinir a sua palavra-passe',
    },
  },
  signUp: {
    ...ptPT.signUp,
    legalConsent: {
      ...ptPT.signUp.legalConsent,
      checkbox: {
        ...ptPT.signUp.legalConsent.checkbox,
        label__termsOfServiceAndPrivacyPolicy: 'Ao criar uma escola, confirmo que tenho poderes para a vincular e aceito os {{ termsOfServiceLink || link("Termos de Serviço") }} e a {{ privacyPolicyLink || link("Política de Privacidade") }}.',
      },
      continue: {
        ...ptPT.signUp.legalConsent.continue,
        subtitle: '',
      },
    },
    start: {
      ...ptPT.signUp.start,
      title: 'Criar conta no Cronos',
      titleCombined: 'Criar conta no Cronos',
      subtitle: 'Comece a utilizar o Cronos na sua escola.',
      subtitleCombined: 'Comece a utilizar o Cronos na sua escola.',
      actionText: 'Já tem conta?',
      actionLink: 'Entrar',
    },
  },
  formFieldLabel__emailAddress: 'Email',
  formFieldLabel__password: 'Palavra-passe',
  formFieldLabel__firstName: 'Nome',
  formFieldLabel__lastName: 'Apelido',
  formFieldInputPlaceholder__emailAddress: 'nome@escola.pt',
  formFieldInputPlaceholder__password: 'A sua palavra-passe',
  formButtonPrimary: 'Continuar',
  footerActionLink__signIn: 'Já tem conta? Entrar',
  footerActionLink__signUp: 'Não tem conta? Registar',
  dividerText: 'ou',
  lastAuthenticationStrategy: 'Último método usado',
}

export const CLERK_APPEARANCE_AUTH = {
  layout: {
    logoImageUrl: publicAsset('/logo.png'),
    socialButtonsPlacement: 'top',
    socialButtonsVariant: 'blockButton',
    showOptionalFields: false,
  },
  variables: {
    colorPrimary: '#3d2b1f',
    colorBackground: '#ffffff',
    colorText: '#1a1512',
    colorTextSecondary: '#67584c',
    colorInputBackground: '#faf8f5',
    colorInputText: '#1a1512',
    colorInputBorder: '#e0d6cc',
    colorShimmer: '#f5f0eb',
    fontFamily: '"IBM Plex Sans", Arial, sans-serif',
    fontFamilyButtons: '"IBM Plex Sans", Arial, sans-serif',
    fontSize: '15px',
    borderRadius: '4px',
  },
  elements: {
    card: {
      boxShadow: 'none',
      border: 'none',
      width: '100%',
      background: 'transparent',
    },
    cardBox: {
      width: '100%',
      maxWidth: '440px',
      boxShadow: 'none',
      border: 'none',
      background: 'transparent',
    },
    footer: {
      background: 'transparent',
      borderTop: 'none',
    },
    formButtonPrimary: {
      backgroundColor: '#3d2b1f',
      fontSize: '0.9rem',
      fontWeight: '600',
      padding: '14px 28px',
      border: 'none',
      borderRadius: '6px',
      '&:hover': { backgroundColor: '#2d1f17' },
    },
    formFieldInput: {
      padding: '14px 16px',
      fontSize: '0.94rem',
      border: '1px solid #e0d6cc',
      borderRadius: '6px',
      backgroundColor: '#faf8f5',
      '&:focus': { borderColor: '#3d2b1f', boxShadow: '0 0 0 3px rgba(128, 87, 0, 0.25)' },
    },
    formFieldLabel: {
      fontSize: '0.82rem',
      fontWeight: '600',
      color: '#3d2b1f',
    },
    headerTitle: {
      fontFamily: '"Playfair Display", serif',
      fontSize: '1.6rem',
      fontWeight: '700',
      color: '#3d2b1f',
    },
    headerSubtitle: {
      fontSize: '0.92rem',
      color: '#67584c',
    },
    footerActionText: {
      color: '#67584c',
      fontSize: '0.88rem',
    },
    footerActionLink: {
      color: '#805700',
      fontWeight: '600',
      textDecoration: 'none',
      '&:hover': { color: '#3d2b1f' },
    },
    dividerRow: {
      margin: '28px 0',
    },
    dividerText: {
      color: '#67584c',
      opacity: 1,
      fontSize: '0.82rem',
    },
    socialButtonsBlockButton: {
      border: '1px solid #e0d6cc',
      borderRadius: '6px',
      '&:hover': { backgroundColor: '#faf8f5', borderColor: '#3d2b1f' },
    },
    identityPreview: {
      fontFamily: '"IBM Plex Sans", Arial, sans-serif',
    },
    otpCodeFieldInput: {
      border: '1px solid #e0d6cc',
      borderRadius: '4px',
      fontFamily: '"IBM Plex Sans", Arial, sans-serif',
    },
    alert: {
      borderRadius: '4px',
      fontFamily: '"IBM Plex Sans", Arial, sans-serif',
    },
  },
}
