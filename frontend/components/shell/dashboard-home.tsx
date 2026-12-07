"use client";

import { useQuery } from "@tanstack/react-query";
import { LayoutDashboard, Lock } from "lucide-react";
import { useTranslations } from "next-intl";
import { DashboardWidgets } from "@/components/dashboard/widgets";
import { CardSkeleton, ErrorState, PageHeader } from "@/components/feedback/states";
import { StatusBadge } from "@/components/workflow/status-badge";
import { orgApi } from "@/lib/api/endpoints/org";
import { useCurrentCompany, useSession } from "@/lib/auth/session";
import { formatDate, todayBusinessDate } from "@/lib/format/dates";
import { AppLink, useAppLocale } from "@/lib/i18n/navigation";
import { useAccessContext } from "@/lib/rbac/can";
import { visibleMenu } from "@/lib/rbac/menu";
import { useLocalName } from "./switchers";

function SectionCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="overflow-hidden rounded-xl border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
      <div className="border-b border-border/70 bg-muted/25 px-4 py-3">
        <h2 className="text-[14px] font-semibold tracking-tight text-foreground khmer-safe">{title}</h2>
      </div>
      <div className="p-4">{children}</div>
    </section>
  );
}

/**
 * SCR-02 GMS-BMC styled Dashboard: role-specific StatCard KPI widgets, company context,
 * permitted workspace shortcuts, and accounting period posture.
 */
export function DashboardHome() {
  const t = useTranslations();
  const locale = useAppLocale();
  const localName = useLocalName();
  const user = useSession((s) => s.user);
  const company = useCurrentCompany();
  const access = useAccessContext();
  const periods = useQuery({ queryKey: ["fiscal-years", company?.id], queryFn: orgApi.fiscalYears });
  if (!user || !company) return null;

  const year = periods.data?.data[0];
  const menu = visibleMenu(access);

  return (
    <div data-testid="dashboard" className="space-y-5">
      <PageHeader
        icon={LayoutDashboard}
        title={t("dashboard.welcome", { name: locale === "km" ? user.full_name_km : user.full_name })}
        description={t("dashboard.signedInAs", { role: user.roles.map((r) => t(`roles.${r}`)).join(", ") })}
      />
      <DashboardWidgets />
      <div className="grid gap-4 lg:grid-cols-3">
        <SectionCard title={t("dashboard.company")}>
          <dl className="space-y-2.5 text-sm">
            <div className="flex justify-between gap-3">
              <dt className="text-muted-foreground khmer-safe">{t("dashboard.company")}</dt>
              <dd className="text-right font-medium text-foreground khmer-safe">{localName(company)}</dd>
            </div>
            <div className="flex justify-between gap-3">
              <dt className="text-muted-foreground khmer-safe">{t("dashboard.baseCurrency")}</dt>
              <dd className="rounded-md bg-accent px-2 py-0.5 font-mono text-xs font-semibold text-primary">{company.base_currency}</dd>
            </div>
            <div className="flex justify-between gap-3">
              <dt className="text-muted-foreground khmer-safe">{t("dashboard.businessDate")}</dt>
              <dd className="font-medium tabular-nums">{formatDate(todayBusinessDate(), user.date_format)}</dd>
            </div>
          </dl>
        </SectionCard>

        <SectionCard title={t("dashboard.yourAccess")}>
          <ul className="flex flex-wrap gap-1.5" data-testid="access-list">
            {menu.map((group) => (
              <li key={group.id}>
                <AppLink
                  href={group.items[0].path}
                  className="inline-flex items-center gap-1 rounded-full border border-border bg-background px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:border-primary/35 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none khmer-safe"
                >
                  {t(group.labelKey)}
                  {group.level === "limited" && <span className="text-muted-foreground">({t("nav.limited")})</span>}
                </AppLink>
              </li>
            ))}
          </ul>
        </SectionCard>

        {periods.isPending ? (
          <CardSkeleton />
        ) : periods.isError ? (
          <section className="rounded-xl border border-border bg-card shadow-xs">
            <ErrorState compact error={periods.error} onRetry={() => periods.refetch()} />
          </section>
        ) : (
          <SectionCard title={t("dashboard.openPeriods", { year: year?.name ?? "" })}>
            <ul className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
              {year?.periods.map((period) => (
                <li key={period.id} className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1 truncate khmer-safe">
                    {period.status === "CLOSED" && <Lock className="size-3 text-muted-foreground" aria-hidden />}
                    {localName(period)}
                  </span>
                  <StatusBadge status={period.status} />
                </li>
              ))}
            </ul>
          </SectionCard>
        )}
      </div>
    </div>
  );
}
