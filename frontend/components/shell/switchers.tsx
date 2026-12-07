"use client";

import { Building, Building2, Check, ChevronDown, Languages } from "lucide-react";
import { useTranslations } from "next-intl";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useCurrentCompany, useSession } from "@/lib/auth/session";
import { locales, withLocale, type Locale } from "@/lib/i18n/config";
import { useAppLocale } from "@/lib/i18n/navigation";
import { useUiStore } from "@/lib/stores/ui";
import { cn } from "@/lib/utils";

/** Shared GMS-BMC header pill control style. */
export const HEADER_PILL =
  "h-9 rounded-full border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]";

/** Name in the active language. */
export function useLocalName() {
  const locale = useAppLocale();
  return <T extends { name: string; name_km?: string | null }>(item: T) =>
    locale === "km" && item.name_km ? item.name_km : item.name;
}

/** Company and GMS-BMC Branch Scope Popover selector in the header (SRS §14.1). */
export function CompanyBranchSwitcher({ className }: { className?: string }) {
  const t = useTranslations("shell");
  const locale = useAppLocale();
  const localName = useLocalName();
  const companies = useSession((s) => s.companies);
  const company = useCurrentCompany();
  const branchId = useUiStore((s) => s.branchId);
  const setCompany = useUiStore((s) => s.setCompany);
  const setBranch = useUiStore((s) => s.setBranch);
  const [branchOpen, setBranchOpen] = useState(false);

  if (!company) return null;
  const selectedBranch = company.branches.find((b) => b.id === branchId) ?? null;

  return (
    <div className={cn("flex min-w-0 items-center gap-2", className)}>
      {companies.length > 1 ? (
        <Select value={company.id} onValueChange={setCompany}>
          <SelectTrigger size="sm" aria-label={t("company")} className={cn(HEADER_PILL, "max-w-52 px-3 text-xs font-medium")}>
            <Building className="size-3.5 text-primary" aria-hidden />
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {companies.map((c) => (
              <SelectItem key={c.id} value={c.id}>{localName(c)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : (
        <div
          className={cn(HEADER_PILL, "hidden min-w-0 items-center gap-1.5 px-3 text-xs font-medium sm:inline-flex")}
          title={t("company")}
        >
          <Building className="size-3.5 shrink-0 text-primary" aria-hidden />
          <span className="max-w-44 truncate khmer-safe">{localName(company)}</span>
        </div>
      )}

      {/* GMS-BMC Branch Switcher Popover */}
      <Popover open={branchOpen} onOpenChange={setBranchOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-label={t("branch")}
            className={cn(
              HEADER_PILL,
              "inline-flex cursor-pointer items-center gap-1.5 px-3 text-xs font-medium transition-colors hover:border-primary/35 hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              selectedBranch && "border-primary/30 bg-accent/40 text-foreground",
            )}
          >
            <Building2 className={cn("size-3.5 shrink-0", selectedBranch ? "text-primary" : "text-muted-foreground")} aria-hidden />
            {selectedBranch ? (
              <>
                <span className="rounded-md bg-primary/12 px-1.5 py-0.5 font-mono text-[10px] font-bold text-primary">
                  {selectedBranch.code}
                </span>
                <span className="hidden max-w-28 truncate font-medium text-foreground khmer-safe xl:inline">
                  {localName(selectedBranch)}
                </span>
              </>
            ) : (
              <span className="max-w-32 truncate text-foreground khmer-safe">{t("allBranches")}</span>
            )}
            <ChevronDown className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform duration-150", branchOpen && "rotate-180 text-foreground")} aria-hidden />
          </button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-72 overflow-hidden rounded-xl border border-border bg-popover p-0 text-popover-foreground shadow-xl">
          <div className="flex items-center justify-between border-b border-border bg-muted/40 px-3.5 py-2.5">
            <div>
              <p className="text-xs font-semibold text-foreground khmer-safe">{t("branchScope.title")}</p>
              <p className="text-[11px] text-muted-foreground khmer-safe">{t("branchScope.subtitle")}</p>
            </div>
            <span className="rounded-full bg-card px-2 py-0.5 font-mono text-[10px] font-semibold text-muted-foreground ring-1 ring-border">
              {company.branches.length}
            </span>
          </div>
          <div className="max-h-72 space-y-0.5 overflow-y-auto p-1.5" role="listbox" aria-label={t("branch")}>
            <button
              type="button"
              role="option"
              aria-selected={!branchId}
              onClick={() => {
                setBranch(null);
                setBranchOpen(false);
              }}
              className={cn(
                "flex w-full cursor-pointer items-center justify-between gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                !branchId ? "bg-accent font-semibold text-accent-foreground" : "text-foreground hover:bg-muted/60",
              )}
            >
              <span className="flex min-w-0 items-center gap-2.5">
                <span className="grid size-7 shrink-0 place-items-center rounded-lg border border-border bg-card text-muted-foreground">
                  <Building2 className="size-3.5" aria-hidden />
                </span>
                <span className="min-w-0">
                  <span className="block truncate font-medium khmer-safe">{t("allBranches")}</span>
                  <span className="block truncate text-[11px] font-normal text-muted-foreground khmer-safe">
                    {t("branchScope.combined")}
                  </span>
                </span>
              </span>
              {!branchId && <Check className="size-4 shrink-0 text-primary" aria-hidden />}
            </button>

            <div className="my-1 h-px bg-border" />

            {company.branches.map((b) => {
              const active = branchId === b.id;
              return (
                <button
                  key={b.id}
                  type="button"
                  role="option"
                  aria-selected={active}
                  onClick={() => {
                    setBranch(b.id);
                    setBranchOpen(false);
                  }}
                  className={cn(
                    "flex w-full cursor-pointer items-center justify-between gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                    active ? "bg-accent font-semibold text-accent-foreground" : "text-foreground hover:bg-muted/60",
                  )}
                >
                  <span className="flex min-w-0 items-center gap-2.5">
                    <span
                      className={cn(
                        "grid h-7 min-w-11 shrink-0 place-items-center rounded-lg border px-1.5 font-mono text-[10px] font-bold",
                        active ? "border-primary/30 bg-primary text-primary-foreground" : "border-border bg-card text-foreground",
                      )}
                    >
                      {b.code}
                    </span>
                    <span className="min-w-0">
                      <span className="block truncate font-medium khmer-safe">{localName(b)}</span>
                      {b.name_km && locale !== "km" && (
                        <span className="block truncate text-[11px] font-normal text-muted-foreground khmer-safe">
                          {b.name_km}
                        </span>
                      )}
                    </span>
                  </span>
                  {active && <Check className="size-4 shrink-0 text-primary" aria-hidden />}
                </button>
              );
            })}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}

/** Language switch EN / ខ្មែរ in GMS-BMC pill style: swaps the locale prefix and keeps filters. */
export function LanguageSwitch({ variant = "ghost" }: { variant?: "ghost" | "outline" }) {
  const t = useTranslations("shell.language");
  const locale = useAppLocale();
  const pathname = usePathname();
  const search = useSearchParams();
  const router = useRouter();

  const change = (next: string) => {
    const qs = search.toString();
    router.replace(withLocale(pathname, next as Locale) + (qs ? `?${qs}` : ""));
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant={variant}
          size="sm"
          aria-label={t("label")}
          data-testid="language-switch"
          className={cn(HEADER_PILL, "gap-1.5 px-3 text-xs font-medium text-foreground hover:border-primary/35 hover:bg-accent/50")}
        >
          <Languages className="size-3.5 text-primary" aria-hidden />
          <span lang={locale} className="khmer-safe">{t(locale)}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="rounded-xl">
        <DropdownMenuRadioGroup value={locale} onValueChange={change}>
          {locales.map((code) => (
            <DropdownMenuRadioItem key={code} value={code} lang={code} data-testid={`language-${code}`} className="khmer-safe">
              {t(code)}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
