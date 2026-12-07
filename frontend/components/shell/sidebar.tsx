"use client";

import {
  BarChart3, BookOpen, Boxes, Building2, CheckSquare, ChevronDown, Landmark, LayoutDashboard,
  Percent, Receipt, ScrollText, Settings, ShoppingCart, Target, Users, Wallet, type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useCurrentCompany, useSession } from "@/lib/auth/session";
import { AppLink, useAppLocale, useBarePathname } from "@/lib/i18n/navigation";
import { useAccessContext } from "@/lib/rbac/can";
import { visibleMenu, type VisibleGroup } from "@/lib/rbac/menu";
import { useUiStore } from "@/lib/stores/ui";
import { cn } from "@/lib/utils";
import { useLocalName } from "./switchers";

const ICONS: Record<string, LucideIcon> = {
  LayoutDashboard, BookOpen, Receipt, ShoppingCart, Landmark, Wallet, Building2, Boxes, Target, BarChart3, Percent,
  CheckSquare, ScrollText, Users, Settings,
};

const isActive = (pathname: string, path: string) => pathname === path || pathname.startsWith(path + "/");

function NavGroup({ group, collapsed, pathname, onNavigate }: {
  group: VisibleGroup;
  collapsed: boolean;
  pathname: string;
  onNavigate?: () => void;
}) {
  const t = useTranslations();
  const Icon = ICONS[group.icon] ?? LayoutDashboard;
  const active = group.items.some((entry) => isActive(pathname, entry.path));
  const [open, setOpen] = useState(active);
  const single = group.items.length === 1;
  const label = t(group.labelKey);
  const rowClass = cn(
    "group relative flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm outline-none transition-colors khmer-safe",
    "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-ring",
    active && !single && "font-semibold text-foreground",
    collapsed && "justify-center px-0",
  );

  // Collapsed sidebar: icons only, with the label in a tooltip (SRS §14.1).
  if (collapsed || single) {
    const link = (
      <AppLink
        href={group.items[0].path}
        onClick={onNavigate}
        aria-label={collapsed ? label : undefined}
        aria-current={single && active ? "page" : undefined}
        className={cn(
          rowClass,
          active && "bg-card font-medium text-foreground shadow-[0_1px_2px_0_rgb(0_0_0/0.06)] ring-1 ring-sidebar-border hover:bg-card",
        )}
      >
        <Icon className={cn("size-[17px] shrink-0 text-muted-foreground group-hover:text-sidebar-accent-foreground", active && "text-primary")} aria-hidden />
        {!collapsed && <span className="flex-1 truncate">{label}</span>}
      </AppLink>
    );
    if (!collapsed) return <li>{link}</li>;
    return (
      <li>
        <Tooltip>
          <TooltipTrigger asChild>{link}</TooltipTrigger>
          <TooltipContent side="right">{label}</TooltipContent>
        </Tooltip>
      </li>
    );
  }

  return (
    <li>
      <button type="button" className={rowClass} aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <Icon className={cn("size-[17px] shrink-0 text-muted-foreground group-hover:text-sidebar-accent-foreground", active && "text-primary")} aria-hidden />
        <span className="flex-1 truncate text-left">{label}</span>
        <ChevronDown className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform duration-150", open && "rotate-180")} aria-hidden />
      </button>
      {open && (
        <ul className="mt-1 ml-3.5 space-y-0.5 border-l border-sidebar-border pl-2.5">
          {group.items.map((entry) => {
            const current = isActive(pathname, entry.path) &&
              !group.items.some((o) => o !== entry && o.path.length > entry.path.length && isActive(pathname, o.path));
            return (
              <li key={entry.id}>
                <AppLink
                  href={entry.path}
                  onClick={onNavigate}
                  aria-current={current ? "page" : undefined}
                  className={cn(
                    "block truncate rounded-lg px-2.5 py-1.5 text-[13px] text-muted-foreground outline-none transition-colors khmer-safe",
                    "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-ring",
                    current && "bg-card font-medium text-foreground shadow-[0_1px_2px_0_rgb(0_0_0/0.06)] ring-1 ring-sidebar-border hover:bg-card",
                  )}
                >
                  {t(entry.labelKey)}
                </AppLink>
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
}

function NavList({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const t = useTranslations("nav");
  const pathname = useBarePathname();
  const access = useAccessContext();
  const roleKey = access.roles.join(",");
  const permissionKey = access.permissions.join(",");
  // eslint-disable-next-line react-hooks/exhaustive-deps -- access is rebuilt each render; keys track its content
  const groups = useMemo(() => visibleMenu(access), [roleKey, permissionKey]);
  return (
    <nav aria-label={t("mainNavigation")} className="scrollbar-thin flex-1 overflow-y-auto px-2.5 py-2.5">
      <ul className="space-y-1">
        {groups.map((group) => (
          <NavGroup key={group.id} group={group} collapsed={collapsed} pathname={pathname} onNavigate={onNavigate} />
        ))}
      </ul>
    </nav>
  );
}

function Brand({ collapsed }: { collapsed: boolean }) {
  const t = useTranslations("app");
  return (
    <div className={cn("flex h-16 shrink-0 items-center border-b border-sidebar-border px-3", collapsed && "justify-center px-0")}>
      <AppLink href="/dashboard" className="flex min-w-0 items-center gap-3 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring">
        <span className="relative grid size-9 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-primary to-primary/75 text-primary-foreground shadow-sm ring-1 ring-primary/20" aria-hidden>
          <Landmark className="size-4" />
          <span className="absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full border-2 border-sidebar bg-gold" />
        </span>
        {!collapsed && (
          <div className="min-w-0 leading-tight">
            <p className="truncate text-[15px] font-semibold tracking-tight text-foreground">{t("shortName")}-BMC</p>
            <p className="truncate text-[11px] text-muted-foreground khmer-safe">{t("name")}</p>
          </div>
        )}
      </AppLink>
    </div>
  );
}

/** GMS-BMC Bottom Identity Card showing active user, role pill, and active branch/company code. */
function SidebarIdentityCard() {
  const t = useTranslations();
  const locale = useAppLocale();
  const localName = useLocalName();
  const user = useSession((s) => s.user);
  const company = useCurrentCompany();
  const branchId = useUiStore((s) => s.branchId);
  if (!user || !company) return null;

  const branch = company.branches.find((b) => b.id === branchId);
  const displayName = locale === "km" && user.full_name_km ? user.full_name_km : user.full_name;
  const primaryRole = user.roles[0] ? t(`roles.${user.roles[0]}`) : "";

  return (
    <div className="p-2.5 pt-1">
      <div className="rounded-xl border border-sidebar-border bg-background/80 px-3 py-2.5 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
        <div className="flex min-w-0 items-center gap-2">
          <span className="min-w-0 truncate text-xs font-semibold text-foreground khmer-safe">{displayName}</span>
          {primaryRole && (
            <span className="ml-auto max-w-28 shrink-0 truncate rounded-md bg-sidebar-accent px-1.5 py-0.5 text-[10px] font-medium text-sidebar-accent-foreground khmer-safe">
              {primaryRole}
            </span>
          )}
        </div>
        <div className="mt-2 flex items-baseline gap-2 border-t border-sidebar-border pt-1.5 text-[11px]">
          <span className="min-w-0 flex-1 truncate text-muted-foreground khmer-safe">
            {branch ? localName(branch) : t("shell.allBranches")}
          </span>
          <span className="shrink-0 font-mono text-[10.5px] font-medium text-muted-foreground">
            {branch ? branch.code : company.code}
          </span>
        </div>
      </div>
    </div>
  );
}

/** Collapsible GMS-BMC left sidebar for desktop and tablet; Sheet drawer on phones. */
export function Sidebar() {
  const t = useTranslations("nav");
  const collapsed = useUiStore((s) => s.sidebarCollapsed);
  const mobileOpen = useUiStore((s) => s.mobileNavOpen);
  const setMobileOpen = useUiStore((s) => s.setMobileNavOpen);

  return (
    <>
      <aside
        data-print="hide"
        data-slot="sidebar"
        className={cn(
          "sticky top-0 hidden h-dvh shrink-0 flex-col bg-sidebar text-sidebar-foreground transition-[width] duration-200 md:flex",
          collapsed ? "w-[4rem]" : "w-[16.75rem]",
        )}
      >
        <Brand collapsed={collapsed} />
        <NavList collapsed={collapsed} />
        {!collapsed && <SidebarIdentityCard />}
      </aside>

      <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
        <SheetContent side="left" className="w-72 gap-0 bg-sidebar p-0 text-sidebar-foreground">
          <SheetHeader className="sr-only">
            <SheetTitle>{t("mainNavigation")}</SheetTitle>
            <SheetDescription>{t("mainNavigation")}</SheetDescription>
          </SheetHeader>
          <Brand collapsed={false} />
          <NavList collapsed={false} onNavigate={() => setMobileOpen(false)} />
          <SidebarIdentityCard />
        </SheetContent>
      </Sheet>
    </>
  );
}
