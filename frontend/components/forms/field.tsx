"use client";

import { Check, ChevronDown, Search } from "lucide-react";
import { useTranslations } from "next-intl";
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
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

interface ParsedOption {
  value: string;
  label: string;
  disabled: boolean;
  group?: string;
}

function flattenNodeText(node: ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flattenNodeText).join("");
  if (React.isValidElement(node)) {
    return flattenNodeText((node.props as { children?: ReactNode })?.children);
  }
  return "";
}

function extractSelectOptions(children: ReactNode, group?: string): ParsedOption[] {
  const out: ParsedOption[] = [];
  React.Children.forEach(children, (child) => {
    if (!React.isValidElement(child)) return;
    const props = (child.props ?? {}) as {
      value?: string | number;
      label?: string;
      disabled?: boolean;
      children?: ReactNode;
    };
    if (child.type === React.Fragment) {
      out.push(...extractSelectOptions(props.children, group));
    } else if (child.type === "optgroup") {
      out.push(...extractSelectOptions(props.children, props.label || group));
    } else if (child.type === "option") {
      const text = flattenNodeText(props.children);
      const val = props.value !== undefined ? String(props.value) : text;
      out.push({
        value: val,
        label: text || val,
        disabled: Boolean(props.disabled),
        group,
      });
    } else if (props.children) {
      out.push(...extractSelectOptions(props.children, group));
    }
  });
  return out;
}

/**
 * GMS-BMC custom floating popover dropdown menu (drop-in replacement for `<select>` with `<option>` children).
 * Matches the Locale switcher popover design across all filters, toolbars, and forms, with auto-search for >= 8 options.
 */
export function NativeSelect({
  className,
  children,
  value,
  defaultValue,
  onChange,
  disabled,
  required,
  compact = false,
  searchable,
  "aria-label": ariaLabel,
  "aria-invalid": ariaInvalid,
  "aria-describedby": ariaDescribedBy,
  id,
  name,
  ...rest
}: React.ComponentProps<"select"> & { compact?: boolean; searchable?: boolean }) {
  const t = useTranslations("data.table");
  const [open, setOpen] = useState(false);
  const [internalVal, setInternalVal] = useState(defaultValue !== undefined ? String(defaultValue) : "");
  const [search, setSearch] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [coords, setCoords] = useState<{ top: number; left: number; width: number; ready: boolean }>({
    top: 0,
    left: 0,
    width: 180,
    ready: false,
  });

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  const options = useMemo(() => extractSelectOptions(children), [children]);
  const isControlled = value !== undefined;
  const currentValue = isControlled ? String(value ?? "") : internalVal || (options[0]?.value ?? "");

  const selectedOption = useMemo(
    () => options.find((o) => o.value === currentValue) ?? options[0] ?? null,
    [options, currentValue],
  );

  const showSearch = searchable ?? options.length >= 8;
  const filteredOptions = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return options;
    return options.filter(
      (o) =>
        o.label.toLowerCase().includes(q) ||
        o.value.toLowerCase().includes(q) ||
        (o.group ?? "").toLowerCase().includes(q),
    );
  }, [options, search]);

  const updatePosition = useCallback(() => {
    if (!triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const minW = compact ? Math.max(rect.width, 84) : Math.max(rect.width, 180);
    const width = Math.min(Math.max(rect.width, minW), window.innerWidth - 16);
    const estHeight = Math.min(options.length * 36 + (showSearch ? 52 : 16), 310);
    const spaceBelow = window.innerHeight - rect.bottom - 8;
    const spaceAbove = rect.top - 8;
    const openUp = spaceBelow < Math.min(estHeight, 220) && spaceAbove > spaceBelow;
    const menuHeight = menuRef.current?.getBoundingClientRect().height ?? estHeight;
    const top = openUp
      ? Math.max(8, rect.top - menuHeight - 6)
      : Math.min(window.innerHeight - menuHeight - 8, rect.bottom + 6);
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
    setCoords({ top, left, width, ready: true });
  }, [compact, options.length, showSearch]);

  useLayoutEffect(() => {
    if (!open) return;
    const raf = window.requestAnimationFrame(() => {
      updatePosition();
      if (showSearch) searchRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [open, updatePosition, showSearch, filteredOptions.length]);

  const handleSelect = useCallback(
    (nextVal: string) => {
      if (!isControlled) setInternalVal(nextVal);
      if (onChange) {
        const syntheticEvent = {
          target: { value: nextVal, name: name ?? "", id: id ?? "" },
          currentTarget: { value: nextVal, name: name ?? "", id: id ?? "" },
        } as unknown as React.ChangeEvent<HTMLSelectElement>;
        onChange(syntheticEvent);
      }
      setCoords((prev) => (prev.ready ? { ...prev, ready: false } : prev));
      setOpen(false);
      setSearch("");
      triggerRef.current?.focus();
    },
    [id, isControlled, name, onChange],
  );

  useEffect(() => {
    if (!open) return;
    const closeMenu = () => {
      setCoords((prev) => (prev.ready ? { ...prev, ready: false } : prev));
      setOpen(false);
    };
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      closeMenu();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeMenu();
        triggerRef.current?.focus();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((prev) => (filteredOptions.length ? (prev + 1) % filteredOptions.length : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((prev) => (filteredOptions.length ? (prev - 1 + filteredOptions.length) % filteredOptions.length : 0));
      } else if (e.key === "Enter" && document.activeElement !== triggerRef.current) {
        const opt = filteredOptions[activeIndex];
        if (opt && !opt.disabled) {
          e.preventDefault();
          handleSelect(opt.value);
        }
      }
    };
    const onScrollOrResize = (e: Event) => {
      if (e.target instanceof Node && menuRef.current?.contains(e.target)) return;
      updatePosition();
    };
    window.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("scroll", onScrollOrResize, true);
    window.addEventListener("resize", onScrollOrResize);
    return () => {
      window.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("scroll", onScrollOrResize, true);
      window.removeEventListener("resize", onScrollOrResize);
    };
  }, [open, updatePosition, filteredOptions, activeIndex, handleSelect]);

  const displayLabel = selectedOption ? selectedOption.label : "—";
  const hasAutoWidth = typeof className === "string" && /\bw-(auto|fit|\d+|\[)/.test(className);

  const portal =
    open && typeof document !== "undefined"
      ? createPortal(
          <div
            ref={menuRef}
            role="listbox"
            data-portal-select="true"
            aria-label={ariaLabel || name || displayLabel}
            style={{ top: coords.top, left: coords.left, width: coords.width, pointerEvents: "auto" }}
            onMouseDown={(e) => e.stopPropagation()}
            className={cn(
              "fixed z-[130] pointer-events-auto overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-xl ring-1 ring-foreground/8 transition-opacity duration-75",
              coords.ready ? "opacity-100" : "opacity-0",
            )}
          >
            {showSearch && (
              <div className="border-b border-border bg-muted/35 p-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                  <input
                    ref={searchRef}
                    type="text"
                    value={search}
                    onChange={(e) => {
                      setSearch(e.target.value);
                      setActiveIndex(0);
                    }}
                    placeholder={t("searchOptions")}
                    aria-label={t("searchOptions")}
                    className="h-8 w-full rounded-lg border border-input bg-card pr-2.5 pl-8 text-xs text-foreground placeholder:text-muted-foreground focus-visible:border-ring focus-visible:outline-none khmer-safe"
                  />
                </div>
              </div>
            )}
            <div className="max-h-64 space-y-0.5 overflow-y-auto p-1.5 scrollbar-thin">
              {filteredOptions.length === 0 ? (
                <div className="px-3 py-4 text-center text-xs text-muted-foreground khmer-safe">
                  {t("noMatchingOptions")}
                </div>
              ) : (
                filteredOptions.map((opt, idx) => {
                  const selected = opt.value === currentValue;
                  const highlighted = idx === activeIndex;
                  const showGroup = opt.group && (idx === 0 || filteredOptions[idx - 1]?.group !== opt.group);
                  return (
                    <React.Fragment key={`${opt.value}-${idx}`}>
                      {showGroup && (
                        <div className="px-2.5 pt-2 pb-1 text-[10px] font-semibold tracking-wider text-muted-foreground uppercase khmer-safe">
                          {opt.group}
                        </div>
                      )}
                      <button
                        type="button"
                        role="option"
                        aria-selected={selected}
                        disabled={opt.disabled}
                        data-value={opt.value}
                        onMouseEnter={() => setActiveIndex(idx)}
                        onClick={() => !opt.disabled && handleSelect(opt.value)}
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-45",
                          compact ? "py-1.5 text-xs" : "py-2 text-xs sm:text-[13px]",
                          selected
                            ? "bg-accent font-semibold text-accent-foreground"
                            : highlighted
                              ? "bg-muted/75 text-foreground"
                              : "text-foreground hover:bg-muted/65",
                        )}
                      >
                        <span className="min-w-0 flex-1 truncate khmer-safe">{opt.label}</span>
                        {selected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                      </button>
                    </React.Fragment>
                  );
                })
              )}
            </div>
          </div>,
          document.body,
        )
      : null;

  return (
    <div className={cn("relative", hasAutoWidth ? "inline-flex" : "w-full", className)}>
      {name && (
        <input type="hidden" name={name} value={currentValue} required={required} />
      )}
      <button
        ref={triggerRef}
        id={id}
        type="button"
        disabled={disabled}
        aria-label={ariaLabel}
        data-invalid={ariaInvalid ? "true" : undefined}
        aria-describedby={ariaDescribedBy}
        aria-haspopup="listbox"
        aria-expanded={open}
        data-slot="select"
        onClick={(e) => {
          if (disabled || e.currentTarget.matches(":disabled")) return;
          setSearch("");
          const selectedIdx = Math.max(0, options.findIndex((o) => o.value === currentValue));
          setActiveIndex(selectedIdx);
          if (open) {
            setCoords((prev) => (prev.ready ? { ...prev, ready: false } : prev));
            setOpen(false);
          } else {
            updatePosition();
            setOpen(true);
          }
        }}
        onKeyDown={(e) => {
          if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ")) {
            if (e.currentTarget.matches(":disabled")) return;
            e.preventDefault();
            const selectedIdx = Math.max(0, options.findIndex((o) => o.value === currentValue));
            setActiveIndex(selectedIdx);
            updatePosition();
            setOpen(true);
          }
        }}
        className={cn(
          "flex w-full min-w-0 cursor-pointer items-center justify-between gap-2 border border-input bg-card text-left text-foreground shadow-[0_1px_2px_0_rgb(0_0_0/0.04)] outline-none transition-colors khmer-safe",
          "hover:border-primary/40 hover:bg-accent/35 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-50",
          "data-[invalid=true]:border-destructive data-[invalid=true]:ring-2 data-[invalid=true]:ring-destructive/20",
          compact ? "h-7 rounded-md pr-2 pl-2.5 text-xs" : "h-8.5 rounded-lg px-3 text-sm",
          open && "border-ring ring-2 ring-ring/25",
        )}
        {...(rest as React.ButtonHTMLAttributes<HTMLButtonElement>)}
      >
        <span className="min-w-0 flex-1 truncate khmer-safe">{displayLabel}</span>
        <ChevronDown
          className={cn(
            "shrink-0 text-muted-foreground transition-transform duration-150",
            compact ? "size-3.5" : "size-4",
            open && "rotate-180 text-foreground",
          )}
          aria-hidden
        />
      </button>
      {portal}
    </div>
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
