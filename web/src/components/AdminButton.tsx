import type { ReactNode } from "react";
import { useId } from "react";
import { useTranslation } from "react-i18next";

import { useSettings } from "../api/queries";

/* An action only the admin (startup link cookie) may take. Disabled, with the reason, otherwise. */
export function AdminButton({ children, onClick }: { children: ReactNode; onClick?: () => void }) {
  const { t } = useTranslation();
  const hintId = useId();
  const admin = useSettings().data?.admin === true;
  return (
    <div className="admin-action">
      <button
        type="button"
        disabled={!admin}
        aria-describedby={admin ? undefined : hintId}
        onClick={onClick}
      >
        {children}
      </button>
      {admin ? null : (
        <p id={hintId} className="hint">
          {t("admin.required")}
        </p>
      )}
    </div>
  );
}
