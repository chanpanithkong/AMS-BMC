"use client";

import { BarChart3, Calculator, Landmark, Receipt, ShieldCheck } from "lucide-react";
import { useTranslations } from "next-intl";
import type { ReactNode } from "react";
import { LanguageSwitch } from "@/components/shell/switchers";
import { isMock } from "@/lib/config";

/** GMS-BMC 2-column split-screen layout for sign-in and password pages, with language switch (SCR-01). */
export function AuthLayout({ children }: { children: ReactNode }) {
  const tApp = useTranslations("app");
  const tHero = useTranslations("auth.hero");

  const features = [
    { icon: Calculator, title: tHero("f1Title"), text: tHero("f1Text") },
    { icon: Receipt, title: tHero("f2Title"), text: tHero("f2Text") },
    { icon: ShieldCheck, title: tHero("f3Title"), text: tHero("f3Text") },
    { icon: BarChart3, title: tHero("f4Title"), text: tHero("f4Text") },
  ];

  return (
    <div className="grid min-h-dvh bg-background lg:grid-cols-[1.08fr_1fr]">
      {/* Left GMS-BMC Emerald & Gold Hero Panel */}
      <aside className="relative hidden overflow-hidden bg-[linear-gradient(150deg,oklch(0.29_0.06_175),oklch(0.21_0.045_195))] p-12 text-white lg:flex lg:flex-col">
        <div aria-hidden className="absolute -top-24 -left-24 size-96 rounded-full bg-[oklch(0.6_0.12_165)] opacity-25 blur-3xl" />
        <div aria-hidden className="absolute -right-20 bottom-0 size-80 rounded-full bg-[oklch(0.75_0.13_80)] opacity-20 blur-3xl" />
        <div aria-hidden className="absolute inset-0 bg-[radial-gradient(circle_at_1px_1px,rgb(255_255_255/0.06)_1px,transparent_0)] [background-size:22px_22px]" />

        <div className="relative flex items-center gap-3">
          <span className="relative grid size-10 place-items-center rounded-xl bg-white/12 ring-1 ring-white/20 backdrop-blur" aria-hidden>
            <Landmark className="size-5" />
            <span className="absolute -right-0.5 -bottom-0.5 size-3 rounded-full border-2 border-[oklch(0.27_0.055_180)] bg-[oklch(0.78_0.13_80)]" />
          </span>
          <div>
            <p className="font-semibold tracking-tight">{tApp("shortName")}-BMC</p>
            <p className="text-xs text-white/80 khmer-safe">{tApp("name")}</p>
          </div>
        </div>

        <div className="relative mt-auto max-w-lg">
          <h2 className="text-3xl leading-tight font-semibold tracking-tight text-white khmer-safe">
            {tHero("headline")}
          </h2>
          <ul className="mt-8 grid gap-5">
            {features.map((f) => {
              const Icon = f.icon;
              return (
                <li key={f.title} className="flex gap-3">
                  <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/12 ring-1 ring-white/20" aria-hidden>
                    <Icon className="size-4 text-white" />
                  </span>
                  <span>
                    <span className="block text-sm font-semibold text-white khmer-safe">{f.title}</span>
                    <span className="block text-sm text-white/80 khmer-safe">{f.text}</span>
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
        <p className="relative mt-12 text-xs text-white/75 khmer-safe">
          {tHero("footer")}
        </p>
      </aside>

      {/* Right Sign-In Column */}
      <div className="flex min-h-dvh flex-col">
        <header className="flex items-center justify-between px-6 py-4">
          <div className="flex items-center gap-2.5">
            <span className="relative grid size-8 place-items-center rounded-xl bg-gradient-to-br from-primary to-primary/75 text-primary-foreground shadow-xs ring-1 ring-primary/20 lg:hidden" aria-hidden>
              <Landmark className="size-4" />
              <span className="absolute -right-0.5 -bottom-0.5 size-2 rounded-full border border-background bg-gold" />
            </span>
            <span className="text-sm font-semibold khmer-safe">{tApp("name")}</span>
            {isMock && (
              <span className="rounded-full border border-warning/30 bg-warning-soft px-2.5 py-0.5 text-xs font-medium text-warning">
                {tApp("mockBadge")}
              </span>
            )}
          </div>
          <LanguageSwitch variant="outline" />
        </header>

        <main className="flex flex-1 items-start justify-center px-6 py-6 sm:items-center sm:px-10">
          <div className="w-full max-w-md space-y-4">
            {children}
            <p className="border-t border-border pt-4 text-center text-xs text-muted-foreground khmer-safe">
              {tHero("auditNotice")}
            </p>
          </div>
        </main>
      </div>
    </div>
  );
}

export function AuthCard({ title, subtitle, children }: { title: string; subtitle?: string; children: ReactNode }) {
  return (
    <div className="rounded-xl border border-border bg-card p-6 shadow-[0_1px_3px_0_rgb(0_0_0/0.05)]">
      <div className="mb-5 space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight text-foreground khmer-safe">{title}</h1>
        {subtitle && <p className="text-sm text-muted-foreground khmer-safe">{subtitle}</p>}
      </div>
      {children}
    </div>
  );
}

/** Label + control + error text, wired with aria-describedby (WCAG 2.2 AA, prompt §5). */
export function Field({ id, label, error, children }: { id: string; label: string; error?: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="text-sm font-medium khmer-safe">
        {label}
      </label>
      {children}
      {error && (
        <p id={`${id}-error`} className="text-sm text-destructive khmer-safe" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export const describedBy = (id: string, error?: string) => (error ? `${id}-error` : undefined);
