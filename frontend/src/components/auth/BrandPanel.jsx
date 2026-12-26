import { publicAsset } from '../../utils/publicAsset'

const BrandPanel = ({ tagline }) => {
  return (
    <div className="zen-auth-brand-side">
      <div className="zen-auth-brand-inner">
        <div className="zen-auth-monogram">
          <img src={publicAsset('/logo.png')} alt="Cronos" className="zen-auth-logo" />
        </div>

        <p className="zen-auth-brand-name">Cronos</p>

        <p className="zen-auth-tagline">{tagline}</p>
      </div>
    </div>
  )
}

export default BrandPanel
