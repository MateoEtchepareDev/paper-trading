import { useTranslation } from "react-i18next";

import type { Section } from "../sections";

export function Placeholder({ section }: { section: Section }) {
  const { t } = useTranslation();
  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t(`nav.${section}`)}</h1>
      <p>{t("placeholder.body")}</p>
    </section>
  );
}
