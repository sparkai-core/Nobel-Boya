import { lazy, Suspense, useEffect, type ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { P } from "./data";
import { useApp } from "./lib/store";
import { fetchMe, isDemoWithoutServer, SERVER_REQUIRED } from "./lib/api";
import { openProject } from "./lib/project";
import { BillPage } from "./pages/BillPage";
import { ChecksPage } from "./pages/ChecksPage";
import { DrawingsPage } from "./pages/DrawingsPage";
import { ExportPage } from "./pages/ExportPage";
import { GeneratePage } from "./pages/GeneratePage";
import { LoginPage } from "./pages/LoginPage";
import { OverviewPage } from "./pages/OverviewPage";
const ProjectsPage = lazy(() => import("./pages/ProjectsPage").then((m) => ({ default: m.ProjectsPage })));
import { RatesPage } from "./pages/RatesPage";
import { SettingsPage } from "./pages/SettingsPage";
import { opsRoutes } from "./ops/routes";
import { PageSkeleton } from "./components/kit/extra";
const VendorPortal = lazy(() => import("./pages/vendor/VendorPortal").then((m) => ({ default: m.VendorPortal })));
const AdminPage = lazy(() => import("./pages/AdminPage").then((m) => ({ default: m.AdminPage })));

/** With a server, estimate pages show only a project loaded from it, never the bundled sample. */
function ProjectGate({ children }: { children: ReactNode }) {
  const active = useApp((s) => s.activeProjectId);
  const loaded = useApp((s) => s.datasetProjectId);
  if (!SERVER_REQUIRED) return <>{children}</>;
  if (!active) return <Navigate to="/projects" replace />;
  if (loaded !== active) return <PageSkeleton />;
  return <>{children}</>;
}

export function App() {
  const lang = useApp((s) => s.lang);
  const activeProjectId = useApp((s) => s.activeProjectId);
  const token = useApp((s) => s.token);

  useEffect(() => {
    document.documentElement.lang = lang;
  }, [lang]);

  // Load the saved project (dataset, edits, mark-ups, image token) from the server after a browser refresh
  useEffect(() => {
    if (activeProjectId && token) openProject(activeProjectId).catch(() => {});
  }, [activeProjectId, token]);

  // The account may have changed on the server (admin rights, disabled): ask once per session
  useEffect(() => {
    if (!token || isDemoWithoutServer()) return;
    fetchMe()
      .then((me) => useApp.setState({ isAdmin: !!me.is_admin, user: me.name || me.email }))
      .catch(() => {});
  }, [token]);
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/projects" replace />} />
      <Route path="/login" element={<LoginPage />} />

      <Route path="/vendor/*" element={<Suspense fallback={null}><VendorPortal /></Suspense>} />
      <Route path="/generate" element={<ProjectGate><GeneratePage /></ProjectGate>} />
      <Route path={`${P}/generate`} element={<ProjectGate><GeneratePage /></ProjectGate>} />
      <Route element={<Shell />}>
        <Route path="/projects" element={<Suspense fallback={<PageSkeleton />}><ProjectsPage /></Suspense>} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/admin" element={<Suspense fallback={<PageSkeleton />}><AdminPage /></Suspense>} />
        <Route path="/overview" element={<ProjectGate><OverviewPage /></ProjectGate>} />
        <Route path="/bill" element={<ProjectGate><BillPage /></ProjectGate>} />
        <Route path="/drawings" element={<ProjectGate><DrawingsPage /></ProjectGate>} />
        <Route path="/drawings/:sheetId" element={<ProjectGate><DrawingsPage /></ProjectGate>} />
        <Route path="/checks" element={<ProjectGate><ChecksPage /></ProjectGate>} />
        <Route path="/checks/:checkId" element={<ProjectGate><ChecksPage /></ProjectGate>} />
        <Route path="/rates" element={<ProjectGate><RatesPage /></ProjectGate>} />
        <Route path="/export" element={<ProjectGate><ExportPage /></ProjectGate>} />

        <Route path={P} element={<Navigate to="/overview" replace />} />
        <Route path={`${P}/bill`} element={<ProjectGate><BillPage /></ProjectGate>} />
        <Route path={`${P}/drawings`} element={<ProjectGate><DrawingsPage /></ProjectGate>} />
        <Route path={`${P}/drawings/:sheetId`} element={<ProjectGate><DrawingsPage /></ProjectGate>} />
        <Route path={`${P}/checks`} element={<ProjectGate><ChecksPage /></ProjectGate>} />
        <Route path={`${P}/checks/:checkId`} element={<ProjectGate><ChecksPage /></ProjectGate>} />
        <Route path={`${P}/overview`} element={<ProjectGate><OverviewPage /></ProjectGate>} />
        <Route path={`${P}/rates`} element={<ProjectGate><RatesPage /></ProjectGate>} />
        <Route path={`${P}/export`} element={<ProjectGate><ExportPage /></ProjectGate>} />
        {opsRoutes()}

      </Route>
      <Route path="*" element={<Navigate to="/projects" replace />} />
    </Routes>
  );
}
