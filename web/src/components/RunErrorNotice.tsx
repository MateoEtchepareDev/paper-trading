/* A run's error: the title is translated from its code (the backend message is the fallback),
   and the backend message and hint are shown as details. */
import { useTranslation } from "react-i18next";



export function RunErrorNotice({
  error,
}: {
  error: { code: string; message: string; hint?: string | null };
}) {
  const { t } = useTranslation();
  const title = t(`errors.${error.code}`, { defaultValue: error.message });
  return (
    <div className="notice" role="alert">
      <p>{title}</p>
      <details>
        <summary>{t("research.errors.details")}</summary>
        <p>{error.message}</p>
        {error.hint ? (
          <p className="hint">
            {t("errorDetails.hint")}: {error.hint}
          </p>
        ) : null}
      </details>
    </div>
  );
}
