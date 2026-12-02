import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Braces, Brain, History, Radar, Save, ShieldCheck, SlidersHorizontal, TestTubes } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, ApiError, type ConfigKind, type ConfigVersion, errorText, type JsonSchema } from "../api";
import { type FieldErrors, fieldErrors, JsonField, SchemaForm } from "../components/ConfigEditor";
import { VersionHistory } from "../components/VersionHistory";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { Input } from "../components/ui/input";
import { PageHeader } from "../components/ui/page-header";
import { DataTableSkeleton, Skeleton } from "../components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { toast } from "../components/ui/toast";
import { Tooltip } from "../components/ui/tooltip";
import { navItem } from "../layouts/nav";
import { cn } from "../lib/utils";
import { diffConfigs } from "../lib/diff";
import { useIsStaff } from "../lib/me";
import { redact, secretPaths } from "../lib/secrets";

const STAFF_ONLY = "Only staff users can save or activate config versions (403).";
const writeError = (e: unknown) => (e instanceof ApiError && e.status === 403 ? STAFF_ONLY : errorText(e));

const NAV = navItem("/settings");

const KINDS = [
  { id: "detector", label: "Detection", icon: Radar },
  { id: "llm", label: "LLM", icon: Brain },
  { id: "policy", label: "Policy", icon: ShieldCheck },
  { id: "experiment", label: "Experiment", icon: TestTubes },
] as const satisfies ReadonlyArray<{ id: ConfigKind; label: string; icon: unknown }>;

const NOTES: Record<ConfigKind, string> = {
  detector: "Detector parameters (configs/detector.yaml): window, trigger, SLO breach rule, timeouts. No schema on the server: edited as JSON.",
  llm: "The three fixed LLM configurations plus the fake one: provider, model, temperature, max_tokens, prices, spend caps. API keys are never stored here — they live only in Kubernetes Secrets / .env; any key that names a credential is refused.",
  policy: "Admissibility policy P1–P5 (docs/policy.md): top-k, N_max, SLO verification timing and thresholds, Allowed(fault type), undo operators, minimum evidence families.",
  experiment: "Experiment plan defaults (configs/experiment.yaml). No schema on the server: edited as JSON.",
};

function Editor({ kind, schema, base, onSaved }: { kind: ConfigKind; schema: JsonSchema | null; base: ConfigVersion | undefined; onSaved: (v: ConfigVersion) => void }) {
  const qc = useQueryClient();
  const staff = useIsStaff();
  const noSecrets = kind === "llm";
  const initial = (noSecrets ? redact(base?.data ?? {}) : (base?.data ?? {})) as Record<string, unknown>;
  const [draft, setDraft] = useState<Record<string, unknown>>(initial);
  const [mode, setMode] = useState<"form" | "json">(schema ? "form" : "json");
  const [comment, setComment] = useState("");
  const [errors, setErrors] = useState<FieldErrors>(new Map());
  const [message, setMessage] = useState<string | null>(null);
  const changes = diffConfigs(base?.data ?? {}, draft).length;

  const save = useMutation({
    mutationFn: () => {
      const leaked = noSecrets ? secretPaths(draft) : [];
      if (leaked.length) throw new Error(`credentials are not allowed in LLM configs: ${leaked.join(", ")}`);
      return api.saveConfig(kind, draft, comment.trim());
    },
    onMutate: () => {
      setErrors(new Map());
      setMessage(null);
    },
    onSuccess: (v) => {
      qc.invalidateQueries({ queryKey: ["configs", kind] });
      onSaved(v);
      toast({ title: `Saved ${kind} v${v.version}`, description: "Stored and marked active here; services still read configs/*.yaml.", variant: "success" });
    },
    onError: (e) => {
      toast({ title: `${kind} config not saved`, description: e instanceof ApiError ? (e.status === 400 ? e.detail : writeError(e)) : String((e as Error).message ?? e), variant: "destructive" });
      if (e instanceof ApiError && e.status === 400 && e.body && typeof e.body === "object") {
        setErrors(fieldErrors((e.body as { errors?: unknown }).errors));
        setMessage(e.detail);
      } else setMessage(e instanceof ApiError ? writeError(e) : String((e as Error).message ?? e));
    },
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <SlidersHorizontal className="size-4 text-muted-foreground" aria-hidden />
          Editing from {base ? `v${base.version}` : "an empty config"}
        </CardTitle>
        {base?.is_active && <Badge variant="success">active</Badge>}
        <Badge variant={changes ? "warning" : "secondary"}>{changes ? `${changes} changed value(s)` : "no changes"}</Badge>
        {schema && (
          <div className="ml-auto inline-flex h-8 items-center rounded-lg bg-muted p-0.5" role="group" aria-label="editor mode">
            {(["form", "json"] as const).map((m) => (
              <button
                key={m}
                type="button"
                aria-pressed={mode === m}
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground",
                  mode === m && "bg-background text-foreground shadow-sm",
                )}
                onClick={() => setMode(m)}
              >
                {m === "form" ? <SlidersHorizontal className="size-3.5" aria-hidden /> : <Braces className="size-3.5" aria-hidden />}
                {m === "form" ? "Form" : "JSON"}
              </button>
            ))}
          </div>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {mode === "form" && schema ? (
          <SchemaForm schema={schema} value={draft} onChange={setDraft} errors={errors} noSecrets={noSecrets} />
        ) : (
          <JsonField key={`json-${mode}`} value={draft} onChange={(v) => v && typeof v === "object" && !Array.isArray(v) && setDraft(v as Record<string, unknown>)} noSecrets={noSecrets} rows={24} />
        )}

        {(message || errors.size > 0) && (
          <Callout variant="destructive">
            {message && <p className="font-medium">{message}</p>}
            {errors.size > 0 && (
              <ul className="mt-1 list-disc pl-5 text-xs">
                {[...errors].map(([path, msgs]) => (
                  <li key={path}>
                    <span className="font-mono">{path || "(root)"}</span>: {msgs.join("; ")}
                  </li>
                ))}
              </ul>
            )}
          </Callout>
        )}
        {!staff && <Callout variant="warning">Read-only: {STAFF_ONLY}</Callout>}
      </CardContent>
      <CardFooter className="flex-col items-stretch gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Input className="min-w-64 flex-1" placeholder="comment (what and why)" aria-label="comment" maxLength={240} value={comment} onChange={(e) => setComment(e.target.value)} />
          <Tooltip content={staff ? undefined : STAFF_ONLY}>
            <span tabIndex={staff ? -1 : 0}>
              <Button disabled={!staff || save.isPending || changes === 0} onClick={() => save.mutate()}>
                <Save aria-hidden />
                {save.isPending ? "Saving…" : "Save as new version"}
              </Button>
            </span>
          </Tooltip>
        </div>
        <p className="text-xs text-muted-foreground">Saving creates the next version and marks it active in this history. It does not change the configuration of a running stand: services read configs/*.yaml when they start.</p>
      </CardFooter>
    </Card>
  );
}

function KindSettings({ kind }: { kind: ConfigKind }) {
  const qc = useQueryClient();
  const staff = useIsStaff();
  const versions = useQuery({ queryKey: ["configs", kind], queryFn: () => api.configVersions(kind) });
  const schema = useQuery({ queryKey: ["configs", kind, "schema"], queryFn: () => api.configSchema(kind), staleTime: Infinity });
  const [selected, setSelected] = useState<number | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const activate = useMutation({
    mutationFn: (version: number) => api.activateConfig(kind, version),
    onSuccess: (v) => {
      setSaved(`v${v.version} is now marked active in the history (services keep reading configs/*.yaml).`);
      qc.invalidateQueries({ queryKey: ["configs", kind] });
      toast({ title: `${kind} v${v.version} marked active`, description: "Stored here only; services read configs/*.yaml at start.", variant: "success" });
    },
    onError: (e) => toast({ title: "Activation failed", description: writeError(e), variant: "destructive" }),
  });

  if (versions.isLoading || schema.isLoading)
    return (
      <div className="flex flex-col gap-4" role="status" aria-label="Loading">
        <Skeleton className="h-4 w-3/4" />
        <Skeleton className="h-72 w-full rounded-xl" />
        <DataTableSkeleton columns={5} rows={3} />
      </div>
    );
  if (versions.isError) return <Callout variant="destructive">{errorText(versions.error)}</Callout>;
  const list = versions.data ?? [];
  const active = list.find((v) => v.is_active);
  const baseV = selected ?? active?.version ?? list[0]?.version ?? null;
  const base = list.find((v) => v.version === baseV);

  return (
    <div className="flex flex-col gap-5">
      <p className="text-sm text-muted-foreground">{NOTES[kind]}</p>
      {schema.isError && <Callout variant="warning">Schema unavailable ({errorText(schema.error)}); JSON editor only.</Callout>}
      {saved && <Callout variant="success">{saved}</Callout>}
      {activate.isError && <Callout variant="destructive">{writeError(activate.error)}</Callout>}
      <Editor
        key={`${kind}-${baseV ?? "none"}`}
        kind={kind}
        schema={schema.data ?? null}
        base={base}
        onSaved={(v) => {
          setSelected(v.version);
          setSaved(`Saved v${v.version} and marked it active in the history (services keep reading configs/*.yaml).`);
        }}
      />
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <History className="size-4 text-muted-foreground" aria-hidden />
            Version history
          </CardTitle>
          <CardDescription>Newest first. Pick a version to edit from it, compare two versions, or activate an older one.</CardDescription>
        </CardHeader>
        <CardContent>
          {list.length === 0 ? (
            <EmptyState compact icon={History} title="No versions yet" description="Run `manage.py seed_configs`." />
          ) : (
            <VersionHistory
              versions={list}
              selected={baseV}
              onSelect={(v) => {
                setSaved(null);
                setSelected(v);
              }}
              onActivate={(v) => activate.mutate(v)}
              activating={activate.isPending}
              canActivate={staff}
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}

export function SettingsPage() {
  const [params, setParams] = useSearchParams();
  const kind = (KINDS.find((k) => k.id === params.get("kind"))?.id ?? "detector") as ConfigKind;
  return (
    <div className="flex flex-col gap-5">
      <PageHeader icon={NAV.icon} title="Settings" description={NAV.description} />
      <Callout variant="warning" data-testid="settings-banner">
        <span className="font-medium">Versions are stored and snapshotted here; services read configs/*.yaml at start.</span>{" "}
        <span className="text-muted-foreground">Editing or activating a version here does not change a running matrix or any running service: apply a change by editing the YAML and restarting the service.</span>
      </Callout>
      <Tabs value={kind} onValueChange={(id) => setParams({ kind: id }, { replace: true })}>
        <TabsList>
          {KINDS.map((k) => (
            <TabsTrigger key={k.id} value={k.id}>
              <k.icon aria-hidden />
              {k.label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value={kind}>
          <KindSettings key={kind} kind={kind} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
