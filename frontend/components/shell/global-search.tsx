"use client";

import { useQuery } from "@tanstack/react-query";
import { BookOpen, FileText, Search, Truck, UserRound, type LucideIcon } from "lucide-react";
import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import { Command, CommandDialog, CommandEmpty, CommandGroup, CommandItem, CommandInput, CommandList } from "@/components/ui/command";
import { miscApi } from "@/lib/api/endpoints/org";
import type { SearchResult } from "@/lib/api/types/org";
import { useAppRouter } from "@/lib/i18n/navigation";
import { cn } from "@/lib/utils";
import { HEADER_PILL } from "./switchers";

const TYPE_ICON: Record<SearchResult["type"], LucideIcon> = {
  account: BookOpen, customer: UserRound, supplier: Truck, document: FileText,
};
const TYPES: SearchResult["type"][] = ["account", "customer", "supplier", "document"];

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return debounced;
}

/** GMS-BMC rounded-full Search Pill + Ctrl/⌘+K Command Dialog over accounts, parties & documents. */
export function GlobalSearch() {
  const t = useTranslations("shell.search");
  const router = useAppRouter();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const term = useDebounced(text.trim(), 250);
  const enabled = open && term.length >= 2;

  const query = useQuery({
    queryKey: ["search", term],
    queryFn: ({ signal }) => miscApi.search(term, signal),
    enabled,
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const results = query.data?.data ?? [];
  const go = (result: SearchResult) => {
    setOpen(false);
    setText("");
    router.push(result.href);
  };

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={cn(
          HEADER_PILL,
          "inline-flex size-9 shrink-0 cursor-pointer items-center justify-center gap-2 px-0 text-muted-foreground transition-colors hover:border-primary/35 hover:bg-accent/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none lg:w-64 lg:justify-start lg:px-3.5 xl:w-72",
        )}
        aria-label={t("open")}
        aria-keyshortcuts="Control+K"
      >
        <Search className="size-4 shrink-0" aria-hidden />
        <span className="hidden flex-1 truncate text-left text-xs khmer-safe lg:inline">{t("open")}</span>
        <kbd className="hidden rounded-md border border-border bg-muted/60 px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted-foreground lg:inline">
          Ctrl K
        </kbd>
      </button>
      <CommandDialog open={open} onOpenChange={setOpen} title={t("open")} description={t("placeholder")}>
        {/* Results come filtered from the server, so cmdk's own filtering is off. */}
        <Command shouldFilter={false}>
          <CommandInput value={text} onValueChange={setText} placeholder={t("placeholder")} />
          <CommandList>
            {!enabled && <p className="px-3 py-6 text-center text-sm text-muted-foreground khmer-safe">{t("hint")}</p>}
            {enabled && query.isPending && <p className="px-3 py-6 text-center text-sm text-muted-foreground khmer-safe">{t("searching")}</p>}
            {enabled && query.isError && <p className="px-3 py-6 text-center text-sm text-destructive khmer-safe" role="alert">{t("failed")}</p>}
            {enabled && query.isSuccess && results.length === 0 && <CommandEmpty>{t("empty")}</CommandEmpty>}
            {enabled &&
              TYPES.map((type) => {
                const group = results.filter((r) => r.type === type);
                if (!group.length) return null;
                const Icon = TYPE_ICON[type];
                return (
                  <CommandGroup key={type} heading={t(`types.${type}`)}>
                    {group.map((result) => (
                      <CommandItem key={`${type}-${result.id}`} value={`${type}-${result.id}`} onSelect={() => go(result)}>
                        <Icon className="text-primary" aria-hidden />
                        <span className="truncate khmer-safe">{result.label}</span>
                        <span className="ml-auto truncate text-xs text-muted-foreground tabular-nums">{result.sublabel}</span>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                );
              })}
          </CommandList>
        </Command>
      </CommandDialog>
    </>
  );
}
