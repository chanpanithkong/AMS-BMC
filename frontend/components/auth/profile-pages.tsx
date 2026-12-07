"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, KeyRound, LogOut, QrCode, Save, ShieldCheck, UserRound } from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { toast } from "sonner";
import { ErrorState, FormSkeleton, PageHeader, TableSkeleton } from "@/components/feedback/states";
import { FormField, NativeSelect, useErrorToast } from "@/components/forms/field";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { StatusBadge } from "@/components/workflow/status-badge";
import { authApi, type MeProfile } from "@/lib/api/endpoints/auth";
import { isApiError } from "@/lib/api/errors";
import { useFormatters } from "@/lib/api/hooks";
import { useSession } from "@/lib/auth/session";
import { DATE_FORMATS, type DateFormat } from "@/lib/format/dates";
import { AppLink, useBarePathname } from "@/lib/i18n/navigation";
import { useDescribeError } from "@/lib/i18n/use-error-message";
import type { NegativeStyle } from "@/lib/money/format";

function ProfileTabs() {
  const t = useTranslations();
  const pathname = useBarePathname();
  const tabs = [
    { href: "/profile", icon: UserRound, label: t("profile.tabs.account") },
    { href: "/profile/password", icon: KeyRound, label: t("profile.tabs.password") },
    { href: "/profile/mfa", icon: ShieldCheck, label: t("profile.tabs.mfa") },
  ];
  return (
    <nav aria-label={t("profile.title")} className="flex flex-wrap gap-1.5 border-b pb-3">
      {tabs.map((tab) => {
        const Icon = tab.icon;
        const active = pathname === tab.href;
        return (
          <AppLink
            key={tab.href}
            href={tab.href}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
              active ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-muted hover:text-foreground"
            }`}
          >
            <Icon className="size-4" aria-hidden />
            {tab.label}
          </AppLink>
        );
      })}
    </nav>
  );
}

/** `/profile` — Self-service identity, display preferences, active sessions & login history. */
export function MyProfilePage() {
  const t = useTranslations();
  const format = useFormatters();
  const errorToast = useErrorToast();
  const queryClient = useQueryClient();
  const setPreferences = useSession((s) => s.setPreferences);

  const meQuery = useQuery({ queryKey: ["auth-me"], queryFn: ({ signal }) => authApi.me(signal) });
  const sessionsQuery = useQuery({ queryKey: ["auth-sessions"], queryFn: ({ signal }) => authApi.sessions(signal) });
  const activityQuery = useQuery({ queryKey: ["auth-activity"], queryFn: ({ signal }) => authApi.activity(signal) });

  const [edits, setEdits] = useState<Partial<MeProfile>>({});

  const form: Partial<MeProfile> = meQuery.data
    ? {
        full_name: meQuery.data.full_name,
        full_name_km: meQuery.data.full_name_km,
        phone: meQuery.data.phone,
        locale: meQuery.data.locale,
        date_format: meQuery.data.date_format,
        negative_style: meQuery.data.negative_style,
        ...edits,
      }
    : edits;
  const setForm = (next: Partial<MeProfile>) => setEdits(next);

  const save = useMutation({
    mutationFn: () => authApi.updateMe(form),
    onSuccess: (updated) => {
      queryClient.setQueryData(["auth-me"], updated);
      setEdits({});
      setPreferences({
        date_format: updated.date_format as DateFormat,
        negative_style: updated.negative_style as NegativeStyle,
      });
      toast.success(t("common.saved"));
    },
    onError: errorToast,
  });

  const revoke = useMutation({
    mutationFn: (sid: string) => authApi.revokeSession(sid),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["auth-sessions"] }),
    onError: errorToast,
  });

  if (meQuery.isPending) return <FormSkeleton fields={6} />;
  if (meQuery.isError) return <ErrorState error={meQuery.error} onRetry={() => meQuery.refetch()} />;
  const me = meQuery.data;

  return (
    <div className="min-w-0 space-y-4" data-testid="profile-page">
      <PageHeader
        icon={UserRound}
        title={t("profile.title")}
        description={t("profile.description")}
        badge={<StatusBadge status={me.mfa_enabled ? "VERIFIED" : "ACTIVE"} />}
      />
      <ProfileTabs />

      <form
        className="space-y-4 rounded-xl border bg-card p-5"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <FormField id="prf-user" label={t("admin.users.col.username")}>
            <Input id="prf-user" value={me.username} disabled />
          </FormField>
          <FormField id="prf-email" label={t("admin.users.col.email")}>
            <Input id="prf-email" value={me.email} disabled />
          </FormField>
          <FormField id="prf-roles" label={t("admin.users.col.roles")}>
            <Input id="prf-roles" value={me.roles.map((r) => t(`roles.${r}`)).join(", ")} disabled />
          </FormField>
          <FormField id="prf-name" label={t("admin.users.form.name")} required>
            <Input
              id="prf-name"
              value={form.full_name ?? ""}
              onChange={(e) => setForm({ ...form, full_name: e.target.value })}
            />
          </FormField>
          <FormField id="prf-name-km" label={t("admin.users.form.nameKm")}>
            <Input
              id="prf-name-km"
              value={form.full_name_km ?? ""}
              onChange={(e) => setForm({ ...form, full_name_km: e.target.value })}
            />
          </FormField>
          <FormField id="prf-phone" label={t("admin.users.form.phone")}>
            <Input id="prf-phone" value={form.phone ?? ""} onChange={(e) => setForm({ ...form, phone: e.target.value })} />
          </FormField>
          <FormField id="prf-date" label={t("shell.userMenu.dateFormat")}>
            <NativeSelect
              id="prf-date"
              value={form.date_format ?? "DD/MM/YYYY"}
              onChange={(e) => setForm({ ...form, date_format: e.target.value })}
            >
              {DATE_FORMATS.map((df) => (
                <option key={df} value={df}>
                  {df}
                </option>
              ))}
            </NativeSelect>
          </FormField>
          <FormField id="prf-neg" label={t("shell.userMenu.numberFormat")}>
            <NativeSelect
              id="prf-neg"
              value={form.negative_style ?? "brackets"}
              onChange={(e) => setForm({ ...form, negative_style: e.target.value })}
            >
              <option value="brackets">{t("shell.userMenu.negativeBrackets")}</option>
              <option value="minus">{t("shell.userMenu.negativeMinus")}</option>
            </NativeSelect>
          </FormField>
          <FormField id="prf-lang" label={t("admin.users.form.language")}>
            <NativeSelect
              id="prf-lang"
              value={form.locale ?? "en"}
              onChange={(e) => setForm({ ...form, locale: e.target.value as "en" | "km" })}
            >
              <option value="en">{t("shell.language.en")}</option>
              <option value="km">{t("shell.language.km")}</option>
            </NativeSelect>
          </FormField>
        </div>
        <div className="flex justify-end">
          <Button type="submit" disabled={save.isPending}>
            <Save aria-hidden />
            {t("common.save")}
          </Button>
        </div>
      </form>

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="space-y-3 rounded-xl border bg-card p-4">
          <h2 className="font-semibold">{t("admin.users.tabs.sessions")}</h2>
          {sessionsQuery.isPending ? (
            <TableSkeleton rows={2} />
          ) : (
            <ul className="divide-y rounded-lg border text-sm">
              {(sessionsQuery.data?.data ?? []).map((s) => (
                <li key={s.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                  <span>
                    <span className="block font-medium">
                      {s.device.slice(0, 56)}
                      {s.current && ` (${t("admin.users.thisSession")})`}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {s.ip} · {t("admin.users.lastActivity", { at: format.dateTime(s.last_activity_at) })}
                    </span>
                  </span>
                  {!s.current && (
                    <Button size="sm" variant="ghost" onClick={() => revoke.mutate(s.id)}>
                      <LogOut aria-hidden />
                      {t("admin.users.revoke")}
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="space-y-3 rounded-xl border bg-card p-4">
          <h2 className="font-semibold">{t("admin.users.tabs.activity")}</h2>
          {activityQuery.isPending ? (
            <TableSkeleton rows={3} />
          ) : (
            <ul className="divide-y rounded-lg border text-sm">
              {(activityQuery.data?.data ?? []).slice(0, 12).map((e) => (
                <li key={e.id} className="flex flex-wrap justify-between gap-2 px-3 py-1.5">
                  <span className="font-mono text-xs">{e.event_type}</span>
                  <span className="tabular-nums text-xs text-muted-foreground">
                    {format.dateTime(e.at)} · {e.outcome}
                  </span>
                </li>
              ))}
              {(activityQuery.data?.data ?? []).length === 0 && (
                <li className="px-3 py-2 text-muted-foreground">{t("admin.users.noActivity")}</li>
              )}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}

/** `/profile/password` — Self-service Argon2id password update with policy check. */
export function ChangePasswordPage() {
  const t = useTranslations();
  const describe = useDescribeError();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [failure, setFailure] = useState<string | null>(null);

  const change = useMutation({
    mutationFn: () => authApi.changePassword({ current_password: currentPassword, new_password: newPassword }),
    onSuccess: () => {
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setFailure(null);
      toast.success(t("profile.password.changed"));
    },
    onError: (e) => setFailure(isApiError(e) && e.details[0]?.message ? e.details[0].message : describe(e).message),
  });

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setFailure(null);
    if (newPassword.length < 12) {
      setFailure(t("auth.reset.policy"));
      return;
    }
    if (newPassword !== confirmPassword) {
      setFailure(t("auth.reset.mismatch"));
      return;
    }
    change.mutate();
  };

  return (
    <div className="min-w-0 space-y-4" data-testid="profile-password-page">
      <PageHeader icon={KeyRound} title={t("profile.password.title")} description={t("profile.password.description")} />
      <ProfileTabs />

      <form onSubmit={submit} className="max-w-lg space-y-4 rounded-xl border bg-card p-5">
        <FormField id="pw-cur" label={t("profile.password.current")} required>
          <Input
            id="pw-cur"
            type="password"
            autoComplete="current-password"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
          />
        </FormField>
        <FormField id="pw-new" label={t("auth.reset.newPassword")} required hint={t("profile.password.policyHint")}>
          <Input
            id="pw-new"
            type="password"
            autoComplete="new-password"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            aria-describedby="pw-new-hint"
          />
        </FormField>
        <FormField id="pw-cfm" label={t("auth.reset.confirmPassword")} required>
          <Input
            id="pw-cfm"
            type="password"
            autoComplete="new-password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
          />
        </FormField>

        {failure && (
          <p className="flex items-center gap-2 text-sm text-destructive" role="alert">
            <AlertTriangle className="size-4 shrink-0" aria-hidden />
            {failure}
          </p>
        )}

        <div className="flex justify-end">
          <Button type="submit" disabled={change.isPending}>
            <KeyRound aria-hidden />
            {t("profile.password.submit")}
          </Button>
        </div>
      </form>
    </div>
  );
}

/** `/profile/mfa` — Self-service TOTP 2FA enrollment & verification wizard. */
export function MfaSetupPage() {
  const t = useTranslations();
  const describe = useDescribeError();
  const queryClient = useQueryClient();

  const meQuery = useQuery({ queryKey: ["auth-me"], queryFn: ({ signal }) => authApi.me(signal) });
  const [setupData, setSetupData] = useState<{ secret: string; otpauth_uri: string; qr_svg: string } | null>(null);
  const [otp, setOtp] = useState("");
  const [failure, setFailure] = useState<string | null>(null);

  const startSetup = useMutation({
    mutationFn: () => authApi.setupMfa(),
    onSuccess: (data) => {
      setSetupData(data);
      setOtp("");
      setFailure(null);
    },
    onError: (e) => setFailure(describe(e).message),
  });

  const enable = useMutation({
    mutationFn: () => authApi.enableMfa(otp),
    onSuccess: () => {
      setSetupData(null);
      setOtp("");
      setFailure(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
      toast.success(t("profile.mfa.enabledToast"));
    },
    onError: (e) => setFailure(describe(e).message),
  });

  const disable = useMutation({
    mutationFn: () => authApi.disableMfa(otp),
    onSuccess: () => {
      setOtp("");
      setFailure(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
      toast.success(t("profile.mfa.disabledToast"));
    },
    onError: (e) => setFailure(describe(e).message),
  });

  if (meQuery.isPending) return <FormSkeleton fields={4} />;
  if (meQuery.isError) return <ErrorState error={meQuery.error} onRetry={() => meQuery.refetch()} />;
  const me = meQuery.data;

  return (
    <div className="min-w-0 space-y-4" data-testid="profile-mfa-page">
      <PageHeader icon={ShieldCheck} title={t("profile.mfa.title")} description={t("profile.mfa.description")} />
      <ProfileTabs />

      <section className="max-w-xl space-y-4 rounded-xl border border-border bg-card p-5 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border p-3.5">
          <div className="flex items-center gap-2.5">
            {me.mfa_enabled ? (
              <CheckCircle2 className="size-5 text-success" aria-hidden />
            ) : (
              <QrCode className="size-5 text-muted-foreground" aria-hidden />
            )}
            <div>
              <p className="text-sm font-semibold">
                {me.mfa_enabled ? t("profile.mfa.statusEnabled") : t("profile.mfa.statusDisabled")}
              </p>
              {me.mfa_mandatory && <p className="text-xs text-muted-foreground">{t("profile.mfa.mandatoryNote")}</p>}
            </div>
          </div>
          <StatusBadge status={me.mfa_enabled ? "VERIFIED" : "INACTIVE"} />
        </div>

        {!me.mfa_enabled && !setupData && (
          <Button type="button" onClick={() => startSetup.mutate()} disabled={startSetup.isPending} data-testid="mfa-start">
            <QrCode aria-hidden />
            {t("profile.mfa.beginSetup")}
          </Button>
        )}

        {setupData && (
          <div className="space-y-4 rounded-lg border bg-muted/20 p-4">
            <p className="text-sm">{t("profile.mfa.scanInstructions")}</p>
            <div className="inline-block rounded-lg border bg-white p-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={`data:image/svg+xml;utf8,${encodeURIComponent(setupData.qr_svg)}`}
                alt={t("profile.mfa.title")}
                className="size-40"
              />
            </div>
            <div>
              <p className="text-xs text-muted-foreground">{t("profile.mfa.manualSecret")}</p>
              <p className="mt-0.5 font-mono text-xs select-all">{setupData.secret}</p>
            </div>
            <div className="flex flex-wrap items-end gap-3">
              <FormField id="mfa-code" label={t("auth.mfa.code")} required>
                <Input
                  id="mfa-code"
                  inputMode="numeric"
                  maxLength={6}
                  value={otp}
                  onChange={(e) => setOtp(e.target.value)}
                  className="w-40 font-mono tracking-widest"
                />
              </FormField>
              <Button type="button" onClick={() => enable.mutate()} disabled={enable.isPending || otp.length < 6}>
                <ShieldCheck aria-hidden />
                {t("profile.mfa.verifyAndEnable")}
              </Button>
            </div>
          </div>
        )}

        {me.mfa_enabled && !me.mfa_mandatory && (
          <div className="flex flex-wrap items-end gap-3 border-t pt-4">
            <FormField id="mfa-disable-code" label={t("auth.mfa.code")}>
              <Input
                id="mfa-disable-code"
                inputMode="numeric"
                maxLength={6}
                value={otp}
                onChange={(e) => setOtp(e.target.value)}
                className="w-40 font-mono tracking-widest"
              />
            </FormField>
            <Button
              type="button"
              variant="destructive"
              onClick={() => disable.mutate()}
              disabled={disable.isPending || otp.length < 6}
            >
              {t("profile.mfa.disable")}
            </Button>
          </div>
        )}

        {failure && (
          <p className="flex items-center gap-2 text-sm text-destructive" role="alert">
            <AlertTriangle className="size-4 shrink-0" aria-hidden />
            {failure}
          </p>
        )}
      </section>
    </div>
  );
}
