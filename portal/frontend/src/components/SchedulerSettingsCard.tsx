import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { fmtIst } from "../lib/format";
import type { NotificationSettingsInput } from "../types/domain";
import { Alert, Badge, Button, Card, Checkbox, ErrorAlert, Field, Loading, PasswordInput, useToast } from "./ui";
import { ApiError } from "../api";
import { useAuth } from "./AuthContext";

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Settings → Scheduler & e-mail alerts (administrators). */
export function SchedulerSettingsCard() {
  const api = useApi();
  const toast = useToast();
  const { isAdmin } = useAuth();
  const ov = useAsync(() => api.getScheduler(), [api]);
  const notif = useAsync(() => (isAdmin ? api.getNotifications() : Promise.resolve(null)), [api, isAdmin]);
  const [f, setF] = useState<NotificationSettingsInput | null>(null);
  const [recipients, setRecipients] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test" | "sched">("");
  const [testErr, setTestErr] = useState<unknown>(null);

  useEffect(() => {
    if (!notif.data) return;
    const { hasPassword: _h, lastSent: _s, lastError: _e, ...rest } = notif.data;
    setF(rest);
    setRecipients(notif.data.recipients.join(", "));
  }, [notif.data]);

  if (ov.loading && !ov.data) return <Card title="Scheduler & e-mail alerts"><Loading /></Card>;
  if (ov.error) return <Card title="Scheduler & e-mail alerts"><ErrorAlert error={ov.error} /></Card>;
  const o = ov.data!;
  const list = recipients.split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean);
  const badMail = list.filter((x) => !EMAIL.test(x));
  const fromBad = !!f?.fromAddress && !EMAIL.test(f.fromAddress);

  async function saveSched(patch: Partial<typeof o.settings>) {
    setBusy("sched");
    try { await api.saveSchedulerSettings({ ...o.settings, ...patch }); toast("Scheduler settings saved."); ov.reload(); }
    catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(""); }
  }
  async function save() {
    if (!f) return;
    setBusy("save");
    try {
      await api.saveNotifications({ ...f, recipients: list, password: password || undefined });
      setPassword(""); toast("E-mail alert settings saved."); notif.reload();
    } catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(""); }
  }
  async function test() {
    setBusy("test"); setTestErr(null);
    try { await api.testNotifications(); toast(`Test e-mail sent to ${list.join(", ")}.`); notif.reload(); }
    catch (e) { setTestErr(e); notif.reload(); }
    finally { setBusy(""); }
  }
  const set = (p: Partial<NotificationSettingsInput>) => setF((x) => (x ? { ...x, ...p } : x));

  return (
    <Card title="Scheduler & e-mail alerts" subtitle={`Scheduled pipelines run in ${o.timezone} while the portal API is running.`}>
      <dl className="kv">
        <dt>Scheduler</dt>
        <dd>{!o.settings.enabled ? <Badge kind="warn">Turned off</Badge> : o.running ? <Badge kind="ok">Running</Badge> : <Badge kind="err">Not running</Badge>}
          {o.lastTick && <span className="subtle small"> · last check {fmtIst(o.lastTick)}</span>}</dd>
        <dt>Scheduled pipelines</dt>
        <dd>{o.pipelines.length === 0 ? <span className="subtle">None yet: set a schedule in step 5 of a pipeline.</span> : (
          <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
            {o.pipelines.map((p) => <li key={p.pipelineId}><Link to={`/pipelines/${p.pipelineId}?tab=schedule`}>{p.pipelineName}</Link> — {p.schedule}
              {p.nextRun ? <span className="subtle"> · next {fmtIst(p.nextRun)}</span> : <span className="subtle"> · {p.status !== "active" ? p.status : "paused"}</span>}</li>)}
          </ul>)}</dd>
      </dl>
      {o.lastError && <div className="mt-8"><Alert kind="err" title="Last scheduler error">{o.lastError}</Alert></div>}
      {!o.running && o.settings.enabled && <div className="mt-8"><Alert kind="warn" title="The scheduler is not running">
        It starts with the portal API. Restart the API; set PORTAL_SCHEDULER=1 if it was turned off.</Alert></div>}

      {isAdmin && <>
        <div className="grid grid-6 mt-16">
          <Field className="span-2" label="Scheduler">
            <Checkbox checked={o.settings.enabled} onChange={(v) => saveSched({ enabled: v })} label="Start scheduled runs" disabled={busy === "sched"} />
          </Field>
          <Field className="span-2" label="Runs at the same time" hint="More wait in a queue (SAP load)">
            <select className="select" value={o.settings.maxConcurrent} disabled={busy === "sched"} onChange={(e) => saveSched({ maxConcurrent: Number(e.target.value) })}>
              {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </Field>
          <Field className="span-2" label="Missed runs" hint="Times that passed while the API was not running">
            <Checkbox checked={o.settings.catchUpMissed} onChange={(v) => saveSched({ catchUpMissed: v })} disabled={busy === "sched"}
              label="Run once when the API starts again" />
          </Field>
        </div>

        <h4 className="mt-16 mb-8">E-mail alerts</h4>
        {notif.error && <ErrorAlert error={notif.error} />}
        {!f ? <Loading /> : <>
          <p className="subtle small" style={{ marginTop: 0 }}>One e-mail per check lists every missed, skipped or failed scheduled run with the pipeline,
            the scheduled time and the reason (for failures: the error, the failed tables and the hint).</p>
          <div className="grid grid-6">
            <Field className="span-6" label="Send alerts to" error={badMail.length ? `Not an e-mail address: ${badMail.join(", ")}` : undefined}
              hint="One or more addresses, separated by commas">
              <input className="input" value={recipients} onChange={(e) => setRecipients(e.target.value)} placeholder="you@company.com" />
            </Field>
            <Field className="span-3" label="SMTP server" hint="e.g. smtp.office365.com or smtp.gmail.com">
              <input className="input mono" value={f.smtpHost} onChange={(e) => set({ smtpHost: e.target.value })} />
            </Field>
            <Field className="span-1" label="Port">
              <input className="input mono" inputMode="numeric" value={f.smtpPort} onChange={(e) => set({ smtpPort: Number(e.target.value.replace(/\D/g, "")) || 0 })} />
            </Field>
            <Field className="span-2" label="Security">
              <select className="select" value={f.security} onChange={(e) => {
                const security = e.target.value as typeof f.security;
                set({ security, smtpPort: security === "ssl" ? 465 : security === "starttls" && f.smtpPort === 465 ? 587 : f.smtpPort });
              }}>
                <option value="starttls">STARTTLS (587)</option><option value="ssl">SSL (465)</option><option value="none">None (25)</option>
              </select>
            </Field>
            <Field className="span-3" label="User name" hint="Usually the mailbox address">
              <input className="input" value={f.username} onChange={(e) => set({ username: e.target.value })} autoComplete="off" />
            </Field>
            <Field className="span-3" label="Password" hint={notif.data?.hasPassword ? "Stored in Windows Credential Manager. Leave empty to keep it." : "Gmail / Outlook.com: an app password"}>
              <PasswordInput value={password} onChange={setPassword} placeholder={notif.data?.hasPassword ? "••••••• (stored)" : ""} />
            </Field>
            <Field className="span-3" label="Sender address" error={fromBad ? "Not an e-mail address" : undefined} hint="Empty: the user name">
              <input className="input" value={f.fromAddress} onChange={(e) => set({ fromAddress: e.target.value })} />
            </Field>
            <Field className="span-3" label="Portal address in e-mails">
              <input className="input mono" value={f.portalUrl} onChange={(e) => set({ portalUrl: e.target.value })} />
            </Field>
            <Field className="span-6" label="Server certificate"
              hint={f.verifyTls === false ? "Not checked: anyone able to intercept the connection could read the e-mails and the password. Use only for an internal server you trust." : "Recommended. The SMTP server name must be one the server's certificate is issued for."}>
              <Checkbox checked={f.verifyTls !== false} onChange={(v) => set({ verifyTls: v })} label="Verify the server certificate" />
            </Field>
            <Field className="span-6" label="Send an e-mail for">
              <div className="row gap-16">
                <Checkbox checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Alerts on" />
                <Checkbox checked={f.notifyMissed} onChange={(v) => set({ notifyMissed: v })} label="Missed / skipped runs" disabled={!f.enabled} />
                <Checkbox checked={f.notifyFailures} onChange={(v) => set({ notifyFailures: v })} label="Failed runs" disabled={!f.enabled} />
              </div>
            </Field>
          </div>
          {testErr ? <div className="mt-8"><Alert kind="err" title="The test e-mail was not sent">
              {(testErr as Error).message}
              {testErr instanceof ApiError && testErr.hint && <div className="mt-8"><b>What to do:</b> {testErr.hint}</div>}
            </Alert></div>
            : notif.data?.lastError && <div className="mt-8"><Alert kind="err" title={`Last e-mail failed (${fmtIst(notif.data.lastError.at)})`}>{notif.data.lastError.message}</Alert></div>}
          {notif.data?.lastSent && <p className="subtle small">Last e-mail sent {fmtIst(notif.data.lastSent)}.</p>}
          <div className="row gap-8 mt-12">
            <Button variant="primary" loading={busy === "save"} disabled={badMail.length > 0 || fromBad || (f.enabled && (!list.length || !f.smtpHost.trim()))} onClick={save}>Save e-mail settings</Button>
            <Button loading={busy === "test"} disabled={!notif.data?.smtpHost || !notif.data?.recipients.length} onClick={test}
              title="Uses the saved settings">Send test e-mail</Button>
            {f.enabled && (!list.length || !f.smtpHost.trim()) && <span className="subtle small">Enter the SMTP server and at least one address to turn alerts on.</span>}
          </div>
        </>}
      </>}
    </Card>
  );
}
