"use client";

import {
  BarChart3, BookOpen, Building2, ChevronRight, Clock, Coins, FileBarChart, FileSpreadsheet, Landmark,
  Percent, Receipt, Search, ShieldCheck, ShoppingCart, Target, Wallet, type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { PageHeader } from "@/components/feedback/states";
import { Input } from "@/components/ui/input";
import { AppLink } from "@/lib/i18n/navigation";
import { useAccessContext } from "@/lib/rbac/can";
import { hasPermission } from "@/lib/rbac/permissions";
import { CATEGORY_ORDER, REPORT_CATALOGUE, type ReportCategory } from "@/lib/reports/catalogue";
import { cn } from "@/lib/utils";

const CATEGORY_STYLE: Record<ReportCategory, { icon: LucideIcon; ring: string }> = {
  statements: { icon: BarChart3, ring: "bg-accent text-primary" },
  ledger: { icon: BookOpen, ring: "bg-info-soft text-info" },
  receivables: { icon: Receipt, ring: "bg-success-soft text-success" },
  payables: { icon: ShoppingCart, ring: "bg-gold/15 text-gold-foreground" },
  cash: { icon: Landmark, ring: "bg-info-soft text-info" },
  analysis: { icon: Wallet, ring: "bg-warning-soft text-warning" },
  tax: { icon: Percent, ring: "bg-gold/15 text-gold-foreground" },
  assets: { icon: Building2, ring: "bg-accent text-primary" },
  controls: { icon: ShieldCheck, ring: "bg-success-soft text-success" },
};

/** SCR-15 GMS-BMC Report Explorer: KPI summary strip, category pills, search filter, and interactive report cards. */
export function ReportCatalogue() {
  const t = useTranslations("reports");
  const tCommon = useTranslations("common");
  const access = useAccessContext();
  const [search, setSearch] = useState("");
  const [activeCategory, setActiveCategory] = useState<string>("");
  const term = search.trim().toLowerCase();

  const permitted = REPORT_CATALOGUE.filter((e) => hasPermission(access.permissions, e.permission));
  const allowed = permitted.filter(
    (e) =>
      (!activeCategory || e.category === activeCategory) &&
      (!term || `${e.id} ${t(`list.${e.slug}.title`)} ${t(`list.${e.slug}.description`)}`.toLowerCase().includes(term)),
  );

  const statementCount = permitted.filter((e) => e.category === "statements").length;
  const controlCount = permitted.filter((e) => e.category === "controls" || e.category === "ledger").length;
  const readyCount = permitted.filter((e) => !e.phase).length;

  const visibleCategories = CATEGORY_ORDER.filter((cat) => permitted.some((e) => e.category === cat));

  return (
    <div className="min-w-0 space-y-5" data-testid="report-catalogue">
      <PageHeader icon={FileBarChart} title={t("title")} description={t("description")} />

      {/* GMS-BMC 4-Card StatCard Summary Strip */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" data-print="hide">
        {[
          { label: t("title"), value: readyCount, icon: FileBarChart, ring: "bg-accent text-primary" },
          { label: t("category.statements"), value: statementCount, icon: Coins, ring: "bg-success-soft text-success" },
          { label: t("category.controls"), value: controlCount, icon: ShieldCheck, ring: "bg-info-soft text-info" },
          { label: tCommon("export"), value: "PDF · XLSX · CSV", icon: FileSpreadsheet, ring: "bg-gold/15 text-gold-foreground" },
        ].map((card) => {
          const Icon = card.icon;
          return (
            <div
              key={card.label}
              className="rounded-xl border border-border bg-gradient-to-b from-card to-muted/30 p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]"
            >
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-medium text-muted-foreground khmer-safe">{card.label}</p>
                <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", card.ring)} aria-hidden>
                  <Icon className="size-4" />
                </span>
              </div>
              <p className="mt-2 text-xl font-semibold tracking-tight text-foreground tabular-nums">{card.value}</p>
            </div>
          );
        })}
      </div>

      {/* GMS-BMC Filter Bar with Category Pills + Search */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-3 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            aria-pressed={!activeCategory}
            onClick={() => setActiveCategory("")}
            className={cn(
              "cursor-pointer rounded-full px-3 py-1 text-xs font-medium transition-colors khmer-safe",
              !activeCategory ? "bg-primary text-primary-foreground shadow-xs" : "bg-muted text-muted-foreground hover:text-foreground",
            )}
          >
            {tCommon("all")} ({permitted.length})
          </button>
          {visibleCategories.map((cat) => {
            const count = permitted.filter((e) => e.category === cat).length;
            const selected = activeCategory === cat;
            return (
              <button
                key={cat}
                type="button"
                aria-pressed={selected}
                onClick={() => setActiveCategory(cat)}
                className={cn(
                  "cursor-pointer rounded-full px-3 py-1 text-xs font-medium transition-colors khmer-safe",
                  selected ? "bg-primary text-primary-foreground shadow-xs" : "bg-muted text-muted-foreground hover:text-foreground",
                )}
              >
                {t(`category.${cat}`)} ({count})
              </button>
            );
          })}
        </div>

        <div className="relative w-full sm:w-72">
          <label htmlFor="report-search" className="sr-only">{t("search")}</label>
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            id="report-search"
            type="search"
            placeholder={t("search")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="pl-8.5"
          />
        </div>
      </div>

      {allowed.length === 0 && <p className="text-sm text-muted-foreground khmer-safe">{t("none")}</p>}

      <div className="space-y-6">
        {CATEGORY_ORDER.map((category) => {
          const entries = allowed.filter((e) => e.category === category);
          if (!entries.length) return null;
          const meta = CATEGORY_STYLE[category] ?? { icon: Target, ring: "bg-accent text-primary" };
          const CatIcon = meta.icon;
          return (
            <section key={category} aria-labelledby={`cat-${category}`} className="space-y-2.5">
              <h2 id={`cat-${category}`} className="flex items-center gap-2 text-xs font-semibold tracking-wider text-muted-foreground uppercase khmer-safe">
                <CatIcon className="size-3.5 text-primary" aria-hidden />
                {t(`category.${category}`)}
              </h2>
              <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {entries.map((e) => {
                  const body = (
                    <>
                      <span className={cn("mt-0.5 grid size-9 shrink-0 place-items-center rounded-xl", meta.ring)} aria-hidden>
                        <CatIcon className="size-4" />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-1.5 font-semibold text-foreground khmer-safe">
                          <span>{t(`list.${e.slug}.title`)}</span>
                          <span className="rounded-md bg-muted px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted-foreground">
                            {e.id}
                          </span>
                        </span>
                        <span className="mt-0.5 block text-xs leading-relaxed text-muted-foreground khmer-safe">
                          {t(`list.${e.slug}.description`)}
                        </span>
                        {e.phase && (
                          <span className="mt-1.5 inline-flex items-center gap-1 rounded-full border border-warning/30 bg-warning-soft px-2 py-0.5 text-[11px] font-medium text-warning">
                            <Clock className="size-3" aria-hidden />
                            {t("phase", { phase: e.phase })}
                          </span>
                        )}
                      </span>
                      {!e.phase && (
                        <ChevronRight className="mt-1 size-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary" aria-hidden />
                      )}
                    </>
                  );
                  return (
                    <li key={e.id}>
                      {e.phase ? (
                        <div className="flex h-full gap-3 rounded-xl border border-dashed border-border bg-card/70 p-3.5 opacity-80" aria-disabled="true">
                          {body}
                        </div>
                      ) : (
                        <AppLink
                          href={e.path ?? `/reports/${e.slug}`}
                          className="group flex h-full gap-3 rounded-xl border border-border bg-gradient-to-b from-card to-muted/20 p-3.5 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)] transition-all hover:-translate-y-px hover:border-primary/35 hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                          data-testid={`report-${e.slug}`}
                        >
                          {body}
                        </AppLink>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          );
        })}
      </div>
    </div>
  );
}
