/** Config editing: a small JSON-schema-driven form (the pydantic schemas of `policy` and `llm` are flat:
 * scalars, nullable scalars, enum arrays, maps keyed by an enum or by free names, one `$ref` level) and a
 * plain JSON editor for kinds without a schema. Server validation errors (pydantic `loc` paths) are shown
 * next to the fields they name. */
import { Info, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import type { JsonSchema } from "../api";
import { isSecretKey, secretPaths } from "../lib/secrets";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { fieldClass } from "./ui/input";
import { Select } from "./ui/select";

export type FieldErrors = Map<string, string[]>;

type Ctx = { root: JsonSchema; errors: FieldErrors; noSecrets: boolean };

/** Pydantic error list (`[{loc, msg}]`) → path → messages. */
export function fieldErrors(errors: unknown): FieldErrors {
  const out: FieldErrors = new Map();
  if (!Array.isArray(errors)) return out;
  for (const e of errors) {
    if (!e || typeof e !== "object") continue;
    const loc = Array.isArray((e as { loc?: unknown }).loc) ? ((e as { loc: unknown[] }).loc as unknown[]).map(String).join(".") : "";
    const msg = String((e as { msg?: unknown }).msg ?? JSON.stringify(e));
    out.set(loc, [...(out.get(loc) ?? []), msg]);
  }
  return out;
}

function resolve(schema: JsonSchema | undefined, root: JsonSchema): JsonSchema {
  let s = schema ?? {};
  for (let i = 0; i < 5 && typeof s.$ref === "string"; i++) {
    const name = s.$ref.replace(/^#\/(\$defs|definitions)\//, "");
    s = { ...(root.$defs?.[name] ?? root.definitions?.[name] ?? {}), ...Object.fromEntries(Object.entries(s).filter(([k]) => k !== "$ref")) };
  }
  return s;
}

/** `{inner, nullable}` of `anyOf: [X, {type: null}]`. */
function unwrap(schema: JsonSchema, root: JsonSchema): { inner: JsonSchema; nullable: boolean } {
  const s = resolve(schema, root);
  if (Array.isArray(s.anyOf)) {
    const branches = s.anyOf as JsonSchema[];
    const nonNull = branches.filter((b) => b.type !== "null");
    if (nonNull.length === 1) return { inner: { ...resolve(nonNull[0], root), title: s.title, description: s.description, default: s.default }, nullable: nonNull.length < branches.length };
  }
  return { inner: s, nullable: false };
}

/** Value for a new map entry: the defaults of an object schema. */
function skeleton(schema: JsonSchema, root: JsonSchema): unknown {
  const s = resolve(schema, root);
  if (s.type === "object" && s.properties) {
    return Object.fromEntries(Object.entries(s.properties as Record<string, JsonSchema>).filter(([, p]) => "default" in p).map(([k, p]) => [k, p.default]));
  }
  if (s.type === "array") return [];
  return s.default ?? null;
}

function Errors({ path, ctx }: { path: string; ctx: Ctx }) {
  const errs = ctx.errors.get(path);
  if (!errs?.length) return null;
  return <p className="text-xs text-destructive-text">{errs.join("; ")}</p>;
}

const input = cn(fieldClass, "h-8 py-1");

/** Free JSON for a sub-tree (e.g. `options`) or a whole config; propagates only parseable, credential-free JSON. */
export function JsonField({ value, onChange, noSecrets, rows = 6 }: { value: unknown; onChange: (v: unknown) => void; noSecrets: boolean; rows?: number }) {
  const [text, setText] = useState(() => JSON.stringify(value ?? {}, null, 2));
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="flex flex-col gap-1">
      <textarea
        className={cn(fieldClass, "py-2 font-mono text-xs leading-relaxed")}
        aria-invalid={error ? true : undefined}
        rows={rows}
        spellCheck={false}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          let parsed: unknown;
          try {
            parsed = JSON.parse(e.target.value);
          } catch (err) {
            setError(`invalid JSON: ${(err as Error).message}`);
            return;
          }
          const leaked = noSecrets ? secretPaths(parsed) : [];
          if (leaked.length) {
            setError(`credentials are not allowed here (API keys live in Secrets / .env): ${leaked.join(", ")}`);
            return;
          }
          setError(null);
          onChange(parsed);
        }}
      />
      {error && <p className="text-xs text-destructive-text">{error}</p>}
    </div>
  );
}

function Label({ schema, name, required }: { schema: JsonSchema; name: string; required?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground" title={schema.description}>
      <span className="font-mono">{name}</span>
      {required && <span className="text-destructive">*</span>}
      {schema.description && <Info aria-hidden className="size-3 opacity-70" />}
    </span>
  );
}

function Field({ schema, value, onChange, path, name, required, ctx }: { schema: JsonSchema; value: unknown; onChange: (v: unknown) => void; path: string; name: string; required?: boolean; ctx: Ctx }) {
  const { inner, nullable } = unwrap(schema, ctx.root);
  const type = inner.type;
  const placeholder = inner.default !== undefined ? `default ${JSON.stringify(inner.default)}` : nullable ? "null" : "";
  const label = <Label schema={inner} name={name} required={required} />;

  // Scalars --------------------------------------------------------------------------------------
  if (Array.isArray(inner.enum)) {
    return (
      <label className="flex flex-col gap-1.5">
        {label}
        <Select className="h-8" value={value == null ? "" : String(value)} onChange={(e) => onChange(e.target.value === "" ? (nullable ? null : undefined) : e.target.value)}>
          <option value="">{nullable ? "(null)" : "(unset)"}</option>
          {(inner.enum as unknown[]).map((o) => (
            <option key={String(o)} value={String(o)}>
              {String(o)}
            </option>
          ))}
        </Select>
        <Errors path={path} ctx={ctx} />
      </label>
    );
  }
  if (type === "boolean") {
    return (
      <label className="flex items-center gap-2 self-end pb-1.5">
        <input type="checkbox" className="size-4" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
        {label}
        <Errors path={path} ctx={ctx} />
      </label>
    );
  }
  if (type === "integer" || type === "number") {
    return (
      <label className="flex flex-col gap-1.5">
        {label}
        <input
          type="number"
          step={type === "integer" ? 1 : "any"}
          className={input}
          placeholder={placeholder}
          value={typeof value === "number" ? value : ""}
          onChange={(e) => onChange(e.target.value === "" ? (nullable ? null : undefined) : Number(e.target.value))}
        />
        <Errors path={path} ctx={ctx} />
      </label>
    );
  }
  if (type === "string") {
    return (
      <label className="flex flex-col gap-1.5">
        {label}
        <input
          type={inner.format === "date" ? "date" : "text"}
          className={input}
          placeholder={placeholder}
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value === "" ? (nullable ? null : undefined) : e.target.value)}
        />
        <Errors path={path} ctx={ctx} />
      </label>
    );
  }

  // Enum arrays → checkbox set --------------------------------------------------------------------
  const items = inner.items ? resolve(inner.items, ctx.root) : null;
  if (type === "array" && items && Array.isArray(items.enum)) {
    const current = Array.isArray(value) ? (value as unknown[]) : [];
    return (
      <div className="flex flex-col gap-1.5">
        {label}
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
          {(items.enum as string[]).map((o) => (
            <label key={o} className="flex cursor-pointer items-center gap-1.5 font-mono text-xs">
              <input
                type="checkbox"
                className="size-3.5"
                checked={current.includes(o)}
                onChange={(e) => onChange(e.target.checked ? (items.enum as string[]).filter((x) => x === o || current.includes(x)) : current.filter((x) => x !== o))}
              />
              {o}
            </label>
          ))}
        </div>
        <Errors path={path} ctx={ctx} />
      </div>
    );
  }

  // Objects ---------------------------------------------------------------------------------------
  if (type === "object" && inner.properties) {
    return (
      <fieldset className="flex flex-col gap-2 rounded-lg border border-border bg-card p-4">
        <legend className="px-1">{label}</legend>
        <ObjectFields schema={inner} value={value} onChange={onChange} path={path} ctx={ctx} />
      </fieldset>
    );
  }
  if (type === "object" && inner.additionalProperties && typeof inner.additionalProperties === "object") {
    return (
      <fieldset className="flex flex-col gap-2 rounded-lg border border-border bg-card p-4">
        <legend className="px-1">{label}</legend>
        <MapField schema={inner} value={value} onChange={onChange} path={path} ctx={ctx} />
        <Errors path={path} ctx={ctx} />
      </fieldset>
    );
  }

  // Anything else (free objects such as `options`, other arrays) → JSON ------------------------------
  return (
    <div className="flex flex-col gap-1.5">
      {label}
      <JsonField value={value ?? (type === "array" ? [] : {})} onChange={onChange} noSecrets={ctx.noSecrets} rows={3} />
      <Errors path={path} ctx={ctx} />
    </div>
  );
}

function ObjectFields({ schema, value, onChange, path, ctx }: { schema: JsonSchema; value: unknown; onChange: (v: unknown) => void; path: string; ctx: Ctx }) {
  const obj = value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
  const required = new Set<string>(schema.required ?? []);
  const props = Object.entries((schema.properties ?? {}) as Record<string, JsonSchema>);
  const isScalar = (p: JsonSchema) => {
    const { inner } = unwrap(p, ctx.root);
    return Array.isArray(inner.enum) || ["integer", "number", "string", "boolean"].includes(inner.type);
  };
  const set = (k: string, v: unknown) => {
    const next = { ...obj };
    if (v === undefined) delete next[k];
    else next[k] = v;
    onChange(next);
  };
  const scalars = props.filter(([, p]) => isScalar(p));
  const complex = props.filter(([, p]) => !isScalar(p));
  return (
    <div className="flex flex-col gap-3">
      <Errors path={path} ctx={ctx} />
      {scalars.length > 0 && (
        <div className="grid grid-cols-1 gap-x-4 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
          {scalars.map(([k, p]) => (
            <Field key={k} schema={p} name={k} required={required.has(k)} value={obj[k]} onChange={(v) => set(k, v)} path={path ? `${path}.${k}` : k} ctx={ctx} />
          ))}
        </div>
      )}
      {complex.map(([k, p]) => (
        <Field key={k} schema={p} name={k} required={required.has(k)} value={obj[k]} onChange={(v) => set(k, v)} path={path ? `${path}.${k}` : k} ctx={ctx} />
      ))}
    </div>
  );
}

function MapField({ schema, value, onChange, path, ctx }: { schema: JsonSchema; value: unknown; onChange: (v: unknown) => void; path: string; ctx: Ctx }) {
  const [newKey, setNewKey] = useState("");
  const [keyError, setKeyError] = useState<string | null>(null);
  const obj = value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
  const valueSchema = schema.additionalProperties as JsonSchema;
  const fixedKeys: string[] | null = Array.isArray(schema.propertyNames?.enum) ? schema.propertyNames.enum : null;
  const keys = fixedKeys ?? Object.keys(obj);
  const set = (k: string, v: unknown) => {
    const next = { ...obj };
    if (v === undefined) delete next[k];
    else next[k] = v;
    onChange(next);
  };
  return (
    <div className="flex flex-col gap-3">
      {keys.map((k) => (
        <div key={k} className="flex items-start gap-2">
          <div className="flex-1">
            <Field schema={valueSchema} name={k} value={obj[k]} onChange={(v) => set(k, v)} path={path ? `${path}.${k}` : k} ctx={ctx} />
          </div>
          {!fixedKeys && (
            <Button variant="ghost" size="xs" className="mt-5 text-destructive-text hover:bg-destructive-bg hover:text-destructive-text" onClick={() => set(k, undefined)} aria-label={`remove ${k}`}>
              <Trash2 aria-hidden />
              remove
            </Button>
          )}
        </div>
      ))}
      {!fixedKeys && (
        <div className="flex flex-col gap-1">
          <div className="flex gap-2">
            <input className={cn(input, "max-w-64")} placeholder="new key" value={newKey} onChange={(e) => setNewKey(e.target.value)} />
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const k = newKey.trim();
                if (!k) return;
                if (k in obj) return setKeyError(`${k} exists`);
                if (ctx.noSecrets && isSecretKey(k)) return setKeyError("credential-like keys are not allowed (API keys live in Secrets / .env)");
                setKeyError(null);
                setNewKey("");
                set(k, skeleton(valueSchema, ctx.root));
              }}
            >
              <Plus aria-hidden />
              add
            </Button>
          </div>
          {keyError && <p className="text-xs text-destructive-text">{keyError}</p>}
        </div>
      )}
    </div>
  );
}

/** Form for a whole config object described by `schema` (root of a pydantic JSON schema). */
export function SchemaForm({ schema, value, onChange, errors, noSecrets = false }: { schema: JsonSchema; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; errors: FieldErrors; noSecrets?: boolean }) {
  const ctx: Ctx = { root: schema, errors, noSecrets };
  return <ObjectFields schema={resolve(schema, schema)} value={value} onChange={(v) => onChange(v as Record<string, unknown>)} path="" ctx={ctx} />;
}
