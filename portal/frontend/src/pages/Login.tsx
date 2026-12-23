/* Sign-in, first-time administrator setup and the mandatory password change. */
import { useState, type FormEvent, type ReactNode } from "react";
import { useApi } from "../api";
import { useAuth } from "../components/AuthContext";
import { Alert, Button, ErrorAlert, Field, Loading, PasswordInput } from "../components/ui";

function AuthShell({ title, subtitle, children }: { title: string; subtitle?: ReactNode; children: ReactNode }) {
  return (
    <div className="auth-shell">
      <div className="auth-card">
        <div className="auth-brand">
          <div className="brand-mark">S→P</div>
          <div><div className="auth-product">SAP Integration Portal</div><div className="subtle small">SAP ECC · S/4HANA → PostgreSQL</div></div>
        </div>
        <h1 className="auth-title">{title}</h1>
        {subtitle && <p className="muted mb-16">{subtitle}</p>}
        {children}
      </div>
    </div>
  );
}

export function AuthGate({ children }: { children: ReactNode }) {
  const { phase, error, refresh } = useAuth();
  if (phase === "loading") return <div className="auth-shell"><Loading label="Connecting to the portal API…" /></div>;
  if (phase === "error") {
    return <AuthShell title="Portal API not reachable"><ErrorAlert error={error} onRetry={refresh} /></AuthShell>;
  }
  if (phase === "setup") return <SetupForm />;
  if (phase === "login") return <LoginForm />;
  if (phase === "changePassword") return <ChangePasswordForm forced />;
  return <>{children}</>;
}

function LoginForm() {
  const api = useApi();
  const { signedIn } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setErr(null);
    try { signedIn((await api.login(username.trim(), password)).user); }
    catch (x) { setErr(x); } finally { setBusy(false); }
  }
  return (
    <AuthShell title="Sign in" subtitle="Use the account an administrator created for you.">
      <form className="col gap-16" onSubmit={submit}>
        <Field label="User name" required>
          <input className="input" autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
        </Field>
        <Field label="Password" required>
          <PasswordInput value={password} onChange={setPassword} autoComplete="current-password" id="login-password" />
        </Field>
        {err != null && <ErrorAlert error={err} />}
        <Button variant="primary" type="submit" loading={busy} disabled={!username.trim() || !password}>Sign in</Button>
        <p className="subtle small">Sign-ins are recorded in the activity log with time and IP address.</p>
      </form>
    </AuthShell>
  );
}

function SetupForm() {
  const api = useApi();
  const { signedIn } = useAuth();
  const [username, setUsername] = useState("admin");
  const [displayName, setDisplayName] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const mismatch = pw2.length > 0 && pw !== pw2;
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setErr(null);
    try { signedIn((await api.setupAdmin({ username: username.trim().toLowerCase(), displayName: displayName.trim() || undefined, password: pw })).user); }
    catch (x) { setErr(x); } finally { setBusy(false); }
  }
  return (
    <AuthShell title="Create the first administrator" subtitle="The portal has no users yet. This account manages users, permissions and clients. It can be created only once.">
      <form className="col gap-16" onSubmit={submit}>
        <div className="form-grid">
          <Field className="span-6" label="User name" required hint="a–z, 0–9, . _ -">
            <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" />
          </Field>
          <Field className="span-6" label="Display name">
            <input className="input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="e.g. Nitin Shukla" />
          </Field>
        </div>
        <Field label="Password" required hint="At least 8 characters with letters and digits.">
          <PasswordInput value={pw} onChange={setPw} id="setup-pw" />
        </Field>
        <Field label="Repeat password" required error={mismatch ? "The passwords do not match." : undefined}>
          <PasswordInput value={pw2} onChange={setPw2} id="setup-pw2" />
        </Field>
        {err != null && <ErrorAlert error={err} />}
        <Button variant="primary" type="submit" loading={busy} disabled={!username.trim() || pw.length < 8 || pw !== pw2}>Create administrator and sign in</Button>
      </form>
    </AuthShell>
  );
}

export function ChangePasswordForm({ forced, onDone }: { forced?: boolean; onDone?: () => void }) {
  const api = useApi();
  const { refresh, logout } = useAuth();
  const [cur, setCur] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setErr(null);
    try { await api.changePassword(cur, pw); setDone(true); await refresh(); onDone?.(); }
    catch (x) { setErr(x); } finally { setBusy(false); }
  }
  const form = (
    <form className="col gap-16" onSubmit={submit}>
      <Field label="Current password" required><PasswordInput value={cur} onChange={setCur} autoComplete="current-password" id="cp-cur" /></Field>
      <Field label="New password" required hint="At least 8 characters with letters and digits."><PasswordInput value={pw} onChange={setPw} id="cp-new" /></Field>
      <Field label="Repeat new password" required error={pw2 && pw !== pw2 ? "The passwords do not match." : undefined}>
        <PasswordInput value={pw2} onChange={setPw2} id="cp-new2" />
      </Field>
      {err != null && <ErrorAlert error={err} />}
      {done && !forced && <Alert kind="ok">Password changed.</Alert>}
      <div className="row">
        <Button variant="primary" type="submit" loading={busy} disabled={!cur || pw.length < 8 || pw !== pw2}>Change password</Button>
        {forced && <Button variant="ghost" type="button" onClick={logout}>Sign out</Button>}
        {(cur || pw || pw2) && <span className="subtle small">
          {!cur ? "Enter your current password." : pw.length < 8 ? "The new password needs at least 8 characters." : pw !== pw2 ? "Repeat the same new password." : ""}
        </span>}
      </div>
    </form>
  );
  return forced ? <AuthShell title="Set a new password" subtitle="An administrator created or reset your password. Choose your own before you continue.">{form}</AuthShell> : form;
}
