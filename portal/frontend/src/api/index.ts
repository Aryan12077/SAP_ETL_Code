import { createContext, useContext } from "react";
import type { ApiService } from "./types";
import { HttpApiService } from "./http";
import { MockApiService } from "./mock/mockService";

export { ApiError } from "./types";
export type { ApiService } from "./types";

const MODE = (import.meta.env.VITE_API_MODE ?? "mock") as "mock" | "http";
const BASE = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";

export function createApi(): ApiService {
  return MODE === "http" ? new HttpApiService(BASE) : new MockApiService();
}

export const ApiContext = createContext<ApiService | null>(null);

export function useApi(): ApiService {
  const api = useContext(ApiContext);
  if (!api) throw new Error("ApiContext missing");
  return api;
}

export const API_BASE_URL = BASE;
