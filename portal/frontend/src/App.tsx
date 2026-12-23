import { useMemo } from "react";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { ApiContext, createApi } from "./api";
import { CapabilitiesProvider } from "./components/AppContext";
import { Layout } from "./components/Layout";
import { ConfirmProvider, ToastProvider } from "./components/ui";
import { DashboardPage } from "./pages/Dashboard";
import { ClientsPage } from "./pages/Clients";
import { ConnectionsPage } from "./pages/Connections";
import { PipelinesPage } from "./pages/Pipelines";
import { PipelineDetailPage } from "./pages/PipelineDetail";
import { PipelineWizardPage } from "./pages/wizard/PipelineWizard";
import { ConfigurationsPage } from "./pages/Configurations";
import { ExecutionsPage } from "./pages/Executions";
import { LogsPage } from "./pages/Logs";
import { SettingsPage } from "./pages/Settings";
import { EmptyState } from "./components/ui";
import { AuthProvider, useAuth } from "./components/AuthContext";
import { AuthGate } from "./pages/Login";
import { UsersPage } from "./pages/admin/Users";
import { ActivityPage } from "./pages/admin/Activity";
import { AccountPage } from "./pages/Account";
import { TcodesPage } from "./pages/Tcodes";
import { TemplatesPage } from "./pages/transforms/TemplatesPage";
import { TemplateUsePage } from "./pages/transforms/TemplateUsePage";
import { SqlEditorPage } from "./pages/transforms/SqlEditorPage";
import { QueryToolPage } from "./pages/QueryTool";
import { TcodeAnalyserPage } from "./pages/TcodeAnalyser";
import type { ReactNode } from "react";
import type { Permission } from "./types/domain";

/** Route guard: shows a notice instead of a page the user has no permission for (the API refuses anyway). */
function Guard({ perm, children }: { perm: (Permission | "admin")[]; children: ReactNode }) {
  const { can } = useAuth();
  if (can(...perm)) return <>{children}</>;
  return <EmptyState icon="key" title="You do not have permission for this page">Ask a portal administrator to grant the permission in Admin → Users.</EmptyState>;
}

export function App() {
  const api = useMemo(() => createApi(), []);
  return (
    <ApiContext.Provider value={api}>
      <AuthProvider>
      <AuthGate>
      <CapabilitiesProvider>
        <ToastProvider>
        <ConfirmProvider>
          <BrowserRouter>
            <Routes>
              <Route element={<Layout />}>
                <Route index element={<DashboardPage />} />
                <Route path="clients" element={<ClientsPage />} />
                <Route path="connections" element={<ConnectionsPage />} />
                <Route path="pipelines" element={<PipelinesPage />} />
                <Route path="pipelines/new" element={<Guard perm={["create"]}><PipelineWizardPage /></Guard>} />
                <Route path="pipelines/:id" element={<PipelineDetailPage />} />
                <Route path="pipelines/:id/edit" element={<Guard perm={["alter"]}><PipelineWizardPage /></Guard>} />
                <Route path="configurations" element={<ConfigurationsPage />} />
                <Route path="executions" element={<ExecutionsPage />} />
                <Route path="logs" element={<LogsPage />} />
                <Route path="settings" element={<SettingsPage />} />
                <Route path="account" element={<AccountPage />} />
                <Route path="tcodes" element={<TcodesPage />} />
                <Route path="sql-templates" element={<TemplatesPage />} />
                <Route path="query-tool" element={<QueryToolPage />} />
                <Route path="tcode-analyser" element={<TcodeAnalyserPage />} />
                <Route path="sql-templates/new" element={<Guard perm={["create"]}><SqlEditorPage key="tpl-new" mode="template" /></Guard>} />
                <Route path="sql-templates/:tid/edit" element={<SqlEditorPage key="tpl-edit" mode="template" />} />
                <Route path="sql-templates/:id/use" element={<TemplateUsePage />} />
                <Route path="pipelines/:pid/transformations/new" element={<Guard perm={["create"]}><SqlEditorPage key="step-new" mode="step" /></Guard>} />
                <Route path="pipelines/:pid/transformations/:sid" element={<SqlEditorPage key="step-edit" mode="step" />} />
                <Route path="admin/users" element={<Guard perm={["admin"]}><UsersPage /></Guard>} />
                <Route path="admin/activity" element={<Guard perm={["admin"]}><ActivityPage /></Guard>} />
                <Route path="*" element={<EmptyState icon="alert" title="Page not found" />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </ConfirmProvider>
        </ToastProvider>
      </CapabilitiesProvider>
      </AuthGate>
      </AuthProvider>
    </ApiContext.Provider>
  );
}
