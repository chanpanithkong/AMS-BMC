"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell } from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { ErrorState } from "@/components/feedback/states";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { miscApi } from "@/lib/api/endpoints/org";
import type { AppNotification } from "@/lib/api/types/org";
import { useSession } from "@/lib/auth/session";
import { formatDateTime } from "@/lib/format/dates";
import { useAppLocale, useAppRouter } from "@/lib/i18n/navigation";
import { cn } from "@/lib/utils";
import { HEADER_PILL } from "./switchers";

/** GMS-BMC Notifications Bell pill with unread badge and status-dot popover (SRS §14.1). */
export function NotificationsBell() {
  const t = useTranslations("shell.notifications");
  const locale = useAppLocale();
  const router = useAppRouter();
  const queryClient = useQueryClient();
  const dateFormat = useSession((s) => s.user?.date_format);
  const [open, setOpen] = useState(false);

  const query = useQuery({ queryKey: ["notifications"], queryFn: miscApi.notifications, refetchInterval: 60_000 });
  const items = query.data?.data ?? [];
  const unread = items.filter((n) => !n.read).length;
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["notifications"] });
  const markAll = useMutation({ mutationFn: miscApi.markAllNotificationsRead, onSuccess: invalidate });
  const markOne = useMutation({ mutationFn: miscApi.markNotificationRead, onSuccess: invalidate });

  const openItem = (item: AppNotification) => {
    if (!item.read) markOne.mutate(item.id);
    if (item.link) {
      setOpen(false);
      router.push(item.link);
    }
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={t("open", { count: unread })}
          className={cn(
            HEADER_PILL,
            "relative grid size-9 shrink-0 cursor-pointer place-items-center text-muted-foreground transition-colors hover:border-primary/35 hover:bg-accent/50 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
            open && "border-primary/40 bg-accent/60 text-foreground",
          )}
        >
          <Bell className="size-4" aria-hidden />
          {unread > 0 && (
            <span
              className="absolute -top-1 -right-1 grid h-4.5 min-w-4.5 place-items-center rounded-full bg-danger px-1 text-[10px] leading-none font-bold text-white ring-2 ring-background tabular-nums"
              data-testid="unread-count"
              aria-hidden
            >
              {unread > 99 ? "99+" : unread}
            </span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 overflow-hidden rounded-xl border border-border bg-popover p-0 text-popover-foreground shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-3.5 py-2.5">
          <p className="text-sm font-semibold khmer-safe">
            {t("title")}
            {unread > 0 && (
              <span className="ml-1.5 rounded-full bg-danger-soft px-1.5 py-px text-[11px] font-semibold text-danger tabular-nums">
                {unread}
              </span>
            )}
          </p>
          {unread > 0 && (
            <button
              type="button"
              disabled={markAll.isPending}
              onClick={() => markAll.mutate()}
              className="cursor-pointer text-xs font-medium text-primary hover:underline disabled:opacity-50 khmer-safe"
            >
              {t("markAllRead")}
            </button>
          )}
        </div>
        <div className="max-h-80 overflow-y-auto divide-y divide-border">
          {query.isPending && (
            <div className="space-y-2 p-3">
              <Skeleton className="h-10" />
              <Skeleton className="h-10" />
            </div>
          )}
          {query.isError && <ErrorState compact error={query.error} onRetry={() => query.refetch()} />}
          {query.isSuccess && items.length === 0 && (
            <p className="px-3.5 py-8 text-center text-sm text-muted-foreground khmer-safe">{t("empty")}</p>
          )}
          <ul>
            {items.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  onClick={() => openItem(item)}
                  className={cn(
                    "flex w-full cursor-pointer items-start gap-2.5 border-b border-border px-3.5 py-2.5 text-left text-sm outline-none transition-colors last:border-b-0",
                    "hover:bg-muted/50 focus-visible:bg-muted/50",
                    !item.read && "bg-info-soft/35",
                  )}
                >
                  <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", item.read ? "bg-border" : "bg-primary")} aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className={cn("block text-sm khmer-safe", !item.read && "font-semibold")}>
                      {locale === "km" ? item.title_km : item.title}
                    </span>
                    <span className="block text-xs text-muted-foreground khmer-safe">
                      {locale === "km" ? item.body_km : item.body}
                    </span>
                    <span className="mt-0.5 block text-[11px] text-muted-foreground tabular-nums">
                      {formatDateTime(item.created_at, dateFormat)}
                    </span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </PopoverContent>
    </Popover>
  );
}
