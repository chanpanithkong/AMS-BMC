"use client";

import { Bug, ChevronDown, KeyRound, LogOut, Maximize2, Minimize2, Moon, ShieldCheck, Sun, UserRound } from "lucide-react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem,
  DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuSub,
  DropdownMenuSubContent, DropdownMenuSubTrigger, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useSession } from "@/lib/auth/session";
import { isMock } from "@/lib/config";
import { DATE_FORMATS, type DateFormat } from "@/lib/format/dates";
import { useAppLocale, useAppRouter } from "@/lib/i18n/navigation";
import type { NegativeStyle } from "@/lib/money/format";
import { cn } from "@/lib/utils";
import { HEADER_PILL } from "./switchers";

const ACCENTS: Record<string, string> = {
  emerald: "oklch(0.43 0.1 168)",
  blue: "oklch(0.44 0.16 255)",
  violet: "oklch(0.44 0.18 295)",
  amber: "oklch(0.45 0.12 58)",
  rose: "oklch(0.45 0.17 12)",
  slate: "oklch(0.4 0.04 255)",
};

const TEXT_SIZES = [
  { id: "sm", labelKey: "sizeSm", px: 11 },
  { id: "md", labelKey: "sizeMd", px: 12.5 },
  { id: "lg", labelKey: "sizeLg", px: 14 },
  { id: "xl", labelKey: "sizeXl", px: 15.5 },
] as const;

function applyAppearance(kind: "accent" | "text", value: string) {
  const el = document.documentElement;
  if ((kind === "accent" && value === "emerald") || (kind === "text" && value === "md")) {
    el.removeAttribute(`data-${kind}`);
  } else {
    el.setAttribute(`data-${kind}`, value);
  }
  try {
    localStorage.setItem(`ams.${kind}`, value);
  } catch {
    // ignore
  }
}

/** GMS-BMC User Menu: avatar + online dot, inline Display Settings (Theme, 6 Accents, Text Size, Fullscreen), preferences & Sign Out. */
export function UserMenu() {
  const t = useTranslations();
  const locale = useAppLocale();
  const router = useAppRouter();
  const user = useSession((s) => s.user);
  const logout = useSession((s) => s.logout);
  const setPreferences = useSession((s) => s.setPreferences);
  const { theme, setTheme } = useTheme();
  const [open, setOpen] = useState(false);
  const [chaos, setChaos] = useState(false);
  const [accent, setAccent] = useState<string>(() => {
    if (typeof window === "undefined") return "emerald";
    try {
      return localStorage.getItem("ams.accent") ?? "emerald";
    } catch {
      return "emerald";
    }
  });
  const [textSize, setTextSize] = useState<string>(() => {
    if (typeof window === "undefined") return "md";
    try {
      return localStorage.getItem("ams.text") ?? "md";
    } catch {
      return "md";
    }
  });
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    const onFs = () => setFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  if (!user) return null;

  const name = locale === "km" && user.full_name_km ? user.full_name_km : user.full_name;
  const roleLabel = user.roles.map((role) => t(`roles.${role}`)).join(", ");
  const initials = user.full_name.split(" ").map((p) => p[0]).slice(0, 2).join("").toUpperCase();
  const currentTheme = theme === "dark" ? "dark" : "light";

  const toggleChaos = async (on: boolean) => {
    const { mockConfig } = await import("@/mocks/http");
    mockConfig.chaos = on;
    setChaos(on);
  };

  const seg = "flex rounded-lg border border-border bg-muted/40 p-0.5";
  const opt = (active: boolean) =>
    cn(
      "flex h-6 cursor-pointer items-center gap-1 rounded-md px-2 text-xs font-medium transition-colors",
      active ? "bg-card text-foreground shadow-xs ring-1 ring-border" : "text-muted-foreground hover:text-foreground",
    );

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={t("shell.userMenu.open")}
          data-testid="user-menu"
          className={cn(
            HEADER_PILL,
            "flex shrink-0 cursor-pointer items-center gap-2 pl-1 pr-1 transition-colors hover:border-primary/35 hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none xl:pr-3",
            open && "border-primary/40 bg-accent/60",
          )}
        >
          <span className="relative grid size-7 shrink-0 place-items-center rounded-full bg-gradient-to-br from-primary to-primary/70 text-[11px] font-semibold text-primary-foreground" aria-hidden>
            {initials}
            <span className="absolute -right-0.5 -bottom-0.5 size-2 rounded-full bg-success ring-2 ring-card" />
          </span>
          <span className="hidden max-w-36 min-w-0 text-left leading-tight xl:block">
            <span className="block truncate text-xs font-semibold text-foreground khmer-safe">{name}</span>
            <span className="block truncate text-[10.5px] text-muted-foreground khmer-safe">{roleLabel}</span>
          </span>
          <ChevronDown className={cn("hidden size-3.5 text-muted-foreground transition-transform duration-150 xl:block", open && "rotate-180 text-foreground")} aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72 overflow-hidden rounded-xl border border-border bg-popover p-0 text-popover-foreground shadow-xl">
        {/* GMS-BMC Gradient Identity Header */}
        <div className="flex items-center gap-3 bg-gradient-to-br from-primary/12 via-primary/5 to-transparent px-3.5 py-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-full bg-gradient-to-br from-primary to-primary/70 text-xs font-semibold text-primary-foreground" aria-hidden>
            {initials}
          </span>
          <div className="min-w-0 leading-tight">
            <p className="truncate text-sm font-semibold text-foreground khmer-safe">{name}</p>
            <p className="truncate text-xs text-muted-foreground">{user.email}</p>
            <p className="mt-0.5 truncate text-[11px] font-medium text-primary khmer-safe" data-testid="user-role">
              {roleLabel}
            </p>
          </div>
        </div>
        <DropdownMenuSeparator className="my-0" />

        {/* GMS-BMC Inline Display Preferences */}
        <div className="space-y-2 px-3.5 py-2.5">
          <p className="text-[10.5px] font-semibold tracking-wider text-muted-foreground uppercase khmer-safe">
            {t("shell.userMenu.display")}
          </p>
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground khmer-safe">{t("shell.userMenu.theme")}</span>
            <div className={seg} role="group" aria-label={t("shell.userMenu.theme")}>
              <button
                type="button"
                aria-pressed={currentTheme === "light"}
                onClick={() => setTheme("light")}
                className={opt(currentTheme === "light")}
              >
                <Sun className="size-3.5" aria-hidden />
                <span className="khmer-safe">{t("shell.userMenu.light")}</span>
              </button>
              <button
                type="button"
                aria-pressed={currentTheme === "dark"}
                onClick={() => setTheme("dark")}
                className={opt(currentTheme === "dark")}
              >
                <Moon className="size-3.5" aria-hidden />
                <span className="khmer-safe">{t("shell.userMenu.dark")}</span>
              </button>
            </div>
          </div>

          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground khmer-safe">{t("shell.userMenu.accent")}</span>
            <div className="flex gap-1.5" role="group" aria-label={t("shell.userMenu.accent")}>
              {Object.entries(ACCENTS).map(([key, color]) => (
                <button
                  key={key}
                  type="button"
                  aria-label={`${key} accent`}
                  aria-pressed={accent === key}
                  onClick={() => {
                    applyAppearance("accent", key);
                    setAccent(key);
                  }}
                  className={cn(
                    "size-4 cursor-pointer rounded-full ring-offset-2 ring-offset-popover transition-shadow",
                    accent === key && "ring-2 ring-foreground/65",
                  )}
                  style={{ background: color }}
                />
              ))}
            </div>
          </div>

          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground khmer-safe">{t("shell.userMenu.textSize")}</span>
            <div className={seg} role="group" aria-label={t("shell.userMenu.textSize")}>
              {TEXT_SIZES.map((sz) => (
                <button
                  key={sz.id}
                  type="button"
                  aria-label={t(`shell.userMenu.${sz.labelKey}`)}
                  aria-pressed={textSize === sz.id}
                  onClick={() => {
                    applyAppearance("text", sz.id);
                    setTextSize(sz.id);
                  }}
                  className={opt(textSize === sz.id)}
                >
                  <span style={{ fontSize: sz.px }}>A</span>
                </button>
              ))}
            </div>
          </div>

          {typeof document !== "undefined" && document.fullscreenEnabled && (
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground khmer-safe">{t("shell.userMenu.fullscreen")}</span>
              <button
                type="button"
                className={cn(opt(fullscreen), "border border-border")}
                onClick={() =>
                  void (fullscreen ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => undefined)
                }
              >
                {fullscreen ? <Minimize2 className="size-3.5" aria-hidden /> : <Maximize2 className="size-3.5" aria-hidden />}
                <span className="khmer-safe">
                  {fullscreen ? t("shell.userMenu.exitFullscreen") : t("shell.userMenu.enterFullscreen")}
                </span>
              </button>
            </div>
          )}
        </div>
        <DropdownMenuSeparator className="my-0" />

        <div className="p-1.5">
          <DropdownMenuGroup>
            <DropdownMenuItem onSelect={() => router.push("/profile")} className="rounded-lg khmer-safe">
              <UserRound className="text-primary" aria-hidden />
              {t("shell.userMenu.profile")}
            </DropdownMenuItem>
            <DropdownMenuSub>
              <DropdownMenuSubTrigger className="rounded-lg khmer-safe">{t("shell.userMenu.numberFormat")}</DropdownMenuSubTrigger>
              <DropdownMenuSubContent className="rounded-xl">
                <DropdownMenuRadioGroup
                  value={user.negative_style}
                  onValueChange={(v) => setPreferences({ negative_style: v as NegativeStyle })}
                >
                  <DropdownMenuRadioItem value="brackets">{t("shell.userMenu.negativeBrackets")}</DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="minus">{t("shell.userMenu.negativeMinus")}</DropdownMenuRadioItem>
                </DropdownMenuRadioGroup>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
            <DropdownMenuSub>
              <DropdownMenuSubTrigger className="rounded-lg khmer-safe">{t("shell.userMenu.dateFormat")}</DropdownMenuSubTrigger>
              <DropdownMenuSubContent className="rounded-xl">
                <DropdownMenuRadioGroup
                  value={user.date_format}
                  onValueChange={(v) => setPreferences({ date_format: v as DateFormat })}
                >
                  {DATE_FORMATS.map((format) => (
                    <DropdownMenuRadioItem key={format} value={format}>{format}</DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
            <DropdownMenuItem onSelect={() => router.push("/profile/password")} className="rounded-lg khmer-safe">
              <KeyRound className="text-primary" aria-hidden />
              {t("shell.userMenu.changePassword")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => router.push("/profile/mfa")} className="rounded-lg khmer-safe">
              <ShieldCheck className="text-primary" aria-hidden />
              {t("shell.userMenu.mfa")}
            </DropdownMenuItem>
            {isMock && (
              <DropdownMenuCheckboxItem checked={chaos} onCheckedChange={toggleChaos} onSelect={(e) => e.preventDefault()} className="rounded-lg khmer-safe">
                <Bug aria-hidden />
                {t("shell.userMenu.chaos")}
              </DropdownMenuCheckboxItem>
            )}
          </DropdownMenuGroup>
        </div>
        <DropdownMenuSeparator className="my-0" />
        <div className="p-1.5">
          <DropdownMenuItem
            onSelect={() => logout()}
            data-testid="sign-out"
            className="rounded-lg text-danger focus:bg-danger-soft focus:text-danger khmer-safe"
          >
            <LogOut className="text-danger" aria-hidden />
            {t("shell.userMenu.signOut")}
          </DropdownMenuItem>
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
