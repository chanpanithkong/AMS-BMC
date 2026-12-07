"use client";

import { useTranslations } from "next-intl";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { useDescribeError } from "@/lib/i18n/use-error-message";
import { cn } from "@/lib/utils";

interface FormFieldProps {
  id: string;
  label: string;
  /** Message shown under the control and linked to it with aria-describedby (WCAG 2.2 AA). */
  error?: string;
  hint?: string;
  required?: boolean;
  className?: string;
  children: ReactNode;
}

/** Label, control, hint and error. Give the control `id` and `aria-describedby={describedBy(id, error, hint)}`. */
export function FormField({ id, label, error, hint, required, className, children }: FormFieldProps) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <label htmlFor={id} className="text-sm font-medium text-foreground khmer-safe">
        {label}
        {required && <span className="text-destructive" aria-hidden> *</span>}
      </label>
      {children}
      {hint && !error && <p id={`${id}-hint`} className="text-xs text-muted-foreground khmer-safe">{hint}</p>}
      {error && <p id={`${id}-error`} className="text-xs text-destructive khmer-safe" role="alert">{error}</p>}
    </div>
  );
}

export const describedBy = (id: string, error?: string, hint?: string) =>
  error ? `${id}-error` : hint ? `${id}-hint` : undefined;

const SELECT_CHEVRON =
  "bg-[url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E\")] bg-[position:right_0.55rem_center] bg-no-repeat";

/** GMS-BMC styled select control with custom chevron, card surface, and full keyboard accessibility. */
export function NativeSelect({ className, children, ...props }: React.ComponentProps<"select">) {
  return (
    <select
      {...props}
      className={cn(
        "h-8.5 w-full min-w-0 appearance-none rounded-lg border border-input bg-card pr-7 pl-2.5 text-sm text-foreground shadow-[0_1px_2px_0_rgb(0_0_0/0.04)] outline-none transition-colors khmer-safe",
        SELECT_CHEVRON,
        "hover:border-primary/40 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/30 disabled:opacity-50",
        "aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive/20",
        className,
      )}
    >
      {children}
    </select>
  );
}

/** Toast an API error with its localised message and correlation ID. */
export function useErrorToast() {
  const t = useTranslations();
  const describe = useDescribeError();
  return (error: unknown) => {
    const { message, reference } = describe(error);
    toast.error(message, { description: reference ? t("errors.reference", { id: reference }) : undefined });
  };
}
