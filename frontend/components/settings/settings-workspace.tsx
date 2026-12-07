"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Bell,
  Building2,
  CalendarRange,
  CheckCircle2,
  Coins,
  DatabaseBackup,
  Download,
  FileSpreadsheet,
  FileText,
  FolderTree,
  GitBranch,
  Hash,
  Layers,
  Plus,
  Save,
  Settings,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { toast } from "sonner";
import { useHistoryLabel } from "@/components/cb/use-cash-bank";
import { EmptyState, ErrorState, FormSkeleton, PageHeader } from "@/components/feedback/states";
import { FormField, NativeSelect, useErrorToast } from "@/components/forms/field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { HistoryPanel } from "@/components/workflow/approval";
import { ConfirmActionDialog } from "@/components/workflow/confirm-action-dialog";
import { StatusBadge } from "@/components/workflow/status-badge";
import { settingsApi } from "@/lib/api/endpoints/admin";
import { isApiError } from "@/lib/api/errors";
import { useFormatters, usePostingAccounts } from "@/lib/api/hooks";
import type { SettingsGroup, SettingsGroupId } from "@/lib/api/types/admin";
import { useSession } from "@/lib/auth/session";
import { AppLink, useAppLocale } from "@/lib/i18n/navigation";
import { useDescribeError } from "@/lib/i18n/use-error-message";
import { usePermission } from "@/lib/rbac/can";
import { ROLES } from "@/lib/rbac/permissions";
import { useUiStore } from "@/lib/stores/ui";

export const SETTINGS_GROUPS: {
  id: SettingsGroupId;
  category: "org" | "accounting" | "operations";
  icon: typeof Building2;
}[] = [
  { id: "company", category: "org", icon: Building2 },
  { id: "branches", category: "org", icon: GitBranch },
  { id: "departments", category: "org", icon: FolderTree },
  { id: "fiscal-years", category: "org", icon: CalendarRange },
  { id: "currencies", category: "accounting", icon: Coins },
  { id: "numbering", category: "accounting", icon: Hash },
  { id: "statement-mapping", category: "accounting", icon: FileSpreadsheet },
  { id: "dimensions", category: "accounting", icon: Layers },
  { id: "approval-rules", category: "operations", icon: ShieldCheck },
  { id: "notifications", category: "operations", icon: Bell },
  { id: "templates", category: "operations", icon: FileText },
  { id: "backup-status", category: "operations", icon: DatabaseBackup },
];

export function isSettingsGroupId(v: string): v is SettingsGroupId {
  return SETTINGS_GROUPS.some((g) => g.id === v);
}

type RowObj = Record<string, unknown>;

function StyledSwitch({
  checked,
  disabled,
  onChange,
  label,
  id,
}: {
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
  label: string;
  id?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 ${
        checked ? "bg-primary" : "bg-muted-foreground/30"
      }`}
    >
      <span
        className={`pointer-events-none block size-4 rounded-full bg-background shadow-sm transition-transform ${
          checked ? "translate-x-5" : "translate-x-0.5"
        }`}
      />
    </button>
  );
}

/**
 * SCR-19 System Settings Workspace covering all 12 SRS configuration groups,
 * critical-field Owner approval workflow (`AT-CFG-01`), currency-in-use protection (`AT-CFG-02`),
 * and live PostgreSQL `pg_backup` status + snapshot export.
 */
export function SettingsWorkspace({ group }: { group: SettingsGroupId }) {
  const t = useTranslations();
  const locale = useAppLocale();
  const format = useFormatters();
  const queryClient = useQueryClient();
  const errorToast = useErrorToast();
  const describe = useDescribeError();
  const historyLabel = useHistoryLabel();
  const companyId = useUiStore((s) => s.companyId);
  const me = useSession((s) => s.user?.id);
  const canManage = usePermission("cfg.manage");
  const canApprove = usePermission("cfg.approve");

  const groupsSummary = useQuery({
    queryKey: ["settings-groups", companyId],
    queryFn: ({ signal }) => settingsApi.groups(signal),
  });
  const groupQuery = useQuery({
    queryKey: ["settings-group", companyId, group],
    queryFn: ({ signal }) => settingsApi.get(group, signal),
  });
  const healthQuery = useQuery({
    queryKey: ["system-health", companyId],
    queryFn: ({ signal }) => settingsApi.systemHealth(signal),
    enabled: group === "backup-status",
  });
  const postingAccounts = usePostingAccounts();

  const [draftState, setDraftState] = useState<{ key: string; value: unknown } | null>(null);
  const [reason, setReason] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"approve" | "reject" | null>(null);
  const [exportingBackup, setExportingBackup] = useState(false);

  const stateKey = groupQuery.data
    ? `${companyId ?? ""}:${group}:${groupQuery.data.version}:${Boolean(groupQuery.data.pending)}`
    : "";
  const draft = groupQuery.data
    ? draftState?.key === stateKey
      ? draftState.value
      : groupQuery.data.value
    : null;
  const setDraft = (value: unknown) => setDraftState({ key: stateKey, value });

  const refreshGroup = (updated: SettingsGroup) => {
    queryClient.setQueryData(["settings-group", companyId, group], updated);
    void queryClient.invalidateQueries({ queryKey: ["settings-groups", companyId] });
    void queryClient.invalidateQueries({ queryKey: ["currencies"] });
    void queryClient.invalidateQueries({ queryKey: ["departments"] });
    void queryClient.invalidateQueries({ queryKey: ["dimensions"] });
    void queryClient.invalidateQueries({ queryKey: ["fiscal-years"] });
    void queryClient.invalidateQueries({ queryKey: ["approvals"] });
  };

  const saveMutation = useMutation({
    mutationFn: () => {
      if (!groupQuery.data) throw new Error("Not loaded");
      return settingsApi.save(group, draft, groupQuery.data.version, reason || undefined);
    },
    onSuccess: (updated) => {
      refreshGroup(updated);
      setReason("");
      setFailure(null);
      toast.success(updated.pending ? t("settings.sentForApproval") : t("common.saved"));
    },
    onError: (e) => {
      setFailure(isApiError(e) && e.details[0]?.message ? e.details[0].message : describe(e).message);
    },
  });

  const openNextYear = useMutation({
    mutationFn: () => settingsApi.nextFiscalYear(),
    onSuccess: (updated) => {
      refreshGroup(updated);
      toast.success(t("settings.fiscalYears.opened"));
    },
    onError: errorToast,
  });

  const downloadSnapshot = async () => {
    setExportingBackup(true);
    try {
      const blob = await settingsApi.exportBackup();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "ams_snapshot.json.gz";
      a.click();
      URL.revokeObjectURL(url);
      toast.success(t("settings.backup.exported"));
    } catch (e) {
      errorToast(e);
    } finally {
      setExportingBackup(false);
    }
  };

  if (!isSettingsGroupId(group)) {
    return <EmptyState title={t("settings.notFound")} />;
  }

  const pendingCount = groupsSummary.data?.data.filter((g) => g.pending).length ?? 0;
  const gData = groupQuery.data;
  const editable = Boolean(gData && canManage && !gData.read_only && !gData.pending);
  const hasCritical = Boolean(gData && gData.critical_fields.length > 0);
  const effect = { currency: "USD", accounts: [group] };

  return (
    <div className="min-w-0 space-y-4" data-testid="settings-workspace" data-group={group}>
      <PageHeader icon={Settings} title={t("settings.title")} description={t("settings.description")} />

      {/* GMS-BMC StatCard Summary Strip */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
          <div className="flex items-start justify-between gap-2">
            <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("settings.kpi.groups")}</p>
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-primary" aria-hidden>
              <Layers className="size-4" />
            </span>
          </div>
          <p className="mt-2 text-2xl font-semibold tabular-nums">{SETTINGS_GROUPS.length}</p>
        </div>
        <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
          <div className="flex items-start justify-between gap-2">
            <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("settings.kpi.pending")}</p>
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-warning-soft text-warning" aria-hidden>
              <AlertTriangle className="size-4" />
            </span>
          </div>
          <p className={`mt-2 text-2xl font-semibold tabular-nums ${pendingCount > 0 ? "text-warning" : ""}`}>{pendingCount}</p>
        </div>
        <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
          <div className="flex items-start justify-between gap-2">
            <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("settings.kpi.version")}</p>
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-info-soft text-info" aria-hidden>
              <Hash className="size-4" />
            </span>
          </div>
          <p className="mt-2 text-2xl font-semibold tabular-nums">v{gData?.version ?? 1}</p>
        </div>
        <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
          <div className="flex items-start justify-between gap-2">
            <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("settings.kpi.mode")}</p>
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-success-soft text-success" aria-hidden>
              <ShieldCheck className="size-4" />
            </span>
          </div>
          <div className="mt-2">
            <StatusBadge status={gData?.pending ? "PENDING" : "ACTIVE"} />
          </div>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[240px_1fr]">
        {/* Left Categorized Navigation Rail */}
        <nav aria-label={t("settings.navLabel")} className="space-y-4 rounded-xl border bg-card p-3 h-fit">
          {(["org", "accounting", "operations"] as const).map((cat) => (
            <div key={cat} className="space-y-1">
              <p className="px-2 text-[11px] font-semibold tracking-wider uppercase text-muted-foreground">
                {t(`settings.categories.${cat}`)}
              </p>
              <ul className="space-y-0.5">
                {SETTINGS_GROUPS.filter((x) => x.category === cat).map((item) => {
                  const Icon = item.icon;
                  const active = item.id === group;
                  const isPending = groupsSummary.data?.data.find((s) => s.group === item.id)?.pending;
                  return (
                    <li key={item.id}>
                      <AppLink
                        href={`/settings/${item.id}`}
                        data-testid={`settings-nav-${item.id}`}
                        className={`flex items-center justify-between rounded-lg px-2.5 py-2 text-sm transition-colors ${
                          active
                            ? "bg-primary text-primary-foreground font-medium"
                            : "text-foreground/85 hover:bg-muted"
                        }`}
                      >
                        <span className="flex items-center gap-2 truncate">
                          <Icon className="size-4 shrink-0" aria-hidden />
                          <span className="truncate">{t(`settings.groups.${item.id}.title`)}</span>
                        </span>
                        {isPending && (
                          <>
                            <span
                              className={`size-2 shrink-0 rounded-full ${active ? "bg-primary-foreground" : "bg-warning"}`}
                              aria-hidden
                            />
                            <span className="sr-only">{t("admin.pendingBadge")}</span>
                          </>
                        )}
                      </AppLink>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>

        {/* Active Settings Group Panel */}
        <div className="min-w-0 space-y-4">
          {groupQuery.isPending || draft === null ? (
            <FormSkeleton fields={6} />
          ) : groupQuery.isError || !gData ? (
            <ErrorState error={groupQuery.error} onRetry={() => groupQuery.refetch()} />
          ) : (
            <>
              <section className="space-y-4 rounded-xl border bg-card p-5">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b pb-3">
                  <div>
                    <h2 className="text-lg font-semibold">{t(`settings.groups.${group}.title`)}</h2>
                    <p className="text-sm text-muted-foreground">{t(`settings.groups.${group}.description`)}</p>
                  </div>
                  {gData.read_only && (
                    <span className="rounded-md border bg-muted px-2 py-0.5 text-xs text-muted-foreground">
                      {t("settings.readOnlyBadge")}
                    </span>
                  )}
                </div>

                {/* Owner Approval Banner when a critical change is pending */}
                {gData.pending && (
                  <div
                    className="rounded-lg border border-warning/40 bg-warning/10 p-3.5 text-sm"
                    role="status"
                    data-testid="settings-pending"
                  >
                    <p className="font-medium">
                      {t("settings.pendingBanner", {
                        by: gData.pending.requested_by,
                        fields: gData.pending.fields.join(", "),
                        reason: gData.pending.reason,
                      })}
                    </p>
                    {canApprove && (
                      <div className="mt-2.5 flex gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={gData.pending.requested_by_id === me}
                          onClick={() => setDialog("reject")}
                        >
                          {t("arap.actions.reject")}
                        </Button>
                        <Button
                          size="sm"
                          disabled={gData.pending.requested_by_id === me}
                          onClick={() => setDialog("approve")}
                          data-testid="settings-approve"
                        >
                          {t("arap.actions.approve")}
                        </Button>
                      </div>
                    )}
                  </div>
                )}

                {/* GROUP-SPECIFIC EDITORS */}
                {group === "company" && (
                  <CompanyGroupEditor
                    value={draft as RowObj}
                    onChange={setDraft}
                    disabled={!editable}
                    accounts={postingAccounts.data ?? []}
                    locale={locale}
                  />
                )}

                {(group === "branches" || group === "departments") && (
                  <CodeNameListEditor
                    kind={group}
                    rows={(draft as RowObj[]) ?? []}
                    onChange={setDraft}
                    disabled={!editable}
                  />
                )}

                {group === "fiscal-years" && (
                  <FiscalYearsViewer
                    rows={(draft as RowObj[]) ?? []}
                    canManage={canManage}
                    onOpenNext={() => openNextYear.mutate()}
                    opening={openNextYear.isPending}
                  />
                )}

                {group === "currencies" && (
                  <CurrenciesEditor rows={(draft as RowObj[]) ?? []} onChange={setDraft} disabled={!editable} />
                )}

                {group === "numbering" && (
                  <NumberingEditor rows={(draft as RowObj[]) ?? []} onChange={setDraft} disabled={!editable} />
                )}

                {group === "approval-rules" && (
                  <ApprovalRulesEditor rows={(draft as RowObj[]) ?? []} onChange={setDraft} disabled={!editable} />
                )}

                {group === "notifications" && (
                  <NotificationsEditor value={(draft as RowObj) ?? {}} onChange={setDraft} disabled={!editable} />
                )}

                {group === "statement-mapping" && (
                  <StatementMappingEditor value={(draft as RowObj) ?? {}} onChange={setDraft} disabled={!editable} />
                )}

                {group === "templates" && (
                  <TemplatesEditor value={(draft as RowObj) ?? {}} onChange={setDraft} disabled={!editable} />
                )}

                {group === "dimensions" && (
                  <DimensionsEditor rows={(draft as RowObj[]) ?? []} onChange={setDraft} disabled={!editable} />
                )}

                {group === "backup-status" && (
                  <BackupStatusPanel
                    value={(draft as RowObj) ?? {}}
                    health={healthQuery.data}
                    formatDateTime={format.dateTime}
                    canManage={canManage}
                    exporting={exportingBackup}
                    onExport={downloadSnapshot}
                  />
                )}

                {editable && (
                  <div className="space-y-3 border-t pt-4">
                    {hasCritical && (
                      <FormField
                        id="settings-reason"
                        label={t("settings.reasonLabel")}
                        hint={t("settings.criticalHint", { fields: gData.critical_fields.join(", ") })}
                      >
                        <Input
                          id="settings-reason"
                          value={reason}
                          onChange={(e) => setReason(e.target.value)}
                          placeholder={t("settings.reasonPlaceholder")}
                          aria-describedby="settings-reason-hint"
                          data-testid="settings-reason"
                        />
                      </FormField>
                    )}

                    {failure && (
                      <p className="flex items-center gap-2 text-sm text-destructive" role="alert" data-testid="settings-error">
                        <AlertTriangle className="size-4 shrink-0" aria-hidden />
                        {failure}
                      </p>
                    )}

                    <div className="flex justify-end">
                      <Button onClick={() => saveMutation.mutate()} disabled={saveMutation.isPending} data-testid="settings-save">
                        <Save aria-hidden />
                        {t("common.save")}
                      </Button>
                    </div>
                  </div>
                )}
              </section>

              <div className="rounded-xl border bg-card p-4">
                <HistoryPanel events={gData.history.map((h) => ({ ...h, action: historyLabel(h.action) }))} />
              </div>
            </>
          )}
        </div>
      </div>

      <ConfirmActionDialog
        open={dialog === "approve"}
        onOpenChange={(o) => !o && setDialog(null)}
        action="approve"
        title={t("settings.approveTitle", { group: t(`settings.groups.${group}.title`) })}
        effect={effect}
        thresholdAmount="0"
        onConfirm={async ({ idempotencyKey }) => {
          const updated = await settingsApi.decide(group, "approve", "", idempotencyKey);
          refreshGroup(updated);
          return t("status.APPROVED");
        }}
      />
      <ConfirmActionDialog
        open={dialog === "reject"}
        onOpenChange={(o) => !o && setDialog(null)}
        action="reject"
        title={t("settings.rejectTitle", { group: t(`settings.groups.${group}.title`) })}
        reasonLabel={t("common.comment")}
        effect={effect}
        thresholdAmount="0"
        onConfirm={async ({ reason: comment, idempotencyKey }) => {
          const updated = await settingsApi.decide(group, "reject", comment, idempotencyKey);
          refreshGroup(updated);
          return t("status.REJECTED");
        }}
      />
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Individual Group Editors                                                   */
/* -------------------------------------------------------------------------- */

function CompanyGroupEditor({
  value,
  onChange,
  disabled,
  accounts,
  locale,
}: {
  value: RowObj;
  onChange: (v: RowObj) => void;
  disabled: boolean;
  accounts: { id: string; code: string; name: string; name_km: string }[];
  locale: string;
}) {
  const t = useTranslations();
  const set = (k: string, v: unknown) => onChange({ ...value, [k]: v });
  const accountSelect = (key: string, label: string) => (
    <FormField id={`cmp-${key}`} label={label}>
      <NativeSelect
        id={`cmp-${key}`}
        value={String(value[key] ?? "")}
        disabled={disabled}
        onChange={(e) => set(key, e.target.value)}
      >
        {accounts.map((a) => (
          <option key={a.id} value={a.id}>
            {a.code} — {locale === "km" ? a.name_km || a.name : a.name}
          </option>
        ))}
      </NativeSelect>
    </FormField>
  );

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField id="cmp-name" label={t("settings.company.name")} required>
          <Input id="cmp-name" value={String(value.name ?? "")} disabled={disabled} onChange={(e) => set("name", e.target.value)} />
        </FormField>
        <FormField id="cmp-name-km" label={t("settings.company.nameKm")}>
          <Input id="cmp-name-km" value={String(value.name_km ?? "")} disabled={disabled} onChange={(e) => set("name_km", e.target.value)} />
        </FormField>
        <FormField id="cmp-tax" label={t("settings.company.taxId")}>
          <Input id="cmp-tax" value={String(value.tax_id ?? "")} disabled={disabled} onChange={(e) => set("tax_id", e.target.value)} />
        </FormField>
        <FormField id="cmp-ccy" label={t("settings.company.baseCurrency")} hint={t("settings.company.baseCurrencyHint")}>
          <Input id="cmp-ccy" value={String(value.base_currency ?? "USD")} disabled aria-describedby="cmp-ccy-hint" />
        </FormField>
        <FormField id="cmp-addr" label={t("settings.company.address")} className="sm:col-span-2">
          <Input id="cmp-addr" value={String(value.address ?? "")} disabled={disabled} onChange={(e) => set("address", e.target.value)} />
        </FormField>
      </div>

      <div className="grid gap-3 border-t pt-4 sm:grid-cols-2">
        {accountSelect("retained_earnings_account_id", t("settings.company.retainedEarnings"))}
        {accountSelect("rounding_account_id", t("settings.company.roundingAccount"))}
        {accountSelect("fx_gain_account_id", t("settings.company.fxGainAccount"))}
        {accountSelect("fx_loss_account_id", t("settings.company.fxLossAccount"))}
      </div>

      <div className="grid gap-3 border-t pt-4 sm:grid-cols-2">
        <div className="flex items-center justify-between gap-3 rounded-lg border p-3">
          <div>
            <p className="text-sm font-medium">{t("settings.company.blockUnverifiedTax")}</p>
            <p className="text-xs text-muted-foreground">{t("settings.company.blockUnverifiedTaxHint")}</p>
          </div>
          <StyledSwitch
            label={t("settings.company.blockUnverifiedTax")}
            checked={Boolean(value.block_unverified_tax)}
            disabled={disabled}
            onChange={(v) => set("block_unverified_tax", v)}
          />
        </div>
        <div className="flex items-center justify-between gap-3 rounded-lg border p-3">
          <div>
            <p className="text-sm font-medium">{t("settings.company.reducedSod")}</p>
            <p className="text-xs text-muted-foreground">{t("settings.company.reducedSodHint")}</p>
          </div>
          <StyledSwitch
            label={t("settings.company.reducedSod")}
            checked={Boolean(value.reduced_sod)}
            disabled={disabled}
            onChange={(v) => set("reduced_sod", v)}
          />
        </div>
      </div>
    </div>
  );
}

function CodeNameListEditor({
  kind,
  rows,
  onChange,
  disabled,
}: {
  kind: "branches" | "departments";
  rows: RowObj[];
  onChange: (r: RowObj[]) => void;
  disabled: boolean;
}) {
  const t = useTranslations();
  const update = (idx: number, patch: RowObj) => onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  const addRow = () => onChange([...rows, { code: "", name: "", name_km: "", is_active: true }]);
  const removeRow = (idx: number) => onChange(rows.filter((_, i) => i !== idx));

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.col.code")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.name")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.nameKm")}</th>
              {kind === "departments" && <th scope="col" className="px-3 py-2 text-center">{t("settings.col.active")}</th>}
              {!disabled && <th scope="col" className="w-12 px-2 py-2"><span className="sr-only">{t("common.actions")}</span></th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={String(r.id ?? i)} className="border-t">
                <td className="p-2">
                  <Input
                    value={String(r.code ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.code")}
                    onChange={(e) => update(i, { code: e.target.value.toUpperCase() })}
                    className="w-28 font-mono"
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(r.name ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.name")}
                    onChange={(e) => update(i, { name: e.target.value })}
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(r.name_km ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.nameKm")}
                    onChange={(e) => update(i, { name_km: e.target.value })}
                  />
                </td>
                {kind === "departments" && (
                  <td className="p-2 text-center">
                    <Checkbox
                      checked={r.is_active !== false}
                      disabled={disabled}
                      aria-label={t("settings.col.active")}
                      onCheckedChange={(v) => update(i, { is_active: v === true })}
                    />
                  </td>
                )}
                {!disabled && (
                  <td className="p-2 text-right">
                    <Button type="button" size="icon" variant="ghost" onClick={() => removeRow(i)} aria-label={t("common.remove")}>
                      <Trash2 className="size-4 text-muted-foreground" aria-hidden />
                    </Button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!disabled && (
        <Button type="button" size="sm" variant="outline" onClick={addRow}>
          <Plus aria-hidden />
          {t("common.add")}
        </Button>
      )}
    </div>
  );
}

function FiscalYearsViewer({
  rows,
  canManage,
  onOpenNext,
  opening,
}: {
  rows: RowObj[];
  canManage: boolean;
  onOpenNext: () => void;
  opening: boolean;
}) {
  const t = useTranslations();
  return (
    <div className="space-y-3">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.col.name")}</th>
              <th scope="col" className="px-3 py-2">{t("common.from")}</th>
              <th scope="col" className="px-3 py-2">{t("common.to")}</th>
              <th scope="col" className="px-3 py-2 text-right">{t("settings.fiscalYears.periods")}</th>
              <th scope="col" className="px-3 py-2 text-right">{t("settings.fiscalYears.closed")}</th>
              <th scope="col" className="px-3 py-2">{t("admin.users.col.status")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={String(r.id)} className="border-t">
                <td className="px-3 py-2 font-medium">{String(r.name)}</td>
                <td className="px-3 py-2 tabular-nums">{String(r.start_date)}</td>
                <td className="px-3 py-2 tabular-nums">{String(r.end_date)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{String(r.periods ?? 12)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{String(r.closed ?? 0)}</td>
                <td className="px-3 py-2">
                  <StatusBadge status={r.status === "CLOSED" ? "CLOSED" : "OPEN"} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {canManage && (
        <div className="flex justify-end">
          <Button type="button" size="sm" onClick={onOpenNext} disabled={opening} data-testid="open-next-fy">
            <Plus aria-hidden />
            {t("settings.fiscalYears.openNext")}
          </Button>
        </div>
      )}
    </div>
  );
}

function CurrenciesEditor({
  rows,
  onChange,
  disabled,
}: {
  rows: RowObj[];
  onChange: (r: RowObj[]) => void;
  disabled: boolean;
}) {
  const t = useTranslations();
  const update = (idx: number, patch: RowObj) => onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  const addCcy = () => onChange([...rows, { code: "", name: "", name_km: "", symbol: "", decimals: 2, is_active: true }]);

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.col.code")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.name")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.nameKm")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.currencies.symbol")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.currencies.decimals")}</th>
              <th scope="col" className="px-3 py-2 text-center">{t("settings.col.active")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={String(r.code || i)} className="border-t">
                <td className="p-2">
                  <Input
                    value={String(r.code ?? "")}
                    disabled={disabled || r.code === "USD"}
                    aria-label={t("settings.col.code")}
                    onChange={(e) => update(i, { code: e.target.value.toUpperCase() })}
                    className="w-20 font-mono"
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(r.name ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.name")}
                    onChange={(e) => update(i, { name: e.target.value })}
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(r.name_km ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.nameKm")}
                    onChange={(e) => update(i, { name_km: e.target.value })}
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(r.symbol ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.currencies.symbol")}
                    onChange={(e) => update(i, { symbol: e.target.value })}
                    className="w-16"
                  />
                </td>
                <td className="p-2">
                  <Input
                    type="number"
                    min={0}
                    max={4}
                    value={String(r.decimals ?? 2)}
                    disabled={disabled}
                    aria-label={t("settings.currencies.decimals")}
                    onChange={(e) => update(i, { decimals: Number(e.target.value) })}
                    className="w-20 tabular-nums"
                  />
                </td>
                <td className="p-2 text-center">
                  <Checkbox
                    checked={Boolean(r.is_active)}
                    disabled={disabled || r.code === "USD"}
                    aria-label={t("settings.col.active")}
                    onCheckedChange={(v) => update(i, { is_active: v === true })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!disabled && (
        <Button type="button" size="sm" variant="outline" onClick={addCcy}>
          <Plus aria-hidden />
          {t("common.add")}
        </Button>
      )}
    </div>
  );
}

function NumberingEditor({ rows, onChange, disabled }: { rows: RowObj[]; onChange: (r: RowObj[]) => void; disabled: boolean }) {
  const t = useTranslations();
  const update = (idx: number, patch: RowObj) => onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)));

  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-sm">
        <thead className="bg-muted/50 text-left">
          <tr>
            <th scope="col" className="px-3 py-2">{t("settings.numbering.docType")}</th>
            <th scope="col" className="px-3 py-2">{t("settings.numbering.prefix")}</th>
            <th scope="col" className="px-3 py-2">{t("settings.numbering.pattern")}</th>
            <th scope="col" className="px-3 py-2 text-right">{t("settings.numbering.next")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={String(r.document_type ?? i)} className="border-t">
              <td className="px-3 py-2 font-mono text-xs">{String(r.document_type)}</td>
              <td className="p-2">
                <Input
                  value={String(r.prefix ?? "")}
                  disabled={disabled}
                  aria-label={t("settings.numbering.prefix")}
                  onChange={(e) => update(i, { prefix: e.target.value.toUpperCase() })}
                  className="w-24 font-mono"
                />
              </td>
              <td className="p-2">
                <Input
                  value={String(r.pattern ?? "")}
                  disabled={disabled}
                  aria-label={t("settings.numbering.pattern")}
                  onChange={(e) => update(i, { pattern: e.target.value })}
                  className="font-mono"
                />
              </td>
              <td className="p-2 text-right">
                <Input
                  type="number"
                  min={1}
                  value={String(r.next_number ?? 1)}
                  disabled={disabled}
                  aria-label={t("settings.numbering.next")}
                  onChange={(e) => update(i, { next_number: Number(e.target.value) })}
                  className="ml-auto w-28 text-right tabular-nums"
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ApprovalRulesEditor({ rows, onChange, disabled }: { rows: RowObj[]; onChange: (r: RowObj[]) => void; disabled: boolean }) {
  const t = useTranslations();
  const update = (idx: number, patch: RowObj) => onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  const toggleRole = (idx: number, role: string) => {
    const cur = (rows[idx].steps as string[]) ?? [];
    const next = cur.includes(role) ? cur.filter((x) => x !== role) : [...cur, role];
    update(idx, { steps: next });
  };

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.numbering.docType")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.approvalRules.above")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.approvalRules.steps")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => {
              const steps = (r.steps as string[]) ?? [];
              return (
                <tr key={`${String(r.document_type)}-${i}`} className="border-t">
                  <td className="px-3 py-2 font-mono text-xs">{String(r.document_type)}</td>
                  <td className="p-2">
                    <Input
                      value={String(r.above ?? "0")}
                      disabled={disabled}
                      aria-label={t("settings.approvalRules.above")}
                      onChange={(e) => update(i, { above: e.target.value })}
                      className="w-32 tabular-nums"
                    />
                  </td>
                  <td className="p-2">
                    <div className="flex flex-wrap gap-2">
                      {(["DEPTMGR", "ACCT", "FINMGR", "OWNER"] as const).map((rc) =>
                        ROLES.includes(rc) ? (
                          <label key={rc} className="inline-flex items-center gap-1.5 text-xs">
                            <Checkbox checked={steps.includes(rc)} disabled={disabled} onCheckedChange={() => toggleRole(i, rc)} />
                            <span className="font-mono">{rc}</span>
                          </label>
                        ) : null,
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function NotificationsEditor({ value, onChange, disabled }: { value: RowObj; onChange: (v: RowObj) => void; disabled: boolean }) {
  const t = useTranslations();
  const events = ((value.events as RowObj[]) ?? []).map((e) => ({ ...e }));
  const setEvent = (idx: number, patch: RowObj) => {
    const next = events.map((ev, i) => (i === idx ? { ...ev, ...patch } : ev));
    onChange({ ...value, events: next });
  };

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField id="ntf-esc" label={t("settings.notifications.escalationHours")}>
          <Input
            id="ntf-esc"
            type="number"
            min={1}
            max={720}
            value={String(value.escalation_hours ?? 48)}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, escalation_hours: Number(e.target.value) })}
          />
        </FormField>
        <FormField id="ntf-pay" label={t("settings.notifications.upcomingPayablesDays")}>
          <Input
            id="ntf-pay"
            type="number"
            min={1}
            max={90}
            value={String(value.upcoming_payables_days ?? 14)}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, upcoming_payables_days: Number(e.target.value) })}
          />
        </FormField>
      </div>
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.notifications.event")}</th>
              <th scope="col" className="px-3 py-2 text-center">{t("settings.notifications.inApp")}</th>
              <th scope="col" className="px-3 py-2 text-center">{t("settings.notifications.email")}</th>
            </tr>
          </thead>
          <tbody>
            {events.map((ev, i) => (
              <tr key={String(ev.event ?? i)} className="border-t">
                <td className="px-3 py-2 font-mono text-xs">{String(ev.event)}</td>
                <td className="px-3 py-2 text-center">
                  <Checkbox
                    checked={Boolean(ev.in_app)}
                    disabled={disabled}
                    aria-label={t("settings.notifications.inApp")}
                    onCheckedChange={(v) => setEvent(i, { in_app: v === true })}
                  />
                </td>
                <td className="px-3 py-2 text-center">
                  <Checkbox
                    checked={Boolean(ev.email)}
                    disabled={disabled}
                    aria-label={t("settings.notifications.email")}
                    onCheckedChange={(v) => setEvent(i, { email: v === true })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function StatementMappingEditor({ value, onChange, disabled }: { value: RowObj; onChange: (v: RowObj) => void; disabled: boolean }) {
  const t = useTranslations();
  const lines = ((value.lines as RowObj[]) ?? []).map((l) => ({ ...l }));
  const update = (idx: number, patch: RowObj) =>
    onChange({ ...value, lines: lines.map((l, i) => (i === idx ? { ...l, ...patch } : l)) });

  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-sm">
        <thead className="bg-muted/50 text-left">
          <tr>
            <th scope="col" className="px-3 py-2">{t("settings.mapping.section")}</th>
            <th scope="col" className="px-3 py-2">{t("settings.col.nameKm")}</th>
            <th scope="col" className="px-3 py-2">{t("common.from")}</th>
            <th scope="col" className="px-3 py-2">{t("common.to")}</th>
          </tr>
        </thead>
        <tbody>
          {lines.map((ln, i) => (
            <tr key={`${String(ln.section)}-${i}`} className="border-t">
              <td className="px-3 py-2 font-medium">{String(ln.section)}</td>
              <td className="px-3 py-2">{String(ln.section_km ?? "")}</td>
              <td className="p-2">
                <Input
                  value={String(ln.from ?? "")}
                  disabled={disabled}
                  aria-label={t("common.from")}
                  onChange={(e) => update(i, { from: e.target.value })}
                  className="w-24 font-mono"
                />
              </td>
              <td className="p-2">
                <Input
                  value={String(ln.to ?? "")}
                  disabled={disabled}
                  aria-label={t("common.to")}
                  onChange={(e) => update(i, { to: e.target.value })}
                  className="w-24 font-mono"
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TemplatesEditor({ value, onChange, disabled }: { value: RowObj; onChange: (v: RowObj) => void; disabled: boolean }) {
  const t = useTranslations();
  const set = (k: string, v: unknown) => onChange({ ...value, [k]: v });

  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField id="tpl-logo" label={t("settings.templates.logoText")}>
          <Input id="tpl-logo" value={String(value.logo_text ?? "")} disabled={disabled} onChange={(e) => set("logo_text", e.target.value)} />
        </FormField>
        <div className="flex items-center justify-between gap-3 rounded-lg border p-3 self-end">
          <span className="text-sm font-medium">{t("settings.templates.showKhmer")}</span>
          <StyledSwitch
            label={t("settings.templates.showKhmer")}
            checked={Boolean(value.show_khmer)}
            disabled={disabled}
            onChange={(v) => set("show_khmer", v)}
          />
        </div>
      </div>
      <FormField id="tpl-inv-hdr" label={t("settings.templates.invoiceHeader")}>
        <Input
          id="tpl-inv-hdr"
          value={String(value.invoice_header ?? "")}
          disabled={disabled}
          onChange={(e) => set("invoice_header", e.target.value)}
        />
      </FormField>
      <FormField id="tpl-inv-ftr" label={t("settings.templates.invoiceFooter")}>
        <Input
          id="tpl-inv-ftr"
          value={String(value.invoice_footer ?? "")}
          disabled={disabled}
          onChange={(e) => set("invoice_footer", e.target.value)}
        />
      </FormField>
      <FormField id="tpl-rcp-ftr" label={t("settings.templates.receiptFooter")}>
        <Input
          id="tpl-rcp-ftr"
          value={String(value.receipt_footer ?? "")}
          disabled={disabled}
          onChange={(e) => set("receipt_footer", e.target.value)}
        />
      </FormField>
    </div>
  );
}

function DimensionsEditor({ rows, onChange, disabled }: { rows: RowObj[]; onChange: (r: RowObj[]) => void; disabled: boolean }) {
  const t = useTranslations();
  const first = rows[0] ?? { id: "dim-project", code: "PROJECT", name: "Project", name_km: "", values: [] };
  const values = ((first.values as RowObj[]) ?? []).map((v) => ({ ...v }));
  const updateVal = (idx: number, patch: RowObj) => {
    const nextVals = values.map((v, i) => (i === idx ? { ...v, ...patch } : v));
    onChange([{ ...first, values: nextVals }, ...rows.slice(1)]);
  };
  const addVal = () => {
    const nextVals = [...values, { id: `prj-${values.length + 1}`, code: "", name: "", name_km: "" }];
    onChange([{ ...first, values: nextVals }, ...rows.slice(1)]);
  };

  return (
    <div className="space-y-3">
      <p className="text-sm font-medium">
        {String(first.code)} — {String(first.name)}
      </p>
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th scope="col" className="px-3 py-2">{t("settings.col.code")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.name")}</th>
              <th scope="col" className="px-3 py-2">{t("settings.col.nameKm")}</th>
            </tr>
          </thead>
          <tbody>
            {values.map((v, i) => (
              <tr key={String(v.id ?? i)} className="border-t">
                <td className="p-2">
                  <Input
                    value={String(v.code ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.code")}
                    onChange={(e) => updateVal(i, { code: e.target.value.toUpperCase() })}
                    className="w-28 font-mono"
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(v.name ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.name")}
                    onChange={(e) => updateVal(i, { name: e.target.value })}
                  />
                </td>
                <td className="p-2">
                  <Input
                    value={String(v.name_km ?? "")}
                    disabled={disabled}
                    aria-label={t("settings.col.nameKm")}
                    onChange={(e) => updateVal(i, { name_km: e.target.value })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!disabled && (
        <Button type="button" size="sm" variant="outline" onClick={addVal}>
          <Plus aria-hidden />
          {t("common.add")}
        </Button>
      )}
    </div>
  );
}

function BackupStatusPanel({
  value,
  health,
  formatDateTime,
  canManage,
  exporting,
  onExport,
}: {
  value: RowObj;
  health?: { status: string; counts: Record<string, number>; integrations: Record<string, Record<string, unknown>> };
  formatDateTime: (iso: string | null | undefined) => string;
  canManage: boolean;
  exporting: boolean;
  onExport: () => void;
}) {
  const t = useTranslations();
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 rounded-lg border border-success/25 bg-success-soft p-3.5 text-sm">
        <div className="flex items-center gap-2.5">
          <CheckCircle2 className="size-5 text-success" aria-hidden />
          <div>
            <p className="font-semibold text-success khmer-safe">{t("settings.backup.healthy")}</p>
            <p className="text-xs text-muted-foreground">{String(value.schedule ?? "")}</p>
          </div>
        </div>
        {canManage && (
          <Button type="button" size="sm" variant="outline" onClick={onExport} disabled={exporting} data-testid="backup-export">
            <Download aria-hidden />
            {t("settings.backup.downloadSnapshot")}
          </Button>
        )}
      </div>

      <dl className="grid gap-3 rounded-lg border p-4 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-xs text-muted-foreground">{t("settings.backup.lastSuccess")}</dt>
          <dd className="font-medium tabular-nums">
            {value.last_success_at ? formatDateTime(String(value.last_success_at)) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{t("settings.backup.lastStatus")}</dt>
          <dd className="font-medium">{String(value.last_status ?? "SUCCESS")}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{t("settings.backup.retention")}</dt>
          <dd className="font-medium">{String(value.retention ?? "")}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{t("settings.backup.restoreTest")}</dt>
          <dd className="font-medium tabular-nums">{String(value.last_restore_test ?? "—")}</dd>
        </div>
        {value.latest_archive !== undefined && (
          <div>
            <dt className="text-xs text-muted-foreground">{t("settings.backup.latestArchive")}</dt>
            <dd className="font-mono text-xs">{String(value.latest_archive ?? "—")}</dd>
          </div>
        )}
        {health && (
          <div>
            <dt className="text-xs text-muted-foreground">{t("settings.backup.ledgerCounts")}</dt>
            <dd className="font-mono text-xs">
              {t("settings.backup.countsSummary", {
                accounts: health.counts.accounts ?? 0,
                journals: health.counts.journals ?? 0,
                audits: health.counts.audit_events ?? 0,
              })}
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}
