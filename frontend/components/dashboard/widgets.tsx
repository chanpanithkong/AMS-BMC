"use client";

import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowRight, CheckCircle2, Clock, Coins, Landmark, Receipt, ShoppingCart, TableIcon, TrendingUp,
  Wallet, type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useState, type ReactNode } from "react";
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CardSkeleton, ErrorState } from "@/components/feedback/states";
import { AmountText } from "@/components/finance/amount";
import { NativeSelect } from "@/components/forms/field";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/workflow/status-badge";
import { dashboardApi } from "@/lib/api/endpoints/statements";
import { useFormatters } from "@/lib/api/hooks";
import type { AnyStatus } from "@/lib/api/types/common";
import type { DashboardKpis } from "@/lib/api/types/statements";
import { useCurrentCompany } from "@/lib/auth/session";
import { todayBusinessDate } from "@/lib/format/dates";
import { AppLink, useAppLocale } from "@/lib/i18n/navigation";
import { D } from "@/lib/money/decimal";
import { addDays } from "@/lib/money/invoice";
import { usePermission } from "@/lib/rbac/can";
import { useUiStore } from "@/lib/stores/ui";
import { cn } from "@/lib/utils";

type Preset = "month" | "last_month" | "quarter" | "year";

function rangeOf(preset: Preset, today: string): { date_from: string; date_to: string } {
  const y = Number(today.slice(0, 4));
  const m = Number(today.slice(5, 7));
  const first = (yy: number, mm: number) => `${yy}-${String(mm).padStart(2, "0")}-01`;
  if (preset === "last_month") {
    const [py, pm] = m === 1 ? [y - 1, 12] : [y, m - 1];
    return { date_from: first(py, pm), date_to: addDays(first(y, m), -1) };
  }
  if (preset === "quarter") return { date_from: first(y, Math.floor((m - 1) / 3) * 3 + 1), date_to: today };
  if (preset === "year") return { date_from: `${y}-01-01`, date_to: today };
  return { date_from: first(y, m), date_to: today };
}

/** GMS-BMC Section Widget: header bar, skeleton, error with retry and content (SCR-02 states). */
function Widget<T>({ title, query, children, className, badge, testId, action }: {
  title: string; query: UseQueryResult<T>; children: (data: T) => ReactNode; className?: string; badge?: ReactNode; testId?: string; action?: ReactNode;
}) {
  if (query.isPending) return <CardSkeleton className={className} />;
  return (
    <section
      className={cn(
        "min-w-0 overflow-hidden rounded-xl border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]",
        className,
      )}
      aria-label={title}
      data-testid={testId}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/70 bg-muted/25 px-4 py-3">
        <h2 className="flex items-center gap-2 text-[14px] font-semibold tracking-tight text-foreground khmer-safe">
          {title}
          {badge}
        </h2>
        {action}
      </div>
      <div className="p-4">
        {query.isError ? <ErrorState compact error={query.error} onRetry={() => query.refetch()} /> : children(query.data as T)}
      </div>
    </section>
  );
}

const KPI_LINKS: Record<string, (k: DashboardKpis) => string> = {
  revenue: (k) => `/reports/income-statement?from=${k.date_from}&to=${k.date_to}`,
  expenses: (k) => `/reports/expenses-by-category?from=${k.date_from}&to=${k.date_to}`,
  net_profit: (k) => `/reports/income-statement?from=${k.date_from}&to=${k.date_to}`,
  cash: () => "/cash-bank/accounts",
  bank: () => "/cash-bank/accounts",
  ar: () => "/sales/aging",
  ap: () => "/purchases/aging",
  overdue_ar: () => "/sales/invoices?status=OVERDUE",
  upcoming_ap: () => "/purchases/invoices?status=OPEN",
};

const KPI_STYLE: Record<string, { icon: LucideIcon; ring: string }> = {
  revenue: { icon: TrendingUp, ring: "bg-accent text-primary" },
  expenses: { icon: Wallet, ring: "bg-warning-soft text-warning" },
  net_profit: { icon: Coins, ring: "bg-success-soft text-success" },
  cash: { icon: Wallet, ring: "bg-accent text-primary" },
  bank: { icon: Landmark, ring: "bg-info-soft text-info" },
  ar: { icon: Receipt, ring: "bg-info-soft text-info" },
  ap: { icon: ShoppingCart, ring: "bg-gold/15 text-gold-foreground" },
  overdue_ar: { icon: AlertTriangle, ring: "bg-danger-soft text-danger" },
  upcoming_ap: { icon: Clock, ring: "bg-warning-soft text-warning" },
};

/** SCR-02 GMS-BMC Dashboard widgets: StatCard KPI tiles, 12-month trend, cash, reconciliations, pending & recent. */
export function DashboardWidgets() {
  const t = useTranslations("dashboard");
  const locale = useAppLocale();
  const format = useFormatters();
  const company = useCurrentCompany();
  const companyId = useUiStore((s) => s.companyId);
  const today = todayBusinessDate();
  const [preset, setPreset] = useState<Preset>("month");
  const [branch, setBranch] = useState("");
  const range = { ...rangeOf(preset, today), branch_id: branch || null };
  const can = { is: usePermission("rpt.income_statement"), kpi: usePermission("rpt.kpi"), cash: usePermission("cb.cash.view"), bank: usePermission("cb.bank.view"), rec: usePermission("cb.reconcile") };
  const seeProfit = can.is || can.kpi;
  const seeCash = can.cash || can.bank;
  // The cashier sees own cash only; bank reconciliation status is for bank users (FR-DASH-001).
  const seeRec = (can.rec || can.bank) && !(can.cash && !can.bank);
  const kpis = useQuery({ queryKey: ["dash", "kpis", companyId, range], queryFn: ({ signal }) => dashboardApi.kpis(range, signal) });
  const trend = useQuery({ queryKey: ["dash", "trend", companyId, range.date_to, branch], queryFn: ({ signal }) => dashboardApi.trend(range, signal), enabled: seeProfit });
  const cash = useQuery({ queryKey: ["dash", "cash", companyId, range.date_to], queryFn: ({ signal }) => dashboardApi.cash(range, signal), enabled: seeCash });
  const recs = useQuery({ queryKey: ["dash", "recs", companyId], queryFn: ({ signal }) => dashboardApi.reconciliations(signal), enabled: seeRec, retry: false });
  const pending = useQuery({ queryKey: ["dash", "pending", companyId], queryFn: ({ signal }) => dashboardApi.pending(signal) });
  const recent = useQuery({ queryKey: ["dash", "recent", companyId], queryFn: ({ signal }) => dashboardApi.recent(signal) });
  const budget = useQuery({ queryKey: ["dash", "budget", companyId], queryFn: ({ signal }) => dashboardApi.budget(signal), enabled: seeProfit });
  const [table, setTable] = useState(false);

  const kpiKeys = ["revenue", "expenses", "net_profit", "cash", "bank", "ar", "ap", "overdue_ar", "upcoming_ap"] as const;
  const head = "px-2.5 py-2 text-left text-[11px] font-semibold tracking-wide uppercase text-muted-foreground whitespace-nowrap";

  return (
    <div className="space-y-4" data-testid="dashboard-widgets">
      <form
        className="flex flex-wrap items-end gap-3 rounded-xl border border-border bg-card p-3.5 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]"
        aria-label={t("filters")}
        onSubmit={(e) => e.preventDefault()}
      >
        <label className="space-y-1 text-sm">
          <span className="block text-xs font-medium text-muted-foreground khmer-safe">{t("period")}</span>
          <NativeSelect value={preset} onChange={(e) => setPreset(e.target.value as Preset)} data-testid="dash-period" className="w-auto">
            {(["month", "last_month", "quarter", "year"] as const).map((p) => <option key={p} value={p}>{t(`presets.${p}`)}</option>)}
          </NativeSelect>
        </label>
        {company && company.branches.length > 1 && (
          <label className="space-y-1 text-sm">
            <span className="block text-xs font-medium text-muted-foreground khmer-safe">{t("branch")}</span>
            <NativeSelect value={branch} onChange={(e) => setBranch(e.target.value)} className="w-auto">
              <option value="">{t("allBranches")}</option>
              {company.branches.map((b) => <option key={b.id} value={b.id}>{locale === "km" ? b.name_km : b.name}</option>)}
            </NativeSelect>
          </label>
        )}
        <p className="pb-1.5 text-xs text-muted-foreground tabular-nums khmer-safe">
          {format.date(range.date_from)} – {format.date(range.date_to)} · {t("postedOnly")}
        </p>
      </form>

      {kpis.isPending ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">{Array.from({ length: 5 }, (_, i) => <CardSkeleton key={i} />)}</div>
      ) : kpis.isError ? (
        <section className="rounded-xl border border-border bg-card"><ErrorState compact error={kpis.error} onRetry={() => kpis.refetch()} /></section>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5" aria-label={t("kpis")}>
          {kpiKeys.filter((k) => kpis.data[k] !== null).map((k) => {
            const value = kpis.data[k]!;
            const negative = D(value).isNegative();
            const meta = KPI_STYLE[k] ?? KPI_STYLE.revenue;
            const Icon = meta.icon;
            return (
              <li key={k}>
                <AppLink
                  href={KPI_LINKS[k](kpis.data)}
                  className="group relative block h-full overflow-hidden rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)] transition-all hover:-translate-y-px hover:border-primary/35 hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  data-testid={`kpi-${k}`}
                >
                  <span className="flex items-start justify-between gap-2">
                    <span className="text-[12.5px] font-medium text-muted-foreground khmer-safe">
                      {t(`kpi.${k}`, { days: kpis.data.upcoming_days })}
                    </span>
                    <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", meta.ring)} aria-hidden>
                      <Icon className="size-4" />
                    </span>
                  </span>
                  <span
                    className={cn(
                      "mt-2 block text-[1.45rem] leading-tight font-semibold tracking-tight text-foreground tabular-nums",
                      negative && "text-destructive",
                      k === "overdue_ar" && D(value).gt(0) && "text-destructive",
                    )}
                    data-value={value}
                  >
                    {format.amount(value, "USD")}{" "}
                    <span className="text-xs font-normal text-muted-foreground">USD</span>
                  </span>
                  <span className="mt-1.5 flex items-center justify-between text-xs text-muted-foreground">
                    <span className="tabular-nums khmer-safe">
                      {["cash", "bank", "ar", "ap"].includes(k) ? t("atDate", { date: format.date(kpis.data.date_to) }) : "\u00A0"}
                    </span>
                    <ArrowRight className="size-3.5 text-primary opacity-0 transition-opacity group-hover:opacity-100" aria-hidden />
                  </span>
                </AppLink>
              </li>
            );
          })}
        </ul>
      )}

      <div className="grid gap-4 xl:grid-cols-3">
        {seeProfit && (
          <Widget
            title={t("trend")}
            query={trend}
            className="xl:col-span-2"
            testId="trend-widget"
            action={
              <Button size="sm" variant="ghost" onClick={() => setTable((v) => !v)} aria-pressed={table}>
                <TableIcon aria-hidden />
                {table ? t("showChart") : t("showTable")}
              </Button>
            }
          >
            {(data) =>
              table ? (
                <div className="relative overflow-x-auto">
                  <table className="w-full text-sm">
                    <caption className="sr-only">{t("trend")}</caption>
                    <thead className="border-b border-border bg-muted/35">
                      <tr>
                        <th scope="col" className={head}>{t("month")}</th>
                        <th scope="col" className={`${head} text-right`}>{t("kpi.revenue")}</th>
                        <th scope="col" className={`${head} text-right`}>{t("kpi.expenses")}</th>
                        <th scope="col" className={`${head} text-right`}>{t("kpi.net_profit")}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {data.data.map((p) => (
                        <tr key={p.period}>
                          <td className="px-2.5 py-1.5 khmer-safe">{locale === "km" ? p.label_km : p.label}</td>
                          <td className="px-2.5 py-1.5"><AmountText value={p.revenue} currency="USD" /></td>
                          <td className="px-2.5 py-1.5"><AmountText value={p.expenses} currency="USD" /></td>
                          <td className="px-2.5 py-1.5"><AmountText value={p.profit} currency="USD" /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="h-64" role="img" aria-label={t("trendLabel")}>
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart
                      data={data.data.map((p) => ({
                        label: locale === "km" ? p.label_km : p.label,
                        revenue: Number(p.revenue),
                        expenses: Number(p.expenses),
                        profit: Number(p.profit),
                      }))}
                      margin={{ left: 8, right: 8, top: 8 }}
                    >
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                      <XAxis dataKey="label" tick={{ fontSize: 11, fill: "var(--muted-foreground)" }} interval="preserveStartEnd" />
                      <YAxis
                        tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                        tickFormatter={(v: number) => (Math.abs(v) >= 1000 ? `${Math.round(v / 1000)}k` : String(v))}
                        width={44}
                      />
                      <Tooltip
                        formatter={(v) => format.amount(String(v), "USD")}
                        contentStyle={{ background: "var(--popover)", border: "1px solid var(--border)", borderRadius: 10, fontSize: 12 }}
                      />
                      <Legend wrapperStyle={{ fontSize: 12 }} />
                      <Bar dataKey="revenue" name={t("kpi.revenue")} fill="var(--primary)" radius={[4, 4, 0, 0]} />
                      <Bar dataKey="expenses" name={t("kpi.expenses")} fill="var(--gold)" radius={[4, 4, 0, 0]} />
                      <Line dataKey="profit" name={t("kpi.net_profit")} stroke="var(--info)" strokeWidth={2.25} dot={{ r: 3 }} />
                    </ComposedChart>
                  </ResponsiveContainer>
                </div>
              )
            }
          </Widget>
        )}

        <Widget
          title={t("pending.title")}
          query={pending}
          testId="pending-widget"
          badge={
            <span className="inline-flex items-center gap-1 rounded-full border border-warning/30 bg-warning-soft px-2 py-0.5 text-[11px] font-medium text-warning">
              <Clock className="size-3" aria-hidden />
              {t("pending.badge")}
            </span>
          }
        >
          {(data) => (
            <div className="space-y-2.5 text-sm">
              <AppLink
                href="/approvals"
                className="flex items-center justify-between rounded-lg border border-border bg-muted/25 px-3 py-2 transition-colors hover:border-primary/35 hover:bg-accent/50"
                data-testid="pending-approvals"
              >
                <span className="font-medium khmer-safe">{t("pending.approvals")}</span>
                <span className="text-lg font-semibold text-primary tabular-nums">{data.approvals}</span>
              </AppLink>
              {data.approved_unposted.length === 0 ? (
                <p className="text-muted-foreground khmer-safe">{t("pending.none")}</p>
              ) : (
                <ul className="space-y-1.5">
                  {data.approved_unposted.map((p) => (
                    <li key={p.type} className="flex justify-between gap-2" data-testid={`pending-${p.type}`}>
                      <span className="khmer-safe">{t(`pending.types.${p.type}`, { count: p.count })}</span>
                      <AmountText value={p.total} currency="USD" withCode />
                    </li>
                  ))}
                </ul>
              )}
              <p className="text-xs text-muted-foreground khmer-safe">{t("pending.note")}</p>
            </div>
          )}
        </Widget>

        {seeCash && (
          <Widget title={t("cash")} query={cash} testId="cash-widget">
            {(data) =>
              data.data.length === 0 ? (
                <p className="text-sm text-muted-foreground khmer-safe">{t("noAccounts")}</p>
              ) : (
                <ul className="divide-y divide-border text-sm">
                  {data.data.map((a) => (
                    <li key={a.id} className="flex items-center justify-between gap-2 py-2 first:pt-0 last:pb-0">
                      <AppLink href={`/cash-bank/accounts/${a.id}`} className="min-w-0 truncate font-medium hover:text-primary hover:underline khmer-safe">
                        {a.code} · {locale === "km" ? a.name_km : a.name}
                      </AppLink>
                      <AmountText value={a.balance} currency={a.currency} withCode className="shrink-0" />
                    </li>
                  ))}
                </ul>
              )
            }
          </Widget>
        )}

        {seeRec && (
          <Widget title={t("reconciliations")} query={recs} testId="rec-widget">
            {(data) => (
              <ul className="space-y-2.5 text-sm">
                {data.data.map((r) => (
                  <li key={r.bank_account_id} className="flex items-start gap-2.5">
                    {r.unreconciled_items === 0 ? (
                      <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden />
                    ) : (
                      <Landmark className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
                    )}
                    <span className="min-w-0">
                      <AppLink
                        href={r.in_progress_id ? `/cash-bank/reconciliations/${r.in_progress_id}` : "/cash-bank/reconciliations"}
                        className="font-medium hover:text-primary hover:underline"
                      >
                        {r.code}
                      </AppLink>
                      <span className="block text-xs text-muted-foreground khmer-safe">
                        {r.last_completed ? t("lastReconciled", { date: format.date(r.last_completed) }) : t("neverReconciled")} ·{" "}
                        {t("unreconciled", { count: r.unreconciled_items })}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Widget>
        )}

        {seeProfit && (
          <Widget title={t("budget.title")} query={budget} testId="budget-widget">
            {(data) => (data.available ? null : <p className="text-sm text-muted-foreground khmer-safe">{t("budget.none")}</p>)}
          </Widget>
        )}

        <Widget title={t("recent.title")} query={recent} className="xl:col-span-3" testId="recent-widget">
          {(data) =>
            data.data.length === 0 ? (
              <p className="text-sm text-muted-foreground khmer-safe">{t("recent.empty")}</p>
            ) : (
              <div className="relative overflow-x-auto rounded-lg border border-border">
                <table className="w-full min-w-[36rem] text-sm">
                  <caption className="sr-only">{t("recent.title")}</caption>
                  <thead className="border-b border-border bg-muted/40">
                    <tr>
                      {["date", "number", "type", "description"].map((c) => (
                        <th key={c} scope="col" className={head}>{t(`recent.${c}`)}</th>
                      ))}
                      <th scope="col" className={`${head} text-right`}>{t("recent.amount")} (USD)</th>
                      <th scope="col" className={head}>{t("recent.status")}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {data.data.map((r) => (
                      <tr key={r.id} className="transition-colors hover:bg-accent/30">
                        <td className="px-2.5 py-2 tabular-nums whitespace-nowrap">{format.date(r.date)}</td>
                        <td className="px-2.5 py-2 whitespace-nowrap">
                          {r.href ? (
                            <AppLink href={r.href} className="font-mono text-xs font-semibold text-primary hover:underline">
                              {r.number}
                            </AppLink>
                          ) : (
                            r.number
                          )}
                        </td>
                        <td className="px-2.5 py-2 whitespace-nowrap khmer-safe">
                          {t.has(`recent.types.${r.type}`) ? t(`recent.types.${r.type}`) : r.type}
                        </td>
                        <td className="px-2.5 py-2"><span className="line-clamp-1 khmer-safe">{r.description}</span></td>
                        <td className="px-2.5 py-2"><AmountText value={r.amount} currency={r.currency} /></td>
                        <td className="px-2.5 py-2"><StatusBadge status={r.status as AnyStatus} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        </Widget>
      </div>
    </div>
  );
}
