"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Clock, Copy, Grid3X3, ListChecks, Save, Search, ShieldAlert, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { useHistoryLabel } from "@/components/cb/use-cash-bank";
import { PaginationBar, SortableTh, useTablePager } from "@/components/data/data-table";
import { EmptyState, ErrorState, FormSkeleton, PageHeader, TableSkeleton } from "@/components/feedback/states";
import { FormField, NativeSelect, useErrorToast } from "@/components/forms/field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { HistoryPanel } from "@/components/workflow/approval";
import { ConfirmActionDialog } from "@/components/workflow/confirm-action-dialog";
import { StatusBadge } from "@/components/workflow/status-badge";
import { adminApi } from "@/lib/api/endpoints/admin";
import { isApiError } from "@/lib/api/errors";
import type { Role } from "@/lib/api/types/admin";
import { useSession } from "@/lib/auth/session";
import { AppLink, useAppLocale, useAppRouter } from "@/lib/i18n/navigation";
import { useDescribeError } from "@/lib/i18n/use-error-message";
import { Can, usePermission } from "@/lib/rbac/can";
import { sodConflictsOf } from "./sod";
import { useRoles } from "./users";

type MatrixTab = "directory" | "matrix" | "editor";

/** Permission codes grouped as module × action (gl.journal.post → module "gl", action "journal.post"). */
function groupPermissionsByModule(all: string[]) {
  const modules = new Map<string, string[]>();
  for (const p of all) {
    const [module] = p.split(".");
    modules.set(module, [...(modules.get(module) ?? []), p]);
  }
  return [...modules.entries()];
}

/**
 * SCR-16 Roles & 3-View RBAC Permission Matrix:
 * 1) Role Directory (coverage bars, user count, status, copy-to-new-role form)
 * 2) Cross-Role Matrix Grid (Permission / Module × Role sticky comparison grid)
 * 3) Inline Role Editor (horizontal role pills, live SoD check, grouped module permissions)
 */
export function RolesPage() {
  const t = useTranslations();
  const locale = useAppLocale();
  const router = useAppRouter();
  const describe = useDescribeError();
  const errorToast = useErrorToast();
  const queryClient = useQueryClient();
  const roles = useRoles();
  const permissionsQuery = useQuery({
    queryKey: ["permissions"],
    queryFn: ({ signal }) => adminApi.permissions(signal),
    staleTime: Infinity,
  });

  const [viewMode, setViewMode] = useState<MatrixTab>("directory");
  const [moduleFilter, setModuleFilter] = useState<string>("");
  const [permSearch, setPermSearch] = useState<string>("");
  const [inlineCode, setInlineCode] = useState<string>("ACCT");
  const [inlineDraft, setInlineDraft] = useState<Record<string, string[]>>({});
  const [form, setForm] = useState({ code: "", name: "", name_km: "", description: "", copy_from: "ACCT" });
  const [failure, setFailure] = useState<string | null>(null);

  const myRoles = useSession((s) => s.user?.roles ?? []);
  const canManage = usePermission("roles.manage");

  const allPerms = useMemo(() => permissionsQuery.data?.data ?? [], [permissionsQuery.data?.data]);
  const sensitivePerms = useMemo(() => permissionsQuery.data?.sensitive ?? [], [permissionsQuery.data?.sensitive]);
  const modules = useMemo(() => groupPermissionsByModule(allPerms), [allPerms]);
  const rolesPager = useTablePager(roles.data ?? [], {
    defaultPageSize: 10,
    extractors: {
      name: (r) => (locale === "km" ? r.name_km || r.name : r.name),
      type: (r) => (r.is_default ? t("admin.roles.default") : t("admin.roles.custom", { base: r.base_role })),
      coverage: (r) => (allPerms.length ? r.permissions.length / allPerms.length : 0),
      permissions: (r) => r.permissions.length,
      user_count: (r) => r.user_count,
      status: (r) => (r.is_active ? "ACTIVE" : "INACTIVE"),
    },
  });

  const filteredModules = useMemo(() => {
    const q = permSearch.trim().toLowerCase();
    return modules
      .filter(([mod]) => !moduleFilter || mod === moduleFilter)
      .map(([mod, list]) => [mod, q ? list.filter((p) => p.toLowerCase().includes(q)) : list] as const)
      .filter(([, list]) => list.length > 0);
  }, [modules, moduleFilter, permSearch]);

  const create = useMutation({
    mutationFn: () => adminApi.createRole(form),
    onSuccess: (r) => {
      void queryClient.invalidateQueries({ queryKey: ["roles"] });
      toast.success(t("admin.roles.created", { code: r.code }));
      setForm({ code: "", name: "", name_km: "", description: "", copy_from: "ACCT" });
      router.push(`/admin/roles/${r.code}`);
    },
    onError: (e) => setFailure(isApiError(e) && e.details[0]?.message ? e.details[0].message : describe(e).message),
  });

  const activeRole = roles.data?.find((r) => r.code === inlineCode) ?? roles.data?.[0];
  const activePerms = activeRole ? (inlineDraft[activeRole.code] ?? activeRole.permissions) : [];
  const activeOwn = activeRole ? (myRoles as readonly string[]).includes(activeRole.code) : false;
  const activeEditable = Boolean(activeRole && canManage && !activeRole.pending && !activeOwn);
  const activeConflicts = sodConflictsOf(activePerms);

  const saveInline = useMutation({
    mutationFn: () => {
      if (!activeRole) throw new Error("No role selected");
      return adminApi.updateRole(activeRole.code, { permissions: activePerms }, activeRole.version);
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(["role", updated.code], updated);
      void queryClient.invalidateQueries({ queryKey: ["roles"] });
      void queryClient.invalidateQueries({ queryKey: ["approvals"] });
      setInlineDraft((prev) => {
        const next = { ...prev };
        delete next[updated.code];
        return next;
      });
      toast.success(updated.pending ? t("admin.access.sentForApproval") : t("admin.saved"));
    },
    onError: errorToast,
  });

  const toggleInlinePerm = (perm: string) => {
    if (!activeRole) return;
    const current = inlineDraft[activeRole.code] ?? activeRole.permissions;
    const next = current.includes(perm) ? current.filter((x) => x !== perm) : [...current, perm];
    setInlineDraft((prev) => ({ ...prev, [activeRole.code]: next }));
  };

  const moduleTitle = (mod: string) => (t.has(`admin.modules.${mod}`) ? t(`admin.modules.${mod}`) : mod.toUpperCase());

  return (
    <div className="min-w-0 space-y-4">
      <PageHeader
        icon={ShieldCheck}
        title={t("admin.roles.title")}
        description={t("admin.roles.description")}
        actions={
          <div className="inline-flex rounded-lg border bg-muted/40 p-1" role="group" aria-label={t("admin.roles.views.label")}>
            {(
              [
                { id: "directory", icon: ListChecks, label: t("admin.roles.views.directory") },
                { id: "matrix", icon: Grid3X3, label: t("admin.roles.views.matrix") },
                { id: "editor", icon: SlidersHorizontal, label: t("admin.roles.views.editor") },
              ] as const
            ).map((tab) => {
              const Icon = tab.icon;
              const active = viewMode === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={active}
                  data-testid={`rbac-tab-${tab.id}`}
                  onClick={() => setViewMode(tab.id)}
                  className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                    active ? "bg-background text-foreground shadow-xs" : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Icon className="size-3.5" aria-hidden />
                  {tab.label}
                </button>
              );
            })}
          </div>
        }
      />

      {roles.isPending || permissionsQuery.isPending ? (
        <TableSkeleton rows={6} />
      ) : roles.isError ? (
        <ErrorState error={roles.error} onRetry={() => roles.refetch()} />
      ) : permissionsQuery.isError ? (
        <ErrorState error={permissionsQuery.error} onRetry={() => permissionsQuery.refetch()} />
      ) : (
        <>
          {/* GMS-BMC StatCard KPI Summary Strip */}
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("admin.roles.kpi.totalRoles")}</p>
                <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-primary" aria-hidden>
                  <ShieldCheck className="size-4" />
                </span>
              </div>
              <p className="mt-2 text-2xl font-semibold tabular-nums">{roles.data.length}</p>
            </div>
            <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("admin.roles.kpi.totalPermissions")}</p>
                <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-info-soft text-info" aria-hidden>
                  <Grid3X3 className="size-4" />
                </span>
              </div>
              <p className="mt-2 text-2xl font-semibold tabular-nums">{allPerms.length}</p>
            </div>
            <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("admin.roles.kpi.sensitivePermissions")}</p>
                <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-warning-soft text-warning" aria-hidden>
                  <ShieldAlert className="size-4" />
                </span>
              </div>
              <p className="mt-2 text-2xl font-semibold text-warning tabular-nums">{sensitivePerms.length}</p>
            </div>
            <div className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-medium text-muted-foreground khmer-safe">{t("admin.roles.kpi.pendingApprovals")}</p>
                <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-gold/15 text-gold-foreground" aria-hidden>
                  <Clock className="size-4" />
                </span>
              </div>
              <p className="mt-2 text-2xl font-semibold tabular-nums">
                {roles.data.filter((r) => Boolean(r.pending)).length}
              </p>
            </div>
          </div>

          {/* VIEW 1: ROLE DIRECTORY + COPY-TO-NEW-ROLE FORM */}
          {viewMode === "directory" && (
            <div className="space-y-4">
              <div className="overflow-x-auto rounded-xl border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
                <table className="w-full text-sm" data-testid="roles-table">
                  <caption className="sr-only">{t("admin.roles.title")}</caption>
                  <thead className="border-b border-border bg-muted/45 text-left">
                    <tr>
                      <SortableTh sortKey="code" pager={rolesPager}>{t("admin.roles.col.code")}</SortableTh>
                      <SortableTh sortKey="name" pager={rolesPager}>{t("admin.roles.col.name")}</SortableTh>
                      <SortableTh sortKey="type" pager={rolesPager}>{t("admin.roles.col.type")}</SortableTh>
                      <SortableTh sortKey="coverage" pager={rolesPager}>{t("admin.roles.col.coverage")}</SortableTh>
                      <SortableTh sortKey="permissions" pager={rolesPager} align="right">{t("admin.roles.col.permissions")}</SortableTh>
                      <SortableTh sortKey="user_count" pager={rolesPager} align="right">{t("admin.roles.col.users")}</SortableTh>
                      <SortableTh sortKey="status" pager={rolesPager}>{t("admin.users.col.status")}</SortableTh>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {rolesPager.pagedItems.map((r) => {
                      const pct = allPerms.length ? Math.round((r.permissions.length / allPerms.length) * 100) : 0;
                      return (
                        <tr key={r.code} className="transition-colors hover:bg-accent/35">
                          <td className="px-3 py-2.5">
                            <AppLink href={`/admin/roles/${r.code}`} className="font-mono text-xs font-semibold text-primary hover:underline">
                              {r.code}
                            </AppLink>
                          </td>
                          <td className="px-3 py-2.5">
                            <span className="font-medium">{locale === "km" ? r.name_km || r.name : r.name}</span>
                            {r.pending && (
                              <span className="ml-1.5 rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-xs text-warning">
                                {t("admin.pendingBadge")}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-2.5 text-muted-foreground">
                            {r.is_default ? t("admin.roles.default") : t("admin.roles.custom", { base: r.base_role })}
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="flex items-center gap-2">
                              <div className="h-2 w-24 overflow-hidden rounded-full bg-muted">
                                <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
                              </div>
                              <span className="text-xs tabular-nums text-muted-foreground">{pct}%</span>
                            </div>
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums">{r.permissions.length}</td>
                          <td className="px-3 py-2.5 text-right tabular-nums">{r.user_count}</td>
                          <td className="px-3 py-2.5">
                            <StatusBadge status={r.is_active ? "ACTIVE" : "INACTIVE"} />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <PaginationBar
                page={rolesPager.page}
                totalPages={rolesPager.totalPages}
                totalItems={rolesPager.totalItems}
                pageSize={rolesPager.pageSize}
                onPageChange={rolesPager.setPage}
                onPageSizeChange={rolesPager.setPageSize}
              />

              <Can permission="roles.manage">
                <form
                  className="space-y-3 rounded-xl border bg-card p-4"
                  onSubmit={(e) => {
                    e.preventDefault();
                    setFailure(null);
                    create.mutate();
                  }}
                  aria-labelledby="new-role-title"
                  data-testid="new-role-form"
                >
                  <h2 id="new-role-title" className="flex items-center gap-1.5 font-semibold">
                    <Copy className="size-4" aria-hidden />
                    {t("admin.roles.new")}
                  </h2>
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    <FormField id="role-copy" label={t("admin.roles.copyFrom")}>
                      <NativeSelect id="role-copy" value={form.copy_from} onChange={(e) => setForm({ ...form, copy_from: e.target.value })}>
                        {roles.data.map((r) => (
                          <option key={r.code} value={r.code}>
                            {r.code} — {locale === "km" ? r.name_km || r.name : r.name}
                          </option>
                        ))}
                      </NativeSelect>
                    </FormField>
                    <FormField id="role-code" label={t("admin.roles.col.code")} required hint={t("admin.roles.codeHint")}>
                      <Input
                        id="role-code"
                        value={form.code}
                        onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase() })}
                        aria-describedby="role-code-hint"
                      />
                    </FormField>
                    <FormField id="role-name" label={t("admin.roles.col.name")} required>
                      <Input id="role-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
                    </FormField>
                    <FormField id="role-name-km" label={t("admin.users.form.nameKm")}>
                      <Input id="role-name-km" value={form.name_km} onChange={(e) => setForm({ ...form, name_km: e.target.value })} />
                    </FormField>
                  </div>
                  {failure && (
                    <p className="text-sm text-destructive" role="alert">
                      {failure}
                    </p>
                  )}
                  <div className="flex justify-end">
                    <Button type="submit" disabled={create.isPending}>
                      <Save aria-hidden />
                      {t("admin.roles.create")}
                    </Button>
                  </div>
                </form>
              </Can>
            </div>
          )}

          {/* VIEW 2: CROSS-ROLE PERMISSION MATRIX GRID */}
          {viewMode === "matrix" && (
            <section className="space-y-3 rounded-xl border bg-card p-4" data-testid="rbac-cross-matrix">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    onClick={() => setModuleFilter("")}
                    className={`rounded-full px-2.5 py-1 text-xs font-medium transition-colors ${
                      !moduleFilter ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {t("common.all")} ({allPerms.length})
                  </button>
                  {modules.map(([mod, list]) => (
                    <button
                      key={mod}
                      type="button"
                      onClick={() => setModuleFilter(mod)}
                      className={`rounded-full px-2.5 py-1 text-xs font-medium transition-colors ${
                        moduleFilter === mod ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {moduleTitle(mod)} ({list.length})
                    </button>
                  ))}
                </div>
                <div className="relative w-full sm:w-64">
                  <Search className="pointer-events-none absolute top-2 left-2.5 size-4 text-muted-foreground" aria-hidden />
                  <Input
                    value={permSearch}
                    onChange={(e) => setPermSearch(e.target.value)}
                    placeholder={t("admin.roles.searchPermissions")}
                    aria-label={t("admin.roles.searchPermissions")}
                    className="pl-8"
                  />
                </div>
              </div>

              <div className="max-h-[620px] overflow-auto rounded-lg border">
                <table className="w-full border-collapse text-xs">
                  <caption className="sr-only">{t("admin.roles.matrix")}</caption>
                  <thead className="sticky top-0 z-20 bg-muted/95 backdrop-blur">
                    <tr>
                      <th scope="col" className="sticky left-0 z-30 min-w-56 border-r border-b bg-muted/95 px-3 py-2.5 text-left font-semibold">
                        {t("admin.roles.col.permission")}
                      </th>
                      {roles.data.map((r) => (
                        <th key={r.code} scope="col" className="min-w-20 border-b px-2 py-2 text-center font-semibold">
                          <AppLink href={`/admin/roles/${r.code}`} className="block font-mono text-[11px] text-primary hover:underline">
                            {r.code}
                          </AppLink>
                          <span className="block truncate max-w-24 text-[10px] font-normal text-muted-foreground">
                            {locale === "km" ? r.name_km || r.name : r.name}
                          </span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {filteredModules.flatMap(([mod, list]) => [
                      <tr key={`hdr-${mod}`} className="bg-muted/40">
                        <th
                          colSpan={roles.data.length + 1}
                          scope="colgroup"
                          className="sticky left-0 border-y px-3 py-1.5 text-left text-xs font-semibold tracking-wide text-foreground"
                        >
                          {moduleTitle(mod)}
                        </th>
                      </tr>,
                      ...list.map((perm) => (
                        <tr key={perm} className="border-b hover:bg-muted/20">
                          <th scope="row" className="sticky left-0 z-10 border-r bg-card px-3 py-1.5 text-left font-mono font-normal">
                            <span className="inline-flex items-center gap-1.5">
                              {perm}
                              {sensitivePerms.includes(perm) && (
                                <>
                                  <ShieldAlert className="size-3.5 shrink-0 text-warning" aria-hidden />
                                  <span className="sr-only">{t("admin.roles.sensitive")}</span>
                                </>
                              )}
                            </span>
                          </th>
                          {roles.data.map((r) => {
                            const granted = r.permissions.includes(perm);
                            return (
                              <td key={`${r.code}-${perm}`} className="px-2 py-1.5 text-center">
                                {granted ? (
                                  <span className="inline-flex size-5 items-center justify-center rounded-full bg-success-soft text-success">
                                    <Check className="size-3.5" aria-hidden />
                                    <span className="sr-only">{t("common.yes")}</span>
                                  </span>
                                ) : (
                                  <span className="text-muted-foreground/40">
                                    <span aria-hidden>—</span>
                                    <span className="sr-only">{t("common.no")}</span>
                                  </span>
                                )}
                              </td>
                            );
                          })}
                        </tr>
                      )),
                    ])}
                  </tbody>
                  <tfoot className="sticky bottom-0 z-20 bg-muted/95 font-semibold backdrop-blur">
                    <tr>
                      <th scope="row" className="sticky left-0 z-30 border-t border-r bg-muted/95 px-3 py-2 text-left">
                        {t("common.total")}
                      </th>
                      {roles.data.map((r) => (
                        <td key={`tot-${r.code}`} className="border-t px-2 py-2 text-center tabular-nums">
                          {r.permissions.length}
                        </td>
                      ))}
                    </tr>
                  </tfoot>
                </table>
              </div>
            </section>
          )}

          {/* VIEW 3: INLINE ROLE EDITOR */}
          {viewMode === "editor" && activeRole && (
            <section className="space-y-4 rounded-xl border bg-card p-4" data-testid="rbac-inline-editor">
              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t("admin.roles.selectRole")}>
                {roles.data.map((r) => (
                  <button
                    key={r.code}
                    type="button"
                    onClick={() => setInlineCode(r.code)}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                      activeRole.code === r.code
                        ? "border-primary bg-primary text-primary-foreground"
                        : "bg-background text-foreground hover:bg-muted"
                    }`}
                  >
                    <span className="font-mono">{r.code}</span> · {locale === "km" ? r.name_km || r.name : r.name}
                  </button>
                ))}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 p-3 text-sm">
                <div>
                  <p className="font-semibold">
                    {activeRole.code} — {locale === "km" ? activeRole.name_km || activeRole.name : activeRole.name}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {t("admin.users.effective", { count: activePerms.length })} · {t("admin.roles.col.users")}: {activeRole.user_count}
                  </p>
                </div>
                <Button size="sm" variant="outline" asChild>
                  <AppLink href={`/admin/roles/${activeRole.code}`}>{t("common.details")}</AppLink>
                </Button>
              </div>

              {activeOwn && (
                <p className="rounded-lg border border-info/30 bg-info/5 p-3 text-sm" role="status">
                  {t("admin.users.selfNote")}
                </p>
              )}

              <div className="grid gap-3 md:grid-cols-2">
                {modules.map(([mod, perms]) => (
                  <fieldset key={mod} className="rounded-lg border p-3" disabled={!activeEditable}>
                    <legend className="px-1 text-sm font-semibold">{moduleTitle(mod)}</legend>
                    <div className="grid gap-1.5 sm:grid-cols-2">
                      {perms.map((p) => (
                        <label key={p} className="flex items-center gap-2 text-xs">
                          <Checkbox checked={activePerms.includes(p)} onCheckedChange={() => toggleInlinePerm(p)} />
                          <span className="font-mono">{p.slice(mod.length + 1)}</span>
                          {sensitivePerms.includes(p) && (
                            <>
                              <ShieldAlert className="size-3.5 text-warning" aria-hidden />
                              <span className="sr-only">{t("admin.roles.sensitive")}</span>
                            </>
                          )}
                        </label>
                      ))}
                    </div>
                  </fieldset>
                ))}
              </div>

              <div
                className={`rounded-lg border p-3 text-sm ${activeConflicts.length ? "border-warning/40 bg-warning/10" : ""}`}
                role="status"
              >
                <p className="font-semibold">{t("admin.sod.title")}</p>
                {activeConflicts.length === 0 ? (
                  <p className="text-xs text-muted-foreground">{t("admin.sod.none")}</p>
                ) : (
                  <ul className="mt-1 list-disc pl-5 text-xs">
                    {activeConflicts.map((c) => (
                      <li key={c.code}>
                        {t("admin.sod.conflict", { description: locale === "km" ? c.description_km : c.description })}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {activeEditable && (
                <div className="flex justify-end">
                  <Button onClick={() => saveInline.mutate()} disabled={saveInline.isPending}>
                    <Save aria-hidden />
                    {t("admin.roles.save")}
                  </Button>
                </div>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}

export function RolePage({ code }: { code: string }) {
  const t = useTranslations();
  const query = useQuery({ queryKey: ["role", code], queryFn: ({ signal }) => adminApi.role(code, signal) });
  const permissions = useQuery({ queryKey: ["permissions"], queryFn: ({ signal }) => adminApi.permissions(signal), staleTime: Infinity });
  if (query.isPending || permissions.isPending) return <FormSkeleton fields={8} />;
  if (query.isError)
    return isApiError(query.error) && query.error.code === "NOT_FOUND" ? (
      <EmptyState title={t("admin.roles.notFound")} />
    ) : (
      <ErrorState error={query.error} onRetry={() => query.refetch()} />
    );
  if (permissions.isError) return <ErrorState error={permissions.error} onRetry={() => permissions.refetch()} />;
  return <RoleView key={query.data.version} role={query.data} all={permissions.data.data} sensitive={permissions.data.sensitive} />;
}

function RoleView({ role, all, sensitive }: { role: Role; all: string[]; sensitive: string[] }) {
  const t = useTranslations();
  const locale = useAppLocale();
  const queryClient = useQueryClient();
  const errorToast = useErrorToast();
  const historyLabel = useHistoryLabel();
  const me = useSession((s) => s.user?.id);
  const myRoles = useSession((s) => s.user?.roles ?? []);
  const can = { manage: usePermission("roles.manage"), approve: usePermission("roles.approve") };
  const [selected, setSelected] = useState<string[]>(role.permissions);
  const [dialog, setDialog] = useState<"approve" | "reject" | null>(null);
  const own = (myRoles as readonly string[]).includes(role.code);
  const editable = can.manage && !role.pending && !own;
  const conflicts = sodConflictsOf(selected);
  const added = selected.filter((p) => !role.permissions.includes(p));
  const update = (next: Role) => {
    queryClient.setQueryData(["role", next.code], next);
    void queryClient.invalidateQueries({ queryKey: ["roles"] });
    void queryClient.invalidateQueries({ queryKey: ["approvals"] });
  };
  const save = useMutation({
    mutationFn: () => adminApi.updateRole(role.code, { permissions: selected }, role.version),
    onSuccess: (n) => {
      update(n);
      toast.success(n.pending ? t("admin.access.sentForApproval") : t("admin.saved"));
    },
    onError: errorToast,
  });
  const toggle = (p: string) => setSelected((s) => (s.includes(p) ? s.filter((x) => x !== p) : [...s, p]));
  const effect = { currency: "USD", accounts: [role.code] };

  return (
    <div className="space-y-4" data-testid="role-page">
      <PageHeader
        icon={ShieldCheck}
        title={`${role.code} · ${locale === "km" ? role.name_km || role.name : role.name}`}
        description={role.is_default ? t("admin.roles.default") : t("admin.roles.custom", { base: role.base_role })}
        badge={<StatusBadge status={role.is_active ? "ACTIVE" : "INACTIVE"} />}
      />
      {own && (
        <p className="rounded-lg border border-info/30 bg-info/5 p-3 text-sm" role="status">
          {t("admin.users.selfNote")}
        </p>
      )}
      {role.pending && (
        <section className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm" role="status" data-testid="role-pending">
          <p>
            {t("admin.roles.pending", {
              by: role.pending.requested_by,
              count: role.pending.permissions.filter((p) => !role.permissions.includes(p)).length,
            })}
          </p>
          <p className="mt-1 font-mono text-xs">
            {role.pending.permissions.filter((p) => !role.permissions.includes(p)).join(" · ")}
          </p>
          {can.approve && (
            <div className="mt-2 flex gap-2">
              <Button size="sm" variant="outline" disabled={role.pending.requested_by_id === me} onClick={() => setDialog("reject")}>
                {t("arap.actions.reject")}
              </Button>
              <Button size="sm" disabled={role.pending.requested_by_id === me} onClick={() => setDialog("approve")} data-testid="role-approve">
                {t("arap.actions.approve")}
              </Button>
            </div>
          )}
        </section>
      )}
      <section className="rounded-xl border bg-card p-4" aria-labelledby="matrix-title">
        <h2 id="matrix-title" className="mb-1 font-semibold">
          {t("admin.roles.matrix")}
        </h2>
        <p className="mb-3 text-xs text-muted-foreground">{t("admin.roles.sensitiveHint")}</p>
        <div className="space-y-3">
          {groupPermissionsByModule(all).map(([module, perms]) => (
            <fieldset key={module} className="rounded-lg border p-3" disabled={!editable}>
              <legend className="px-1 text-sm font-medium">{t.has(`admin.modules.${module}`) ? t(`admin.modules.${module}`) : module}</legend>
              <div className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2 lg:grid-cols-3">
                {perms.map((p) => (
                  <label key={p} className="flex items-center gap-2 text-sm">
                    <Checkbox checked={selected.includes(p)} onCheckedChange={() => toggle(p)} data-testid={`perm-${p}`} />
                    <span className="font-mono text-xs">{p.slice(module.length + 1)}</span>
                    {sensitive.includes(p) && (
                      <>
                        <ShieldAlert className="size-3.5 text-warning" aria-hidden />
                        <span className="sr-only">{t("admin.roles.sensitive")}</span>
                      </>
                    )}
                  </label>
                ))}
              </div>
            </fieldset>
          ))}
        </div>
      </section>
      <section
        className={`rounded-lg border p-3 text-sm ${conflicts.length ? "border-warning/40 bg-warning/10" : ""}`}
        aria-labelledby="role-sod"
        data-testid="sod-panel"
      >
        <h3 id="role-sod" className="mb-1 font-semibold">
          {t("admin.sod.title")}
        </h3>
        {conflicts.length === 0 ? (
          <p className="text-muted-foreground">{t("admin.sod.none")}</p>
        ) : (
          <ul className="list-disc pl-5">
            {conflicts.map((c) => (
              <li key={c.code}>{t("admin.sod.conflict", { description: locale === "km" ? c.description_km : c.description })}</li>
            ))}
          </ul>
        )}
      </section>
      {editable && (
        <div className="flex flex-wrap items-center justify-end gap-3">
          {added.some((p) => sensitive.includes(p)) && <span className="text-xs text-warning">{t("admin.roles.willNeedApproval")}</span>}
          <Button onClick={() => save.mutate()} disabled={save.isPending} data-testid="role-save">
            <Save aria-hidden />
            {t("admin.roles.save")}
          </Button>
        </div>
      )}
      <div className="rounded-xl border bg-card p-4">
        <HistoryPanel events={role.history.map((h) => ({ ...h, action: historyLabel(h.action) }))} />
      </div>
      <ConfirmActionDialog
        open={dialog === "approve"}
        onOpenChange={(o) => !o && setDialog(null)}
        action="approve"
        title={t("admin.roles.approveTitle", { code: role.code })}
        effect={effect}
        thresholdAmount="0"
        onConfirm={async ({ idempotencyKey }) => {
          const n = await adminApi.decideRole(role.code, "approve", "", idempotencyKey);
          update(n);
          return t("status.APPROVED");
        }}
      />
      <ConfirmActionDialog
        open={dialog === "reject"}
        onOpenChange={(o) => !o && setDialog(null)}
        action="reject"
        title={t("admin.roles.rejectTitle", { code: role.code })}
        reasonLabel={t("common.comment")}
        effect={effect}
        thresholdAmount="0"
        onConfirm={async ({ reason, idempotencyKey }) => {
          const n = await adminApi.decideRole(role.code, "reject", reason, idempotencyKey);
          update(n);
          return t("status.REJECTED");
        }}
      />
    </div>
  );
}
