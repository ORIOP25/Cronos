import { SignUp } from '@clerk/react'
import { Link } from 'react-router-dom'
import AuthPageLayout from '../components/auth/AuthPageLayout'
import {
  BRAND_STATS_REGISTER,
  BRAND_TAGLINE_REGISTER,
  CLERK_APPEARANCE_AUTH,
} from '../utils/authDesign'
import { CLERK_LEGAL_UNSAFE_METADATA } from '../features/legal/data'

export default function SignUpPage() {
  return (
    <AuthPageLayout tagline={BRAND_TAGLINE_REGISTER} stats={BRAND_STATS_REGISTER}>
      <SignUp
        routing="path"
        path="/register"
        signInUrl="/login"
        fallbackRedirectUrl="/foundation"
        unsafeMetadata={CLERK_LEGAL_UNSAFE_METADATA}
        appearance={CLERK_APPEARANCE_AUTH}
      />

      <p className="zen-auth-legal-links">
        Ao criar uma conta e uma escola, confirma que tem poderes para a vincular. Consulte os <Link to="/termos">Termos de Serviço</Link>, o <Link to="/dpa">Acordo de Tratamento de Dados</Link> e a <Link to="/privacidade">Política de Privacidade</Link>.
      </p>
    </AuthPageLayout>
  )
}
