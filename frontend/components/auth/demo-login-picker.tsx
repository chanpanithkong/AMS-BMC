"use client";

import { useTranslations } from "next-intl";
import { isMock } from "@/lib/config";
import { useAppLocale } from "@/lib/i18n/navigation";

interface DemoUser {
  role: string;
  username: string;
  full_name: string;
  full_name_km: string;
  mfa: boolean;
}

const DEMO_PASSWORD = "Demo@1234";

const STAFF_ACCOUNTS: DemoUser[] = [
  { role: "SYSADMIN", username: "sysadmin", full_name: "Sok Dara", full_name_km: "សុខ ដារ៉ា", mfa: true },
  { role: "OWNER", username: "owner", full_name: "Chan Sopheap", full_name_km: "ចាន់ សុភាព", mfa: true },
  { role: "FINMGR", username: "finmgr", full_name: "Keo Vannak", full_name_km: "កែវ វណ្ណៈ", mfa: true },
  { role: "ACCT", username: "acct", full_name: "Ly Sreymom", full_name_km: "លី ស្រីមុំ", mfa: false },
  { role: "APO", username: "apo", full_name: "Heng Pisey", full_name_km: "ហេង ពិសី", mfa: false },
  { role: "ARO", username: "aro", full_name: "Chea Sokha", full_name_km: "ជា សុខា", mfa: false },
  { role: "CASHIER", username: "cashier", full_name: "Nhem Bopha", full_name_km: "ញ៉ែម បុប្ផា", mfa: false },
  { role: "AUDITOR", username: "auditor", full_name: "Tep Rithy", full_name_km: "ទេព រិទ្ធី", mfa: false },
  { role: "DEPTMGR", username: "deptmgr", full_name: "Pich Samnang", full_name_km: "ពេជ្រ សំណាង", mfa: false },
  { role: "READONLY", username: "readonly", full_name: "Ouk Chenda", full_name_km: "អ៊ុក ចិន្តា", mfa: false },
];

/** GMS-BMC "Sign in as…" Quick Staff Credentials picker (available in both demo and seeded environments). */
export function DemoLoginPicker({ onPick, disabled }: { onPick: (username: string, password: string) => void; disabled?: boolean }) {
  const t = useTranslations();
  const locale = useAppLocale();

  return (
    <section className="rounded-xl border border-border bg-card p-4 shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]" aria-labelledby="demo-title">
      <h2 id="demo-title" className="text-xs font-semibold tracking-wider text-muted-foreground uppercase khmer-safe">
        {t("auth.demo.title")}
      </h2>
      {isMock && <p className="mt-0.5 mb-3 text-xs text-muted-foreground khmer-safe">{t("auth.demo.hint")}</p>}
      <ul className="mt-2 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
        {STAFF_ACCOUNTS.map((user) => (
          <li key={user.username}>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onPick(user.username, DEMO_PASSWORD)}
              data-testid={`demo-${user.username}`}
              className="flex w-full cursor-pointer flex-col rounded-lg border border-border bg-background/60 px-2.5 py-2 text-left outline-none transition-colors hover:border-primary/40 hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            >
              <span className="flex items-center gap-1.5 text-xs font-semibold text-foreground khmer-safe">
                <span className="truncate">{t(`roles.${user.role}`)}</span>
                {user.mfa && (
                  <span className="shrink-0 rounded-full border border-primary/25 bg-accent px-1.5 py-px text-[9.5px] font-semibold text-primary">
                    {t("auth.demo.mfaTag")}
                  </span>
                )}
              </span>
              <span className="mt-0.5 truncate text-[11px] text-muted-foreground khmer-safe">
                {locale === "km" ? user.full_name_km : user.full_name} · {user.username}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
