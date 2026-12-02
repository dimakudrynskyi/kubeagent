import { useState } from "react";
import { useLocation } from "react-router-dom";
import { KillSwitchBanner } from "../components/KillSwitch";
import { Toaster } from "../components/ui/toast";
import { usePersistentState } from "../hooks/usePersistentState";
import { Header } from "./Header";
import { Sidebar } from "./Sidebar";

/** App shell (§12.1): sidebar | (kill-switch banner, header, scrollable content ≤ 1440 px). */
export function AppLayout({ username, staff, children }: { username: string; staff: boolean; children: React.ReactNode }) {
  const [collapsed, setCollapsed] = usePersistentState("rcagent-sidebar-collapsed", false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const { pathname } = useLocation();

  return (
    <div className="flex min-h-dvh bg-background">
      <Sidebar staff={staff} collapsed={collapsed} onToggleCollapsed={() => setCollapsed(!collapsed)} mobileOpen={mobileOpen} onCloseMobile={() => setMobileOpen(false)} />
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="sticky top-0 z-[var(--z-sticky)]">
          {staff && <KillSwitchBanner />}
          <Header username={username} staff={staff} onOpenMobile={() => setMobileOpen(true)} />
        </div>
        <main className="flex-1">
          <div key={pathname} className="mx-auto w-full max-w-[var(--content-max-width)] animate-page-enter px-4 py-6 sm:px-[var(--page-gutter)]">
            {children}
          </div>
        </main>
      </div>
      <Toaster />
    </div>
  );
}
