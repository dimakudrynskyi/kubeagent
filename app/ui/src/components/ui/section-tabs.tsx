import type { ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./tabs";

export type SectionTab = { id: string; label: string; count?: number };

/** Page sections whose active tab lives in the URL (`?tab=issues`), so a view can be linked and survives reload. */
export function SectionTabs({ tabs, param = "tab", defaultTab, children }: { tabs: SectionTab[]; param?: string; defaultTab: string; children: (active: string) => ReactNode }) {
  const [params, setParams] = useSearchParams();
  const requested = params.get(param);
  const active = tabs.some((t) => t.id === requested) ? (requested as string) : defaultTab;
  const select = (id: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(param, id);
        return next;
      },
      { replace: true },
    );
  return (
    <Tabs value={active} onValueChange={select}>
      <TabsList>
        {tabs.map((t) => (
          <TabsTrigger key={t.id} value={t.id}>
            {t.label}
            {t.count !== undefined && <span className="rounded-full bg-background/60 px-1.5 text-xs tabular-nums">{t.count}</span>}
          </TabsTrigger>
        ))}
      </TabsList>
      <TabsContent value={active}>{children(active)}</TabsContent>
    </Tabs>
  );
}
