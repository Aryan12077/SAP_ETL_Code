import { createContext, useContext, type ReactNode } from "react";
import type { BackendCapabilities } from "../types/domain";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";

interface CapCtx { capabilities: BackendCapabilities | null; reload: () => void; error?: unknown }
const Ctx = createContext<CapCtx>({ capabilities: null, reload: () => {} });

export function CapabilitiesProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const { data, reload, error } = useAsync(() => api.getCapabilities(), [api]);
  return <Ctx.Provider value={{ capabilities: data ?? null, reload, error }}>{children}</Ctx.Provider>;
}
export const useCapabilities = () => useContext(Ctx);
