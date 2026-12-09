/* The asset class of a symbol as a small badge: crypto, stock, ETF or index. Renders nothing
   when the class is not known yet. */
import { useTranslation } from "react-i18next";


export function AssetClassBadge({ assetClass }: { assetClass: string | undefined }) {
  const { t } = useTranslation();
  if (assetClass === undefined) {
    return null;
  }
  return (
    <span className="asset-badge" data-asset-class={assetClass}>
      {t(`assets.${assetClass}`)}
    </span>
  );
}
