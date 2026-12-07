import { useTranslation } from "react-i18next";
import { NavLink } from "react-router";

import { LATER_SECTIONS, SECTIONS } from "../sections";

export function Nav() {
  const { t } = useTranslation();
  return (
    <nav className="nav" aria-label={t("nav.label")}>
      <ul>
        {SECTIONS.map((id) => (
          <li key={id}>
            <NavLink to={`/${id}`} className="nav-link">
              {t(`nav.${id}`)}
            </NavLink>
          </li>
        ))}
        {LATER_SECTIONS.map((id) => (
          <li key={id}>
            <span className="nav-link nav-later" aria-disabled="true">
              {t(`nav.${id}`)} <small>{t("nav.later")}</small>
            </span>
          </li>
        ))}
      </ul>
    </nav>
  );
}
