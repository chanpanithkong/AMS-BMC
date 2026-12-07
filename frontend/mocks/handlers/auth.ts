import { HttpResponse } from "msw";
import type { LoginRequest, ResetPasswordRequest, SessionResponse } from "@/lib/api/types/auth";
import { db } from "../db";
import { DEMO_OTP, type MockUser } from "../db/seed";
import { audit, fail, issueToken, mockConfig, publicRoute, route } from "../http";

// SRS §13.3 /auth, FR-AUTH-001..009.

const MAX_FAILED_ATTEMPTS = 5;
const LOCK_MINUTES = 15;
const SESSION_KEY = "ams.mock.refresh-session";

// The real backend keeps the refresh token in an HttpOnly cookie. A service worker cannot set one,
// so the mock keeps a session marker (a user id, not a token) in sessionStorage to survive reloads.
let memorySession: string | null = null;

function rememberSession(userId: string | null) {
  // The marker is "user|session" so that a reload continues the same session.
  memorySession = userId;
  try {
    if (userId) sessionStorage.setItem(SESSION_KEY, userId);
    else sessionStorage.removeItem(SESSION_KEY);
  } catch {
    // no sessionStorage in Node (unit tests)
  }
}

function recallSession(): string | null {
  try {
    return sessionStorage.getItem(SESSION_KEY) ?? memorySession;
  } catch {
    return memorySession;
  }
}

function toSession(user: MockUser, sessionId?: string): SessionResponse {
  // Only the public fields leave the "server".
  const publicUser = {
    id: user.id, username: user.username, email: user.email, full_name: user.full_name, full_name_km: user.full_name_km, roles: user.roles,
    permissions: user.permissions, locale: user.locale, date_format: user.date_format, negative_style: user.negative_style, mfa_enabled: user.mfa_enabled,
    default_company_id: user.default_company_id, department_ids: user.department_ids, cash_account_ids: user.cash_account_ids,
  };
  return {
    access_token: issueToken(user, sessionId),
    expires_in: mockConfig.accessTokenSeconds,
    user: publicUser,
    companies: db().companies.filter((c) => user.company_ids.includes(c.id)),
  };
}

export const authHandlers = [
  publicRoute<LoginRequest>("post", "/auth/login", ({ body, request }) => {
    const identifier = (body?.username ?? "").trim().toLowerCase();
    const user = db().users.find((u) => u.username === identifier || u.email === identifier);
    const event = (type: string, outcome: "SUCCESS" | "DENIED" | "FAILED", reason: string | null = null) =>
      audit({ user: user ?? null, request, event_type: type, entity_type: "auth", entity_id: user?.id ?? identifier, outcome, reason });
    // Generic message: never reveal which field was wrong (SRS §6.1).
    const invalid = () => fail(401, "INVALID_CREDENTIALS", "Incorrect sign-in details");
    if (!user) {
      event("auth.login_failed", "FAILED", "Unknown user");
      return invalid();
    }
    // A deactivated user cannot sign in (FR-AUTH-005).
    if (user.status !== "ACTIVE") {
      event("auth.login_failed", "DENIED", "Account deactivated");
      return invalid();
    }

    if (user.locked_until && user.locked_until > Date.now()) {
      return fail(401, "LOCKED", "Account locked", [
        { field: "locked_until", value: new Date(user.locked_until).toISOString() },
      ]);
    }
    if (body.password !== user.password) {
      user.failed_attempts += 1;
      if (user.failed_attempts >= MAX_FAILED_ATTEMPTS) {
        user.failed_attempts = 0;
        user.locked_until = Date.now() + LOCK_MINUTES * 60_000;
        event("auth.lockout", "DENIED", `${MAX_FAILED_ATTEMPTS} failed attempts`);
        return fail(401, "LOCKED", "Account locked", [
          { field: "locked_until", value: new Date(user.locked_until).toISOString() },
        ]);
      }
      event("auth.login_failed", "FAILED", "Wrong password");
      return invalid();
    }
    if (user.mfa_enabled) {
      // ASSUMPTION: two-step sign-in — the first call answers MFA_REQUIRED, the second carries `otp`.
      if (!body.otp) return fail(401, "MFA_REQUIRED", "Verification code required");
      if (body.otp !== DEMO_OTP) return fail(401, "INVALID_OTP", "Invalid verification code", [{ field: "otp", issue: "invalid" }]);
    }
    user.failed_attempts = 0;
    user.locked_until = null;
    user.last_login_at = new Date().toISOString();
    const session = openSession(user, request);
    rememberSession(`${user.id}|${session}`);
    event("auth.login", "SUCCESS");
    return HttpResponse.json(toSession(user, session));
  }),

  publicRoute("post", "/auth/refresh", ({ request }) => {
    const recalled = recallSession();
    const [userId, sessionId] = (recalled ?? "").split("|");
    const user = db().users.find((u) => u.id === userId);
    if (!user || !sessionId || user.status !== "ACTIVE") return fail(401, "NOT_AUTHENTICATED", "No active session.");
    let session = db().sessions.find((s) => s.id === sessionId && s.user_id === userId);
    // After a full browser reload, the in-memory mock DB re-seeds while sessionStorage keeps the marker.
    if (!session && memorySession === null) {
      const at = new Date().toISOString();
      session = { id: sessionId, user_id: user.id, created_at: at, last_activity_at: at, device: request.headers.get("User-Agent") || "Browser", ip: "127.0.0.1", current: false };
      db().sessions.push(session);
      memorySession = recalled;
    }
    // Revoked sessions and deactivated users cannot refresh (FR-AUTH-002, AT-AUTH-02).
    if (!session) return fail(401, "NOT_AUTHENTICATED", "No active session.");
    return HttpResponse.json(toSession(user, session.id));
  }),

  route("post", "/auth/logout", null, ({ request, user }) => {
    const sessionId = sessionOf(request);
    db().sessions = db().sessions.filter((s) => s.id !== sessionId);
    rememberSession(null);
    audit({ user, request, event_type: "auth.logout", entity_type: "auth", entity_id: user.id, outcome: "SUCCESS" });
    return new HttpResponse(null, { status: 204 });
  }),

  // Never reveals whether the account exists (FR-AUTH-004).
  publicRoute("post", "/auth/password/forgot", () => new HttpResponse(null, { status: 204 })),

  publicRoute<ResetPasswordRequest>("post", "/auth/password/reset", ({ body }) => {
    if (!body?.token || body.token === "expired") {
      return fail(422, "INVALID_TOKEN", "This reset link is invalid or has expired.", [{ field: "token", issue: "invalid" }]);
    }
    // Password policy: at least 12 characters (SRS §6.1).
    if ((body.new_password ?? "").length < 12) {
      return fail(422, "VALIDATION_ERROR", "Validation failed", [
        { field: "new_password", issue: "too_short", message: "Password must be at least 12 characters." },
      ]);
    }
    return new HttpResponse(null, { status: 204 });
  }),

  route("get", "/auth/me", null, ({ user }) =>
    HttpResponse.json({
      id: user.id,
      username: user.username,
      email: user.email,
      full_name: user.full_name,
      full_name_km: user.full_name_km,
      phone: user.phone ?? "",
      locale: user.locale,
      date_format: user.date_format,
      negative_style: user.negative_style,
      mfa_enabled: user.mfa_enabled,
      mfa_mandatory: user.roles.some((r) => ["OWNER", "FINMGR", "SYSADMIN"].includes(r)),
      roles: user.roles,
      permissions: user.permissions,
      last_login_at: user.last_login_at ?? null,
    }),
  ),

  route<Record<string, string>>("patch", "/auth/me", null, ({ user, body }) => {
    if (body?.full_name?.trim()) user.full_name = body.full_name.trim();
    if (body?.full_name_km !== undefined) user.full_name_km = body.full_name_km;
    if (body?.phone !== undefined) user.phone = body.phone;
    if (body?.locale === "en" || body?.locale === "km") user.locale = body.locale;
    if (body?.date_format) user.date_format = body.date_format as MockUser["date_format"];
    if (body?.negative_style === "brackets" || body?.negative_style === "minus") user.negative_style = body.negative_style;
    return HttpResponse.json({
      id: user.id,
      username: user.username,
      email: user.email,
      full_name: user.full_name,
      full_name_km: user.full_name_km,
      phone: user.phone ?? "",
      locale: user.locale,
      date_format: user.date_format,
      negative_style: user.negative_style,
      mfa_enabled: user.mfa_enabled,
      mfa_mandatory: user.roles.some((r) => ["OWNER", "FINMGR", "SYSADMIN"].includes(r)),
      roles: user.roles,
      permissions: user.permissions,
      last_login_at: user.last_login_at ?? null,
    });
  }),

  route<{ current_password: string; new_password: string }>("post", "/auth/password/change", null, ({ user, body }) => {
    if (body?.current_password !== user.password) return fail(401, "INVALID_CREDENTIALS", "Incorrect current password");
    if ((body?.new_password ?? "").length < 12) {
      return fail(422, "VALIDATION_ERROR", "Password must be at least 12 characters.", [
        { field: "new_password", issue: "too_short", message: "Password must be at least 12 characters." },
      ]);
    }
    user.password = body.new_password;
    return new HttpResponse(null, { status: 204 });
  }),

  route("post", "/auth/mfa/setup", null, ({ user }) => {
    const secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";
    const uri = `otpauth://totp/AMS:${user.username}?secret=${secret}&issuer=AMS`;
    const qr_svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120" width="160" height="160"><rect width="120" height="120" fill="#fff"/><rect x="12" y="12" width="32" height="32" fill="#111"/><rect x="76" y="12" width="32" height="32" fill="#111"/><rect x="12" y="76" width="32" height="32" fill="#111"/><rect x="52" y="52" width="24" height="24" fill="#111"/></svg>`;
    return HttpResponse.json({ secret, otpauth_uri: uri, qr_svg });
  }),

  route<{ otp: string }>("post", "/auth/mfa/enable", null, ({ user, body }) => {
    if (body?.otp !== DEMO_OTP) return fail(401, "INVALID_OTP", "Invalid verification code");
    user.mfa_enabled = true;
    return HttpResponse.json({ mfa_enabled: true });
  }),

  route<{ otp: string }>("post", "/auth/mfa/disable", null, ({ user, body }) => {
    if (user.roles.some((r) => ["OWNER", "FINMGR", "SYSADMIN"].includes(r))) {
      return fail(409, "INVALID_STATE_TRANSITION", "MFA is mandatory for your role.");
    }
    if (body?.otp !== DEMO_OTP) return fail(401, "INVALID_OTP", "Invalid verification code");
    user.mfa_enabled = false;
    return HttpResponse.json({ mfa_enabled: false });
  }),

  route("get", "/auth/sessions", null, ({ user, request }) => {
    const cur = sessionOf(request);
    return HttpResponse.json({
      data: db().sessions.filter((s) => s.user_id === user.id).map((s) => ({ ...s, current: s.id === cur })),
    });
  }),

  route("delete", "/auth/sessions/:sessionId", null, ({ user, params, request }) => {
    const cur = sessionOf(request);
    db().sessions = db().sessions.filter((s) => !(s.user_id === user.id && s.id === params.sessionId));
    return HttpResponse.json({
      data: db().sessions.filter((s) => s.user_id === user.id).map((s) => ({ ...s, current: s.id === cur })),
    });
  }),

  route("get", "/auth/activity", null, ({ user }) =>
    HttpResponse.json({
      data: [...db().auditLogs].filter((a) => a.user_id === user.id).reverse().slice(0, 30),
    }),
  ),
];

let sessionCounter = 0;

function openSession(user: MockUser, request: Request): string {
  const id = `ses-${Date.now().toString(36)}-${(sessionCounter += 1)}`;
  const at = new Date().toISOString();
  db().sessions.push({ id, user_id: user.id, created_at: at, last_activity_at: at, device: request.headers.get("User-Agent") || "Browser", ip: "127.0.0.1", current: false });
  return id;
}

const sessionOf = (request: Request) => /^Bearer mock\.[^.]+\.([^.]+)\.\d+$/.exec(request.headers.get("Authorization") ?? "")?.[1] ?? null;

/** Test helper. */
export function clearMockSession() {
  rememberSession(null);
}
