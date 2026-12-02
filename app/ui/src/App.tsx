import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { PageSpinner } from "./components/ui/skeleton";
import { Toaster } from "./components/ui/toast";
import { AppLayout } from "./layouts/AppLayout";
import { useMe } from "./lib/me";
import { ApprovalsPage } from "./pages/Approvals";
import { AuditPage } from "./pages/Audit";
import { ChaosPage } from "./pages/Chaos";
import { ClusterPage } from "./pages/Cluster";
import { ExperimentsPage } from "./pages/Experiments";
import { IncidentDetailPage } from "./pages/IncidentDetail";
import { IncidentsPage } from "./pages/Incidents";
import { LoginPage } from "./pages/Login";
import { NowPage } from "./pages/Now";
import { OverviewPage } from "./pages/Overview";
import { SettingsPage } from "./pages/Settings";

export default function App() {
  const me = useMe();
  const location = useLocation();

  if (me.isLoading) return <PageSpinner />;
  const authed = me.isSuccess;

  if (!authed && location.pathname !== "/login") return <Navigate to="/login" replace />;
  if (location.pathname === "/login" || !authed)
    return (
      <>
        <LoginPage onLoggedIn={() => me.refetch()} />
        <Toaster />
      </>
    );
  const staff = me.data.is_staff ?? false;

  return (
    <AppLayout username={me.data.username} staff={staff}>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/now" element={<NowPage />} />
        <Route path="/incidents" element={<IncidentsPage />} />
        <Route path="/incidents/:runId" element={<IncidentDetailPage />} />
        <Route path="/experiments" element={<ExperimentsPage />} />
        <Route path="/chaos" element={<ChaosPage />} />
        <Route path="/cluster" element={<ClusterPage />} />
        <Route path="/approvals" element={<ApprovalsPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/settings" element={<SettingsPage />} />
      </Routes>
    </AppLayout>
  );
}
