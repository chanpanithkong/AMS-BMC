import { api, refreshSession } from "../client";
import type { AuditEvent, UserSession } from "../types/admin";
import type { LoginRequest, ResetPasswordRequest, SessionResponse } from "../types/auth";

export interface MeProfile {
  id: string;
  username: string;
  email: string;
  full_name: string;
  full_name_km: string;
  phone: string;
  locale: "en" | "km";
  date_format: string;
  negative_style: string;
  mfa_enabled: boolean;
  mfa_mandatory: boolean;
  roles: string[];
  permissions: string[];
  last_login_at: string | null;
}

// SRS §13.3 — /api/v1/auth
export const authApi = {
  /** 401 INVALID_CREDENTIALS | LOCKED | MFA_REQUIRED | INVALID_OTP; 429 RATE_LIMITED. */
  login: (body: LoginRequest) => api.post<SessionResponse>("/auth/login", body, { anonymous: true }),
  logout: () => api.post<void>("/auth/logout"),
  /** Rotates tokens using the HttpOnly refresh cookie. */
  refresh: () => refreshSession() as unknown as Promise<SessionResponse>,
  /** Always answers 204, whether or not the account exists (FR-AUTH-004). */
  forgotPassword: (email: string) => api.post<void>("/auth/password/forgot", { email }, { anonymous: true }),
  resetPassword: (body: ResetPasswordRequest) => api.post<void>("/auth/password/reset", body, { anonymous: true }),
  me: (signal?: AbortSignal) => api.get<MeProfile>("/auth/me", undefined, signal),
  updateMe: (body: Partial<Pick<MeProfile, "full_name" | "full_name_km" | "phone" | "locale" | "date_format" | "negative_style">>) =>
    api.patch<MeProfile>("/auth/me", body),
  changePassword: (body: { current_password: string; new_password: string }) => api.post<void>("/auth/password/change", body),
  setupMfa: () => api.post<{ secret: string; otpauth_uri: string; qr_svg: string }>("/auth/mfa/setup"),
  enableMfa: (otp: string) => api.post<{ mfa_enabled: boolean }>("/auth/mfa/enable", { otp }),
  disableMfa: (otp: string) => api.post<{ mfa_enabled: boolean }>("/auth/mfa/disable", { otp }),
  sessions: (signal?: AbortSignal) => api.get<{ data: UserSession[] }>("/auth/sessions", undefined, signal),
  revokeSession: (sessionId: string) => api.delete<{ data: UserSession[] }>(`/auth/sessions/${sessionId}`),
  activity: (signal?: AbortSignal) => api.get<{ data: AuditEvent[] }>("/auth/activity", undefined, signal),
};
