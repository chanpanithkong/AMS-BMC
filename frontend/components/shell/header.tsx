"use client";

import { useQuery } from "@tanstack/react-query";
import {
  BookOpen, ChevronDown, ChevronRight, Coins, Landmark, Menu, PanelLeft, Plus, Receipt, ShoppingCart, Wallet,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { Fragment, useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { orgApi } from "@/lib/api/endpoints/org";
import { isMock } from "@/lib/config";
import { todayBusinessDate } from "@/lib/format/dates";
import { AppLink, useBarePathname } from "@/lib/i18n/navigation";
import { usePermission } from "@/lib/rbac/can";
import { findMenuItem } from "@/lib/rbac/menu";
import { useUiStore } from "@/lib/stores/ui";
import { cn } from "@/lib/utils";
import { GlobalSearch } from "./global-search";
import { NotificationsBell } from "./notifications-bell";
import { CompanyBranchSwitcher, HEADER_PILL, LanguageSwitch } from "./switchers";
import { UserMenu } from "./user-menu";

const STATIC_LABELS: Record<string, string> = {
  "/profile": "nav.items.profile",
  "/403": "nav.items.forbidden",
  "/dev": "nav.items.dev",
};

/** Breadcrumbs on every page (SRS §14.1): Home › group › screen › record. */
export function Breadcrumbs() {
  const t = useTranslations();
  const pathname = useBarePathname();
  const match = findMenuItem(pathname);
  const crumbs: { label: string; href?: string }[] = [];

  if (match) {
    if (match.group.items.length > 1) crumbs.push({ label: t(match.group.labelKey) });
    const tail = pathname.slice(match.item.path.length).split("/").filter(Boolean);
    crumbs.push({ label: t(match.item.labelKey), href: tail.length ? match.item.path : undefined });
    // Record identifiers are shown as they are (document numbers, ids).
    tail.forEach((segment) => crumbs.push({ label: decodeURIComponent(segment) }));
  } else {
    const key = Object.keys(STATIC_LABELS).find((p) => pathname === p || pathname.startsWith(p + "/"));
    if (key) crumbs.push({ label: t(STATIC_LABELS[key]) });
  }

  return (
    <nav aria-label={t("nav.breadcrumbs")} className="min-w-0 px-4 pt-3 text-xs md:px-6" data-print="hide">
      <ol className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
        <li>
          <AppLink href="/dashboard" className="rounded hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none khmer-safe">
            {t("nav.home")}
          </AppLink>
        </li>
        {crumbs.map((crumb, i) => (
          <Fragment key={i}>
            <li aria-hidden><ChevronRight className="size-3.5 opacity-60" /></li>
            <li
              aria-current={i === crumbs.length - 1 ? "page" : undefined}
              className={cn("khmer-safe", i === crumbs.length - 1 && "font-medium text-foreground")}
            >
              {crumb.href ? (
                <AppLink href={crumb.href} className="rounded hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
                  {crumb.label}
                </AppLink>
              ) : (
                crumb.label
              )}
            </li>
          </Fragment>
        ))}
      </ol>
    </nav>
  );
}

/** GMS-BMC Quick Create pill menu filtered by the signed-in user's permissions. */
function QuickCreateMenu() {
  const t = useTranslations("shell.quickCreate");
  const [open, setOpen] = useState(false);
  const canJournal = usePermission("gl.journal.create");
  const canAr = usePermission("ar.invoice.create");
  const canAp = usePermission("ap.invoice.create");
  const canExp = usePermission("exp.create");
  const canCash = usePermission("cb.cash.create");

  const actions = [
    canJournal && { href: "/accounting/journals/new", label: t("journal"), icon: BookOpen },
    canAr && { href: "/sales/invoices/new", label: t("customerInvoice"), icon: Receipt },
    canAp && { href: "/purchases/invoices/new", label: t("supplierInvoice"), icon: ShoppingCart },
    canExp && { href: "/expenses/new", label: t("expense"), icon: Wallet },
    canCash && { href: "/cash-bank/transactions/new", label: t("cashTx"), icon: Landmark },
  ].filter((x): x is { href: string; label: string; icon: typeof BookOpen } => Boolean(x));

  if (actions.length === 0) return null;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={cn(
            HEADER_PILL,
            "hidden cursor-pointer items-center gap-1.5 border-primary bg-primary px-3.5 text-xs font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none md:inline-flex",
          )}
        >
          <Plus className="size-3.5" aria-hidden />
          <span className="hidden xl:inline khmer-safe">{t("label")}</span>
          <ChevronDown className={cn("size-3 opacity-85 transition-transform duration-150", open && "rotate-180")} aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-60 overflow-hidden rounded-xl border border-border bg-popover p-0 text-popover-foreground shadow-xl">
        <div className="border-b border-border bg-muted/40 px-3.5 py-2 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase khmer-safe">
          {t("heading")}
        </div>
        <div className="space-y-0.5 p-1.5">
          {actions.map((a) => {
            const Icon = a.icon;
            return (
              <AppLink
                key={a.href}
                href={a.href}
                onClick={() => setOpen(false)}
                className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-xs font-medium text-foreground transition-colors hover:bg-accent"
              >
                <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-accent text-primary">
                  <Icon className="size-3.5" aria-hidden />
                </span>
                <span className="khmer-safe">{a.label}</span>
              </AppLink>
            );
          })}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** GMS-BMC Active USD to KHR Exchange Rate Pill in the header. */
function ExchangeRatePill() {
  const canFx = usePermission("fx.rate.view");
  const companyId = useUiStore((s) => s.companyId);
  const today = todayBusinessDate();
  const rateQuery = useQuery({
    queryKey: ["header-fx", companyId, today],
    queryFn: () => orgApi.rateOn("KHR", "USD", today),
    enabled: canFx && Boolean(companyId),
    retry: false,
    staleTime: 300_000,
  });

  const num = Number(rateQuery.data?.rate ?? 0);
  const khrPerUsd = num > 0 ? Math.round(num < 1 ? 1 / num : num) : null;
  if (!khrPerUsd) return null;

  return (
    <AppLink
      href="/accounting/fx-rates"
      className={cn(
        HEADER_PILL,
        "hidden items-center gap-1.5 border-success/25 bg-success-soft px-3 text-xs font-semibold whitespace-nowrap text-success transition-opacity hover:opacity-90 2xl:inline-flex",
      )}
    >
      <Coins className="size-3.5" aria-hidden />
      <span className="tabular-nums">$1 = ៛{khrPerUsd.toLocaleString("en-US")}</span>
    </AppLink>
  );
}

/** GMS-BMC Header: sidebar toggle, company/branch pills, centered search pill, quick create, FX rate, language, bell, user menu. */
export function Header() {
  const t = useTranslations();
  const collapsed = useUiStore((s) => s.sidebarCollapsed);
  const toggleSidebar = useUiStore((s) => s.toggleSidebar);
  const openNav = useUiStore((s) => s.setMobileNavOpen);

  return (
    <header
      className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-2 border-b border-border bg-background/92 px-3 backdrop-blur md:px-4"
      data-print="hide"
    >
      <button
        type="button"
        className="grid size-8 cursor-pointer place-items-center rounded-lg text-muted-foreground hover:bg-accent hover:text-foreground md:hidden"
        onClick={() => openNav(true)}
        aria-label={t("nav.openMenu")}
      >
        <Menu className="size-4" aria-hidden />
      </button>
      <button
        type="button"
        onClick={toggleSidebar}
        className="hidden size-8 cursor-pointer place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none md:grid"
        aria-label={collapsed ? t("nav.expand") : t("nav.collapse")}
      >
        <PanelLeft className="size-4" aria-hidden />
      </button>
      <div className="hidden h-4 w-px bg-border sm:block" aria-hidden />

      <CompanyBranchSwitcher className="hidden sm:flex" />
      {isMock && (
        <span className="hidden rounded-full border border-warning/30 bg-warning-soft px-2.5 py-0.5 text-[11px] font-medium text-warning 2xl:inline">
          {t("app.mockBadge")}
        </span>
      )}

      <div className="ml-auto flex items-center gap-1.5 sm:gap-2">
        <GlobalSearch />
        <QuickCreateMenu />
        <ExchangeRatePill />
        <LanguageSwitch />
        <NotificationsBell />
        <UserMenu />
      </div>
    </header>
  );
}
