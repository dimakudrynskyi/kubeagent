/** Client-side mirror of `apps.configs.validation.secret_paths`: LLM configs never carry credentials.
 * A key whose word segments name a credential (api_key, apiKey, access-token, client_secret, password…)
 * or a value that looks like an Anthropic/Google API key is refused before it is sent; the server
 * refuses it too. `max_tokens` / `tokens_in` are settings, not credentials ("tokens" is not a segment). */
const SECRET_SEGMENTS = new Set(["key", "apikey", "token", "secret", "secrets", "password", "passwd", "pwd", "credential", "credentials"]);
const SECRET_VALUE = /^(sk-ant-|AIza)/;
const SEGMENT = /[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+/g;

export const segments = (key: string) => (key.match(SEGMENT) ?? []).map((s) => s.toLowerCase());
export const isSecretKey = (key: string) => segments(key).some((s) => SECRET_SEGMENTS.has(s));

export function secretPaths(data: unknown, path = ""): string[] {
  const found: string[] = [];
  if (Array.isArray(data)) data.forEach((v, i) => found.push(...secretPaths(v, `${path}[${i}]`)));
  else if (data && typeof data === "object") {
    for (const [k, v] of Object.entries(data as Record<string, unknown>)) {
      const here = path ? `${path}.${k}` : k;
      if (isSecretKey(k)) found.push(here);
      found.push(...secretPaths(v, here));
    }
  } else if (typeof data === "string" && SECRET_VALUE.test(data)) found.push(path);
  return found;
}

/** Copy of `data` with secret-looking keys and values replaced, so a leaked credential is never displayed. */
export function redact(data: unknown): unknown {
  if (Array.isArray(data)) return data.map(redact);
  if (data && typeof data === "object") {
    return Object.fromEntries(Object.entries(data as Record<string, unknown>).map(([k, v]) => [k, isSecretKey(k) ? "«redacted»" : redact(v)]));
  }
  if (typeof data === "string" && SECRET_VALUE.test(data)) return "«redacted»";
  return data;
}
