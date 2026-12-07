import { useTranslation } from "react-i18next";
import { Outlet } from "react-router";

import { Nav } from "./Nav";
import { TopBar } from "./TopBar";

export function Shell() {
  const { t } = useTranslation();
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        {t("app.skip")}
      </a>
      <TopBar />
      <div className="body">
        <Nav />
        <main id="main" className="content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
