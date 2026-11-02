import { Link, useLocation } from 'react-router-dom'
import { SignIn, TaskChooseOrganization } from '@clerk/react'
import AuthPageLayout from '../components/auth/AuthPageLayout'
import {
  BRAND_STATS_LOGIN,
  BRAND_TAGLINE_LOGIN,
  CLERK_APPEARANCE_AUTH,
} from '../utils/authDesign'

export default function SignInPage() {
  const { pathname } = useLocation()
  const isChooseOrganizationTask = pathname.replace(/\/+$/, '') === '/login/tasks/choose-organization'

  return (
    <AuthPageLayout className="zen-auth-page--login" tagline={BRAND_TAGLINE_LOGIN} stats={BRAND_STATS_LOGIN}>
      {isChooseOrganizationTask ? (
        <TaskChooseOrganization
          redirectUrlComplete="/foundation"
          appearance={CLERK_APPEARANCE_AUTH}
        />
      ) : (
        <>
          <SignIn
            routing="path"
            path="/login"
            signUpUrl="/register"
            fallbackRedirectUrl="/"
            appearance={CLERK_APPEARANCE_AUTH}
          />

          <div className="zen-auth-recovery-help">
            <p>
              Já tem conta ou o convite não chegou? O convite não define uma
              palavra-passe. Pode <strong>entrar com Google</strong> usando o mesmo
              email.
            </p>
            <Link to="/recuperar-palavra-passe" className="zen-auth-recovery-link">
              Recuperar palavra-passe
            </Link>
          </div>
        </>
      )}
    </AuthPageLayout>
  )
}
