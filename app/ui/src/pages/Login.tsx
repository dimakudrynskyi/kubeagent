import { Activity, LogIn } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "../api";
import { Button } from "../components/ui/button";
import { Card, CardContent } from "../components/ui/card";
import { Input } from "../components/ui/input";
import { FormField } from "../components/ui/label";

export function LoginPage({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api.csrf();
      await api.login(username, password);
      onLoggedIn();
      navigate("/");
    } catch (err) {
      setError(err instanceof ApiError && err.status === 401 ? "Invalid credentials" : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-dvh items-center justify-center pattern-dots bg-sidebar px-4">
      <div className="flex w-full max-w-sm animate-page-enter flex-col gap-6">
        <div className="flex flex-col items-center gap-3 text-center">
          <span className="flex size-11 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-sm">
            <Activity className="size-5" aria-hidden />
          </span>
          <div>
            <h1 className="text-xl font-bold">rcagent control plane</h1>
            <p className="text-sm text-muted-foreground">Fault localization and remediation stand</p>
          </div>
        </div>
        <Card>
          <CardContent className="pt-5">
            <form onSubmit={submit} className="flex flex-col gap-4">
              <FormField label="Username">
                <Input placeholder="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
              </FormField>
              <FormField label="Password">
                <Input type="password" placeholder="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </FormField>
              {error && <p className="text-sm text-destructive-text">{error}</p>}
              <Button type="submit" disabled={busy} className="w-full">
                <LogIn aria-hidden />
                {busy ? "Signing in…" : "Sign in"}
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
