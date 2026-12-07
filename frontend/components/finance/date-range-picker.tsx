"use client";

import { CalendarDays, ChevronLeft, ChevronRight, Lock } from "lucide-react";
import { useTranslations } from "next-intl";
import { useMemo, useState, type ComponentProps } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useFiscalYears, useFormatters } from "@/lib/api/hooks";
import { formatDate, parseDate, todayBusinessDate } from "@/lib/format/dates";
import { useAppLocale } from "@/lib/i18n/navigation";
import { cn } from "@/lib/utils";

interface DateInputProps extends Omit<ComponentProps<typeof Input>, "value" | "onChange" | "type"> {
  /** "YYYY-MM-DD", or "" when empty. */
  value: string;
  onValueChange: (iso: string) => void;
}

const WEEKDAYS_EN = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
const WEEKDAYS_KM = ["ច", "អ", "ព", "ព្រ", "សុ", "ស", "អា"];

function parseIsoParts(iso: string): { year: number; month: number; day: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]) - 1;
  const day = Number(m[3]);
  if (month < 0 || month > 11 || day < 1 || day > 31) return null;
  return { year, month, day };
}

function toIsoDate(year: number, month: number, day: number): string {
  const d = new Date(Date.UTC(year, month, day));
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${dd}`;
}

function buildCalendarDays(year: number, month: number): { iso: string; day: number; inMonth: boolean }[] {
  const firstDow = new Date(Date.UTC(year, month, 1)).getUTCDay(); // 0 = Sun .. 6 = Sat
  const lead = (firstDow + 6) % 7; // Monday = 0
  const cells: { iso: string; day: number; inMonth: boolean }[] = [];
  for (let i = -lead; i < 42 - lead; i++) {
    const d = new Date(Date.UTC(year, month, 1 + i));
    cells.push({
      iso: toIsoDate(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()),
      day: d.getUTCDate(),
      inMonth: d.getUTCMonth() === month && d.getUTCFullYear() === year,
    });
  }
  return cells;
}

/**
 * Date entry in the user's date format (default DD/MM/YYYY, SRS NFR-LOC-004)
 * paired with an interactive GMS-BMC Calendar DatePicker popover.
 */
export function DateInput({ value, onValueChange, className, disabled, ...props }: DateInputProps) {
  const t = useTranslations("finance.dateRange");
  const locale = useAppLocale();
  const { dateFormat } = useFormatters();
  const today = todayBusinessDate();
  const [draft, setDraft] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"days" | "months">("days");

  const anchor = parseIsoParts(value) ?? parseIsoParts(today) ?? { year: 2027, month: 0, day: 1 };
  const [viewYear, setViewYear] = useState(anchor.year);
  const [viewMonth, setViewMonth] = useState(anchor.month);

  const monthNames = useMemo(() => {
    const fmt = new Intl.DateTimeFormat(locale === "km" ? "km-KH" : "en-US", { month: "short", timeZone: "UTC" });
    return Array.from({ length: 12 }, (_, m) => fmt.format(new Date(Date.UTC(2027, m, 1))));
  }, [locale]);

  const monthTitle = useMemo(() => {
    const fmt = new Intl.DateTimeFormat(locale === "km" ? "km-KH" : "en-US", {
      month: "long",
      year: "numeric",
      timeZone: "UTC",
    });
    return fmt.format(new Date(Date.UTC(viewYear, viewMonth, 1)));
  }, [locale, viewMonth, viewYear]);

  const days = useMemo(() => buildCalendarDays(viewYear, viewMonth), [viewYear, viewMonth]);
  const weekdays = locale === "km" ? WEEKDAYS_KM : WEEKDAYS_EN;

  const handleOpenChange = (next: boolean) => {
    if (disabled && next) return;
    if (next) {
      const target = parseIsoParts(value) ?? parseIsoParts(today) ?? { year: 2027, month: 0, day: 1 };
      setViewYear(target.year);
      setViewMonth(target.month);
      setMode("days");
    }
    setOpen(next);
  };

  const stepMonth = (delta: number) => {
    const d = new Date(Date.UTC(viewYear, viewMonth + delta, 1));
    setViewYear(d.getUTCFullYear());
    setViewMonth(d.getUTCMonth());
  };

  const pickIso = (iso: string) => {
    setInvalid(false);
    setDraft(null);
    onValueChange(iso);
    setOpen(false);
  };

  const hasAutoWidth = typeof className === "string" && /\bw-(auto|fit|\d+|\[)/.test(className);

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <div className={cn("relative flex items-center", hasAutoWidth ? "inline-flex" : "w-full", className)}>
        <Input
          {...props}
          disabled={disabled}
          type="text"
          inputMode="numeric"
          placeholder={dateFormat}
          value={draft ?? formatDate(value, dateFormat)}
          aria-invalid={invalid || props["aria-invalid"] || undefined}
          className="w-full pr-8.5 tabular-nums"
          onFocus={() => setDraft(formatDate(value, dateFormat))}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.altKey && e.key === "ArrowDown") {
              e.preventDefault();
              handleOpenChange(true);
            }
            props.onKeyDown?.(e);
          }}
          onBlur={(e) => {
            const text = draft ?? "";
            if (text.trim() === "") {
              setInvalid(false);
              onValueChange("");
              setDraft(null);
            } else {
              const iso = parseDate(text, dateFormat);
              setInvalid(iso === null);
              if (iso) {
                onValueChange(iso);
                setDraft(null);
              }
            }
            props.onBlur?.(e);
          }}
        />
        <PopoverTrigger asChild>
          <button
            type="button"
            disabled={disabled}
            aria-label={t("openCalendar")}
            onClick={(e) => {
              if (disabled || e.currentTarget.matches(":disabled")) {
                e.preventDefault();
              }
            }}
            className="absolute right-1 grid size-6.5 cursor-pointer place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-primary focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:pointer-events-none disabled:opacity-40"
          >
            <CalendarDays className="size-3.5" aria-hidden />
          </button>
        </PopoverTrigger>
      </div>
      <PopoverContent
        align="start"
        className="w-72 rounded-xl border border-border bg-popover p-3 text-popover-foreground shadow-xl ring-1 ring-foreground/8"
      >
        <div className="flex items-center justify-between gap-1 pb-2">
          <button
            type="button"
            aria-label={t("previousMonth")}
            onClick={() => (mode === "days" ? stepMonth(-1) : setViewYear((y) => y - 1))}
            className="grid size-7 cursor-pointer place-items-center rounded-lg border border-border bg-card text-foreground shadow-2xs transition-colors hover:border-primary/40 hover:bg-accent"
          >
            <ChevronLeft className="size-3.5" aria-hidden />
          </button>
          <button
            type="button"
            onClick={() => setMode((m) => (m === "days" ? "months" : "days"))}
            className="cursor-pointer rounded-lg px-2.5 py-1 text-xs font-semibold text-foreground transition-colors hover:bg-accent hover:text-primary khmer-safe"
          >
            {mode === "days" ? monthTitle : viewYear}
          </button>
          <button
            type="button"
            aria-label={t("nextMonth")}
            onClick={() => (mode === "days" ? stepMonth(1) : setViewYear((y) => y + 1))}
            className="grid size-7 cursor-pointer place-items-center rounded-lg border border-border bg-card text-foreground shadow-2xs transition-colors hover:border-primary/40 hover:bg-accent"
          >
            <ChevronRight className="size-3.5" aria-hidden />
          </button>
        </div>

        {mode === "months" ? (
          <div className="grid grid-cols-3 gap-1.5 py-1">
            {monthNames.map((mName, idx) => {
              const active = idx === viewMonth;
              return (
                <button
                  key={mName}
                  type="button"
                  onClick={() => {
                    setViewMonth(idx);
                    setMode("days");
                  }}
                  className={cn(
                    "cursor-pointer rounded-lg px-2 py-2 text-xs font-medium transition-colors khmer-safe",
                    active
                      ? "bg-primary font-semibold text-primary-foreground shadow-xs"
                      : "text-foreground hover:bg-accent hover:text-accent-foreground",
                  )}
                >
                  {mName}
                </button>
              );
            })}
          </div>
        ) : (
          <>
            <div className="grid grid-cols-7 gap-0.5 pb-1 text-center text-[11px] font-semibold text-muted-foreground khmer-safe">
              {weekdays.map((wd) => (
                <span key={wd} className="py-1">{wd}</span>
              ))}
            </div>
            <div className="grid grid-cols-7 gap-0.5">
              {days.map((cell) => {
                const selected = cell.iso === value;
                const isToday = cell.iso === today;
                return (
                  <button
                    key={cell.iso}
                    type="button"
                    onClick={() => pickIso(cell.iso)}
                    className={cn(
                      "grid size-8.5 cursor-pointer place-items-center rounded-lg text-xs tabular-nums transition-colors",
                      selected
                        ? "bg-primary font-semibold text-primary-foreground shadow-xs"
                        : isToday
                          ? "font-semibold text-primary ring-1 ring-primary/45 hover:bg-accent"
                          : cell.inMonth
                            ? "text-foreground hover:bg-accent hover:text-accent-foreground"
                            : "text-muted-foreground/45 hover:bg-muted/60 hover:text-foreground",
                    )}
                  >
                    {cell.day}
                  </button>
                );
              })}
            </div>
          </>
        )}

        <div className="mt-2 flex items-center justify-between border-t border-border pt-2">
          <button
            type="button"
            onClick={() => pickIso(today)}
            className="cursor-pointer rounded-md px-2 py-1 text-xs font-medium text-primary transition-colors hover:bg-accent khmer-safe"
          >
            {t("today")}
          </button>
          {value && (
            <button
              type="button"
              onClick={() => pickIso("")}
              className="cursor-pointer rounded-md px-2 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground khmer-safe"
            >
              {t("clear")}
            </button>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

export interface DateRange {
  from: string;
  to: string;
}

interface DateRangePickerProps {
  value: DateRange;
  onChange: (range: DateRange) => void;
  idPrefix?: string;
  className?: string;
}

/** Date range that knows the fiscal periods: quick ranges, and a lock when a closed period is included. */
export function DateRangePicker({ value, onChange, idPrefix = "range", className }: DateRangePickerProps) {
  const t = useTranslations("finance.dateRange");
  const { data } = useFiscalYears();
  const periods = data?.flatMap((y) => y.periods) ?? [];
  const today = todayBusinessDate();
  const currentIndex = periods.findIndex((p) => p.start_date <= today && today <= p.end_date);
  const current = periods[currentIndex];
  const previous = currentIndex > 0 ? periods[currentIndex - 1] : undefined;
  const year = data?.find((y) => y.start_date <= today && today <= y.end_date);

  const invalid = Boolean(value.from && value.to && value.from > value.to);
  const touchesClosed = Boolean(
    value.from && value.to && !invalid && periods.some((p) => p.status === "CLOSED" && p.start_date <= value.to && p.end_date >= value.from),
  );

  const presets: { key: "thisPeriod" | "lastPeriod" | "yearToDate"; range?: DateRange }[] = [
    { key: "thisPeriod", range: current && { from: current.start_date, to: current.end_date } },
    { key: "lastPeriod", range: previous && { from: previous.start_date, to: previous.end_date } },
    { key: "yearToDate", range: year && { from: year.start_date, to: today } },
  ];

  return (
    <div className={cn("space-y-1.5", className)}>
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-from`} className="text-xs font-medium text-muted-foreground khmer-safe">{t("from")}</label>
          <DateInput
            id={`${idPrefix}-from`}
            value={value.from}
            onValueChange={(from) => onChange({ ...value, from })}
            aria-invalid={invalid}
            aria-describedby={invalid ? `${idPrefix}-error` : undefined}
            className="w-38"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-to`} className="text-xs font-medium text-muted-foreground khmer-safe">{t("to")}</label>
          <DateInput
            id={`${idPrefix}-to`}
            value={value.to}
            onValueChange={(to) => onChange({ ...value, to })}
            aria-invalid={invalid}
            aria-describedby={invalid ? `${idPrefix}-error` : undefined}
            className="w-38"
          />
        </div>
        <div className="flex flex-wrap gap-1" role="group" aria-label={t("presets")}>
          {presets.map(({ key, range }) => (
            <Button key={key} type="button" variant="outline" size="sm" disabled={!range} onClick={() => range && onChange(range)}>
              {t(key)}
            </Button>
          ))}
        </div>
      </div>
      {invalid && <p id={`${idPrefix}-error`} className="text-xs text-destructive khmer-safe" role="alert">{t("invalid")}</p>}
      {touchesClosed && (
        <p className="flex items-center gap-1 text-xs text-muted-foreground khmer-safe">
          <Lock className="size-3" aria-hidden />
          {t("closedHint")}
        </p>
      )}
    </div>
  );
}
