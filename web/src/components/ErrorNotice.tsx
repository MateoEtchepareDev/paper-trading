import { useTranslation } from "react-i18next";

import { describeError } from "../api/errors";

export function ErrorNotice({ error }: { error: unknown }) {
  const { t } = useTranslation();
  const text = describeError(error, t);
  return (
    <div className="notice" role="alert">
      <p>{text.message}</p>
      {text.hint ? (
        <p className="hint">
          {t("errorDetails.hint")}: {text.hint}
        </p>
      ) : null}
    </div>
  );
}
