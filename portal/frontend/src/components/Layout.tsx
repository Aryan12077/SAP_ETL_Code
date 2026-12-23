import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useApi } from "../api";
import { Icon } from "./ui";
import { useCapabilities } from "./AppContext";
import { roleLabel, useAuth } from "./AuthContext";

const NAV = [
  { to: "/", label: "Dashboard", icon: "dashboard", end: true },
  { to: "/clients", label: "Clients", icon: "clients" },
  { to: "/connections", label: "Connections", icon: "plug" },
  { to: "/pipelines", label: "Extraction Pipelines", icon: "pipeline", end: true },
  { to: "/sql-templates", label: "SQL Templates", icon: "layers" },
  { to: "/query-tool", label: "SAP Query Tool", icon: "terminal" },
  { to: "/tcode-analyser", label: "T-code Analyser", icon: "listCheck" },
  { to: "/tcodes", label: "SAP T-codes", icon: "search" },
  { to: "/configurations", label: "Pipeline Configurations", icon: "sliders" },
  { to: "/executions", label: "Execution History", icon: "history" },
  { to: "/logs", label: "Logs", icon: "logs" },
  { to: "/settings", label: "Settings", icon: "settings" },
];

const TITLES: [RegExp, string][] = [
  [/^\/$/, "Dashboard"], [/^\/clients/, "Clients"], [/^\/connections/, "Connections"],
  [/^\/pipelines\/new/, "Create pipeline"], [/^\/pipelines\/[^/]+\/edit/, "Edit pipeline"], [/^\/pipelines\/.+/, "Pipeline"],
  [/^\/pipelines/, "Extraction Pipelines"], [/^\/configurations/, "Pipeline Configurations"],
  [/^\/executions/, "Execution History"], [/^\/logs/, "Logs"], [/^\/settings/, "Settings"],
  [/^\/account/, "My account"], [/^\/tcodes/, "SAP T-codes"], [/^\/sql-templates/, "SQL templates"], [/^\/query-tool/, "SAP Query Tool"], [/^\/tcode-analyser/, "SAP T-code Analyser"], [/^\/pipelines\/[^/]+\/transformations/, "Transformation step"], [/^\/admin\/users/, "Users & permissions"], [/^\/admin\/activity/, "Activity log"],
];

export function Layout() {
  const api = useApi();
  const { capabilities } = useCapabilities();
  const loc = useLocation();
  const title = TITLES.find(([r]) => r.test(loc.pathname))?.[1] ?? "";
  const { user, can, isAdmin, logout } = useAuth();
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">S→P</div>
          <div><div className="brand-name">SAP Integration Portal</div><div className="brand-sub">SAP ECC · S/4HANA → PostgreSQL</div></div>
        </div>
        <div className="nav-section">Workspace</div>
        {NAV.slice(0, 8).map((n) => <NavItem key={n.to} {...n} />)}
        <div className="nav-section">Operations</div>
        {NAV.slice(8, 11).map((n) => <NavItem key={n.to} {...n} />)}
        <div className="nav-section">System</div>
        {NAV.slice(11).map((n) => <NavItem key={n.to} {...n} />)}
        {isAdmin && <>
          <div className="nav-section">Administration</div>
          <NavItem to="/admin/users" label="Users & permissions" icon="key" />
          <NavItem to="/admin/activity" label="Activity log" icon="clock" />
        </>}
        <div className="sidebar-foot">
          API: {api.mode === "mock" ? "mock (demo)" : "live"}<br />
          {capabilities ? capabilities.backendVersion : "…"}
        </div>
      </aside>
      <div className="main">
        {api.mode === "mock" && (
          <div className="demo-banner" role="note">
            <Icon name="alert" size={14} />
            <span><b>Demo mode.</b> Clients, connections, pipelines, run history and connection tests come from the in-browser mock API.
              Nothing is read from SAP or written to PostgreSQL. Set <code>VITE_API_MODE=http</code> to use the Python backend.</span>
          </div>
        )}
        <header className="topbar">
          <div className="crumbs"><b>{title}</b></div>
          <div className="spacer" />
          {can("create") && <NavLink to="/pipelines/new" className="btn btn-primary btn-sm" style={{ textDecoration: "none" }}><Icon name="plus" size={14} />Create pipeline</NavLink>}
          {user && (
            <div className="user-menu">
              <NavLink to="/account" className="user-chip" title="My account">
                <span className="avatar">{(user.displayName || user.username).slice(0, 1).toUpperCase()}</span>
                <span className="col" style={{ gap: 0, lineHeight: 1.2 }}>
                  <b className="small">{user.displayName || user.username}</b>
                  <span className="subtle" style={{ fontSize: 11 }}>{roleLabel(user)}</span>
                </span>
              </NavLink>
              {api.mode === "http" && <button className="btn btn-ghost btn-sm" onClick={logout} title="Sign out"><Icon name="power" size={14} />Sign out</button>}
            </div>
          )}
        </header>
        <main className="content"><Outlet /></main>
      </div>
    </div>
  );
}

function NavItem({ to, label, icon, end }: { to: string; label: string; icon: string; end?: boolean }) {
  return (
    <NavLink to={to} end={end} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}>
      <Icon name={icon} />{label}
    </NavLink>
  );
}
