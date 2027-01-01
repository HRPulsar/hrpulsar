import { api } from "@/lib/api";

/** HRP-1364: the client of `/api/settings/api-keys`. The shapes mirror
 * backend/app/modules/public_api/schemas.py and are held to it by
 * test_api_keys_front_back_parity.py. */

/** `skills:read` reads the skill library; `full` is a public API key made
 * before the library had keys of its own. */
export type ApiKeyScope = "full" | "skills:read";

export interface ApiKey {
  id: string;
  name: string;
  /** The first characters of the value: all that is left of it. */
  prefix: string;
  scope: ApiKeyScope;
  is_active: boolean;
  created_at: string;
  last_used_at: string | null;
}

export interface ApiKeyCreated extends ApiKey {
  /** The value itself, in this answer only. */
  key: string;
}

export interface ApiKeyList {
  items: ApiKey[];
  api_url: string;
  mcp_url: string;
  /** How many skills a library key reads right now. */
  visible_skills: number;
}

export const apiKeysApi = {
  list: () => api.get<ApiKeyList>("/settings/api-keys"),
  create: (name: string) => api.post<ApiKeyCreated>("/settings/api-keys", { name }),
  revoke: (id: string) => api.post<void>(`/settings/api-keys/${id}/revoke`),
};
