"use client";

import { useInfiniteQuery, type QueryKey } from "@tanstack/react-query";
import {
  flexRender, getCoreRowModel, useReactTable, type CellContext, type ColumnDef, type RowData, type VisibilityState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Columns3, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import React, { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/feedback/states";
import { NativeSelect } from "@/components/forms/field";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Page } from "@/lib/api/types/common";
import { useSession } from "@/lib/auth/session";
import { cn } from "@/lib/utils";

declare module "@tanstack/react-table" {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars -- signature must match the library's
  interface ColumnMeta<TData extends RowData, TValue> {
    /** Amount columns are right-aligned (SRS §14.1). */
    align?: "left" | "right" | "center";
    /** Label in the column chooser when the header is not plain text. */
    label?: string;
    /** Server field to sort by; omit for automatic client-side sorting. */
    sortKey?: string;
    /** Explicitly disable sorting on a column (e.g. row actions). */
    sortable?: boolean;
  }
}

export interface PageRequest {
  cursor: string | null;
  limit: number;
  /** "field" ascending or "-field" descending (SRS §13.1). */
  sort?: string;
}

interface DataTableProps<T> {
  /** Stable id used to remember column visibility per user. */
  tableId: string;
  columns: ColumnDef<T, unknown>[];
  /** Query key including the filters, so that a filter change refetches from the first page. */
  queryKey: QueryKey;
  fetchPage: (request: PageRequest, signal: AbortSignal) => Promise<Page<T>>;
  getRowId: (row: T) => string;
  /** Server sort value kept by the caller (usually in the URL). */
  sort?: string;
  onSortChange?: (sort: string) => void;
  onRowClick?: (row: T) => void;
  pageSize?: number;
  caption: string;
  empty?: ReactNode;
  /** Extra controls rendered next to the column chooser. */
  toolbar?: ReactNode;
}

const PAGE_SIZE_OPTIONS = [10, 25, 50, 100] as const;

function loadVisibility(key: string): VisibilityState {
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as VisibilityState) : {};
  } catch {
    return {};
  }
}

function readNodeSortText(node: ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(readNodeSortText).filter(Boolean).join(" ").trim();
  if (React.isValidElement(node)) {
    const p = (node.props ?? {}) as { value?: unknown; status?: unknown; children?: ReactNode };
    if (p.value !== undefined && p.value !== null && p.value !== "") return String(p.value);
    if (p.status !== undefined && p.status !== null && p.status !== "") return String(p.status);
    return readNodeSortText(p.children);
  }
  return "";
}

function normalizeSortPrimitive(raw: unknown): string | number | null {
  if (raw == null || raw === "" || raw === "—") return null;
  if (typeof raw === "number") return Number.isFinite(raw) ? raw : null;
  if (typeof raw === "boolean") return raw ? 1 : 0;
  const s = String(raw).trim();
  if (!s || s === "—") return null;

  // DD/MM/YYYY or DD/MM/YYYY HH:MM -> ISO chronological sort string
  const dmy = /^(\d{2})\/(\d{2})\/(\d{4})(?:\s+(\d{2}:\d{2}))?/.exec(s);
  if (dmy) return `${dmy[3]}-${dmy[2]}-${dmy[1]}${dmy[4] ? ` ${dmy[4]}` : ""}`;

  // Numeric currency / decimal strings (e.g. "-1,250.50 USD" or "1250.00")
  const cleanedNum = s.replace(/[\s,]+/g, "").replace(/[A-Z]{3}$/, "");
  if (/^-?\d+(\.\d+)?$/.test(cleanedNum)) {
    const n = Number(cleanedNum);
    if (Number.isFinite(n)) return n;
  }
  return s;
}

export function compareSortValues(a: unknown, b: unknown): number {
  const na = normalizeSortPrimitive(a);
  const nb = normalizeSortPrimitive(b);
  if (na === null && nb === null) return 0;
  if (na === null) return 1;
  if (nb === null) return -1;
  if (typeof na === "number" && typeof nb === "number") return na - nb;
  return String(na).localeCompare(String(nb), undefined, { numeric: true, sensitivity: "base" });
}

function readColumnValue<T>(col: ColumnDef<T, unknown>, row: T, index: number): unknown {
  const rec = row as Record<string, unknown>;
  const anyCol = col as { accessorFn?: (r: T, i: number) => unknown; accessorKey?: string; id?: string; cell?: (ctx: CellContext<T, unknown>) => ReactNode };
  if (typeof anyCol.accessorFn === "function") return anyCol.accessorFn(row, index);
  if (typeof anyCol.accessorKey === "string") return rec?.[anyCol.accessorKey];
  if (typeof anyCol.cell === "function") {
    try {
      const rendered = anyCol.cell({ row: { original: row } } as CellContext<T, unknown>);
      const text = readNodeSortText(rendered);
      if (text) return text;
    } catch {
      // fall through to direct key lookup
    }
  }
  if (anyCol.id && rec && anyCol.id in rec) return rec[anyCol.id];
  return null;
}

export interface TablePagerHandle {
  sortKey: string | null;
  sortDir: "asc" | "desc";
  toggleSort: (key: string) => void;
  page: number;
  setPage: (p: number) => void;
  pageSize: number;
  setPageSize: (s: number) => void;
  totalPages: number;
  totalItems: number;
}

/** Client-side sort + GMS pagination helper for standalone list tables. */
export function useTablePager<T>(
  items: T[],
  options: { defaultPageSize?: number; extractors?: Record<string, (row: T) => unknown> } = {},
) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(options.defaultPageSize ?? 10);
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");

  const toggleSort = useCallback(
    (key: string) => {
      setPage(1);
      if (sortKey === key) {
        if (sortDir === "asc") setSortDir("desc");
        else {
          setSortKey(null);
          setSortDir("asc");
        }
      } else {
        setSortKey(key);
        setSortDir("asc");
      }
    },
    [sortKey, sortDir],
  );

  const sortedItems = useMemo(() => {
    if (!sortKey) return items;
    const ext = options.extractors?.[sortKey];
    const copy = [...items];
    copy.sort((a, b) => {
      const av = ext ? ext(a) : (a as Record<string, unknown>)[sortKey];
      const bv = ext ? ext(b) : (b as Record<string, unknown>)[sortKey];
      const cmp = compareSortValues(av, bv);
      return sortDir === "asc" ? cmp : -cmp;
    });
    return copy;
  }, [items, sortKey, sortDir, options.extractors]);

  const totalItems = sortedItems.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const safePage = Math.min(page, totalPages);

  const pagedItems = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return sortedItems.slice(start, start + pageSize);
  }, [sortedItems, safePage, pageSize]);

  return {
    page: safePage,
    setPage,
    pageSize,
    setPageSize,
    totalPages,
    totalItems,
    pagedItems,
    sortKey,
    sortDir,
    toggleSort,
  };
}

/** GMS-BMC styled sortable `<th>` header cell. */
export function SortableTh({
  sortKey,
  pager,
  align = "left",
  className,
  children,
}: {
  sortKey?: string;
  pager?: Pick<TablePagerHandle, "sortKey" | "sortDir" | "toggleSort">;
  align?: "left" | "right" | "center";
  className?: string;
  children: ReactNode;
}) {
  const t = useTranslations("data.table");
  const alignCls = align === "right" ? "text-right" : align === "center" ? "text-center" : "text-left";
  const baseCls = cn(
    "px-3.5 py-2.5 text-[11.5px] font-semibold tracking-wide whitespace-nowrap text-muted-foreground uppercase khmer-safe",
    alignCls,
    className,
  );
  if (!sortKey || !pager) {
    return <th scope="col" className={baseCls}>{children}</th>;
  }
  const active = pager.sortKey === sortKey;
  const direction = active ? (pager.sortDir === "asc" ? "ascending" : "descending") : undefined;
  const Icon = active ? (pager.sortDir === "asc" ? ArrowUp : ArrowDown) : ArrowUpDown;
  return (
    <th scope="col" aria-sort={direction} className={cn(baseCls, "select-none")}>
      <button
        type="button"
        onClick={() => pager.toggleSort(sortKey)}
        aria-label={t("sortBy", { column: typeof children === "string" ? children : sortKey })}
        className={cn(
          "inline-flex cursor-pointer items-center gap-1 rounded outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
          align === "right" && "flex-row-reverse",
          active && "font-bold text-primary",
        )}
      >
        <span>{children}</span>
        <Icon className={cn("size-3 shrink-0", active ? "opacity-100" : "opacity-45")} aria-hidden />
      </button>
    </th>
  );
}

/** GMS-BMC footer pagination bar with row-range summary, rows-per-page dropdown, and page controls. */
export function PaginationBar({
  page,
  totalPages,
  totalItems,
  pageSize,
  onPageChange,
  onPageSizeChange,
  hasMoreOnServer,
  onLoadMore,
  isLoadingMore,
}: {
  page: number;
  totalPages: number;
  totalItems: number;
  pageSize: number;
  onPageChange: (p: number) => void;
  onPageSizeChange?: (s: number) => void;
  hasMoreOnServer?: boolean;
  onLoadMore?: () => void;
  isLoadingMore?: boolean;
}) {
  const t = useTranslations("data.table");
  const start = totalItems === 0 ? 0 : (page - 1) * pageSize + 1;
  const end = Math.min(totalItems, page * pageSize);

  return (
    <div
      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-4 py-2.5 text-xs text-muted-foreground shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]"
      data-print="hide"
    >
      <span className="tabular-nums khmer-safe">
        {t("showingRange", { start, end, total: totalItems })}
      </span>
      <div className="flex flex-wrap items-center gap-3">
        {onPageSizeChange && (
          <div className="flex items-center gap-1.5 khmer-safe">
            <span>{t("rows")}:</span>
            <div className="w-[74px]">
              <NativeSelect
                compact
                searchable={false}
                aria-label={t("rowsPerPage")}
                value={String(pageSize)}
                onChange={(e) => {
                  onPageSizeChange(Number(e.target.value));
                  onPageChange(1);
                }}
              >
                {PAGE_SIZE_OPTIONS.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </NativeSelect>
            </div>
          </div>
        )}
        <span className="tabular-nums khmer-safe">
          {t("pageOf", { page, totalPages })}
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => onPageChange(page - 1)}
            aria-label={t("previousPage")}
            title={t("previousPage")}
            className="grid size-7 cursor-pointer place-items-center rounded-md border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-primary/40 hover:bg-accent disabled:pointer-events-none disabled:opacity-45"
          >
            <ChevronLeft className="size-3.5" aria-hidden />
          </button>
          <button
            type="button"
            disabled={page >= totalPages && !hasMoreOnServer}
            onClick={() => {
              if (page < totalPages) onPageChange(page + 1);
              else if (hasMoreOnServer) onLoadMore?.();
            }}
            aria-label={t("nextPage")}
            title={t("nextPage")}
            className="grid size-7 cursor-pointer place-items-center rounded-md border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-primary/40 hover:bg-accent disabled:pointer-events-none disabled:opacity-45"
          >
            {isLoadingMore ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <ChevronRight className="size-3.5" aria-hidden />}
          </button>
        </div>
      </div>
    </div>
  );
}

/**
 * GMS-BMC styled DataTable: elevated card wrapper, tinted uppercase column headers,
 * universal server/client sorting, GMS pagination bar, per-user column visibility, and row click → detail.
 */
export function DataTable<T>({
  tableId, columns, queryKey, fetchPage, getRowId, sort, onSortChange, onRowClick, pageSize = 10, caption, empty, toolbar,
}: DataTableProps<T>) {
  const t = useTranslations("data.table");
  const userId = useSession((s) => s.user?.id ?? "anon");
  const storageKey = `ams.columns.${userId}.${tableId}`;
  const [visibility, setVisibility] = useState<VisibilityState>({});
  const [page, setPage] = useState(1);
  const [rowsPerPage, setRowsPerPage] = useState(pageSize);
  const [clientSort, setClientSort] = useState<{ columnId: string; dir: "asc" | "desc" } | null>(null);

  // Fetch at least 200 items per server cursor chunk so sorting & page switching work cleanly across seeded sets.
  const fetchBatchLimit = Math.max(200, rowsPerPage * 4);
  const queryKeySignature = JSON.stringify(queryKey);

  // Column preferences are per browser; read after mount to keep server and client markup equal.
  useEffect(() => setVisibility(loadVisibility(storageKey)), [storageKey]);

  const query = useInfiniteQuery({
    queryKey: [...queryKey, sort ?? "", fetchBatchLimit],
    queryFn: ({ pageParam, signal }) => fetchPage({ cursor: pageParam, limit: fetchBatchLimit, sort }, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.page.next_cursor,
  });

  const changeVisibility = (next: VisibilityState) => {
    setVisibility(next);
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
    } catch {
      // storage unavailable: the choice lasts for this visit only
    }
  };

  const rows = useMemo(() => query.data?.pages.flatMap((p) => p.data) ?? [], [query.data]);
  const totalServer = query.data?.pages[0]?.page.total;

  // Apply client-side sorting when no server sortKey is bound for the active column.
  const sortedRows = useMemo(() => {
    if (!clientSort) return rows;
    const col = columns.find((c, i) => (c.id ?? String(i)) === clientSort.columnId);
    if (!col) return rows;
    const indexed = rows.map((row, idx) => ({ row, val: readColumnValue(col, row, idx) }));
    indexed.sort((a, b) => {
      const cmp = compareSortValues(a.val, b.val);
      return clientSort.dir === "asc" ? cmp : -cmp;
    });
    return indexed.map((x) => x.row);
  }, [rows, columns, clientSort]);

  const totalItems = totalServer ?? sortedRows.length;
  const totalPages = Math.max(1, Math.ceil(sortedRows.length / rowsPerPage));
  const [lastFilterSig, setLastFilterSig] = useState(queryKeySignature);
  const effectivePage = lastFilterSig === queryKeySignature ? Math.min(page, totalPages) : 1;
  if (lastFilterSig !== queryKeySignature) {
    setLastFilterSig(queryKeySignature);
    setPage(1);
  }

  const pagedRows = useMemo(() => {
    const start = (effectivePage - 1) * rowsPerPage;
    return sortedRows.slice(start, start + rowsPerPage);
  }, [sortedRows, effectivePage, rowsPerPage]);

  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Table manages its own memoisation
  const table = useReactTable({
    data: pagedRows,
    columns,
    getRowId,
    getCoreRowModel: getCoreRowModel(),
    manualSorting: true,
    manualPagination: true,
    state: { columnVisibility: visibility },
    onColumnVisibilityChange: (updater) => changeVisibility(typeof updater === "function" ? updater(visibility) : updater),
  });

  const toggleServerSort = (key: string) => {
    setClientSort(null);
    setPage(1);
    onSortChange?.(sort === key ? `-${key}` : sort === `-${key}` ? "" : key);
  };

  const toggleClientSort = (columnId: string) => {
    setPage(1);
    setClientSort((prev) => {
      if (prev?.columnId === columnId) {
        return prev.dir === "asc" ? { columnId, dir: "desc" } : null;
      }
      return { columnId, dir: "asc" };
    });
  };

  const alignClass = (align?: string) => (align === "right" ? "text-right" : align === "center" ? "text-center" : "text-left");
  const labelOf = (id: string, header: unknown, label?: string) => label ?? (typeof header === "string" ? header : id);

  return (
    <div className="min-w-0 space-y-2.5">
      <div className="flex items-center justify-between gap-2" data-print="hide">
        <p className="text-xs font-medium text-muted-foreground tabular-nums khmer-safe" role="status" aria-live="polite">
          {query.isSuccess && (totalServer !== undefined ? t("shown", { shown: pagedRows.length, total: totalServer }) : t("shownNoTotal", { shown: pagedRows.length }))}
        </p>
        <div className="flex items-center gap-2">
          {toolbar}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" className="rounded-lg bg-card shadow-xs">
                <Columns3 aria-hidden />
                {t("columns")}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="rounded-xl">
              {table.getAllLeafColumns().filter((c) => c.getCanHide()).map((column) => (
                <DropdownMenuCheckboxItem
                  key={column.id}
                  checked={column.getIsVisible()}
                  onCheckedChange={(checked) => column.toggleVisibility(Boolean(checked))}
                  onSelect={(e) => e.preventDefault()}
                  className="khmer-safe"
                >
                  {labelOf(column.id, column.columnDef.header, column.columnDef.meta?.label)}
                </DropdownMenuCheckboxItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      <div tabIndex={0} role="region" aria-label={caption} className="relative overflow-x-auto rounded-xl border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
        {query.isPending ? (
          <TableSkeleton columns={Math.min(columns.length, 6)} />
        ) : query.isError ? (
          <ErrorState error={query.error} onRetry={() => query.refetch()} />
        ) : rows.length === 0 ? (
          (empty ?? <EmptyState title={t("noResults")} />)
        ) : (
          <table className="w-full border-collapse text-sm">
            <caption className="sr-only">{caption}</caption>
            <thead className="border-b border-border bg-muted/45">
              {table.getHeaderGroups().map((group) => (
                <tr key={group.id}>
                  {group.headers.map((header) => {
                    const meta = header.column.columnDef.meta;
                    const serverKey = meta?.sortKey;
                    const sortable = meta?.sortable !== false;
                    const useServerSort = Boolean(serverKey && onSortChange);
                    const direction = useServerSort
                      ? (sort === serverKey ? "ascending" : sort === `-${serverKey}` ? "descending" : undefined)
                      : clientSort?.columnId === header.column.id
                        ? (clientSort.dir === "asc" ? "ascending" : "descending")
                        : undefined;
                    const content = flexRender(header.column.columnDef.header, header.getContext());
                    return (
                      <th
                        key={header.id}
                        scope="col"
                        aria-sort={direction}
                        className={cn(
                          "px-3.5 py-2.5 text-[11.5px] font-semibold tracking-wide whitespace-nowrap text-muted-foreground uppercase khmer-safe",
                          alignClass(meta?.align),
                        )}
                      >
                        {sortable ? (
                          <button
                            type="button"
                            onClick={() => (useServerSort && serverKey ? toggleServerSort(serverKey) : toggleClientSort(header.column.id))}
                            className={cn(
                              "inline-flex cursor-pointer items-center gap-1 rounded outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
                              meta?.align === "right" && "flex-row-reverse",
                              direction && "font-bold text-primary",
                            )}
                            aria-label={t("sortBy", { column: labelOf(header.column.id, header.column.columnDef.header, meta?.label) })}
                          >
                            <span>{content}</span>
                            {direction === "ascending" ? (
                              <ArrowUp className="size-3 shrink-0" aria-hidden />
                            ) : direction === "descending" ? (
                              <ArrowDown className="size-3 shrink-0" aria-hidden />
                            ) : (
                              <ArrowUpDown className="size-3 shrink-0 opacity-45" aria-hidden />
                            )}
                          </button>
                        ) : (
                          content
                        )}
                      </th>
                    );
                  })}
                </tr>
              ))}
            </thead>
            <tbody className="divide-y divide-border">
              {table.getRowModel().rows.map((row) => (
                <tr
                  key={row.id}
                  className={cn(
                    "transition-colors",
                    onRowClick && "cursor-pointer hover:bg-accent/35 focus-visible:bg-accent/35 focus-visible:outline-none",
                  )}
                  tabIndex={onRowClick ? 0 : undefined}
                  onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                  onKeyDown={onRowClick ? (e) => {
                    if (e.key === "Enter" && e.target === e.currentTarget) onRowClick(row.original);
                  } : undefined}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td
                      key={cell.id}
                      className={cn(
                        "px-3.5 py-2.5 khmer-safe",
                        alignClass(cell.column.columnDef.meta?.align),
                        cell.column.columnDef.meta?.align === "right" && "tabular-nums",
                      )}
                    >
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {query.isSuccess && rows.length > 0 && (
        <PaginationBar
          page={effectivePage}
          totalPages={totalPages}
          totalItems={totalItems}
          pageSize={rowsPerPage}
          onPageChange={setPage}
          onPageSizeChange={setRowsPerPage}
          hasMoreOnServer={query.hasNextPage}
          isLoadingMore={query.isFetchingNextPage}
          onLoadMore={() => {
            void query.fetchNextPage().then(() => setPage((p) => p + 1));
          }}
        />
      )}
    </div>
  );
}
