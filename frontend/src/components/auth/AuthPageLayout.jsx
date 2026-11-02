import { Link } from 'react-router-dom'
import BrandPanel from './BrandPanel'

/**
 * Brand panel and form column shared by the Clerk sign-in and sign-up pages.
 */
export default function AuthPageLayout({ className = '', tagline, stats, children }) {
  return (
    <div className={`zen-auth-page ${className}`.trim()}>
      <div className="zen-auth-layout">
        <BrandPanel tagline={tagline} stats={stats} />

        <div className="zen-auth-form-side">
          <div className="zen-auth-form-side-geo">
            <div className="zen-auth-form-side-line-1" />
            <div className="zen-auth-form-side-line-2" />
            <div className="zen-auth-form-side-dot zen-auth-form-side-dot-1" />
            <div className="zen-auth-form-side-dot zen-auth-form-side-dot-2" />
          </div>

          <div className="zen-auth-form-wrapper">
            {children}

            <div className="zen-auth-form-footer">
              <Link to="/" className="zen-auth-back-link">
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <path d="M10 4 L6 8 L10 12" />
                </svg>
                Voltar ao início
              </Link>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
