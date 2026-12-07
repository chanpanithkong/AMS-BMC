"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Plus, Scale } from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { PaginationBar, SortableTh, useTablePager } from "@/components/data/data-table";
import { useUrlFilters } from "@/components/data/filters";
import { EmptyState, ErrorState, PageHeader, TableSkeleton } from "@/components/feedback/states";
import { describedBy, FormField, NativeSelect } from "@/components/forms/field";
import { AmountInput, AmountText } from "@/components/finance/amount";
import { DateInput } from "@/components/finance/date-range-picker";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { StatusBadge } from "@/components/workflow/status-badge";
import { cashBankApi } from "@/lib/api/endpoints/cashbank";
import { isApiError } from "@/lib/api/errors";
import { useFormatters } from "@/lib/api/hooks";
import { AppLink, useAppRouter } from "@/lib/i18n/navigation";
import { useDescribeError } from "@/lib/i18n/use-error-message";
import { Can } from "@/lib/rbac/can";
import { useUiStore } from "@/lib/stores/ui";
import { useAccountLabel, useCashBankAccounts } from "./use-cash-bank";

/** SCR-13 list of reconciliations per bank account, and starting a new one. */
export function ReconciliationsPage() {
  const t = useTranslations();
  const format = useFormatters();
  const router = useAppRouter();
  const label = useAccountLabel();
  const companyId = useUiStore((s) => s.companyId);
  const { accounts } = useCashBankAccounts();
  const banks = accounts.filter((a) => a.kind === "BANK");
  const { filters, setFilters } = useUrlFilters(["account"] as const);
  const [starting, setStarting] = useState(false);
  const query = useQuery({
    queryKey: ["reconciliations", companyId, filters.account],
    queryFn: ({ signal }) => cashBankApi.reconciliations(filters.account || undefined, signal),
  });
  const pager = useTablePager(query.data?.data ?? [], {
    defaultPageSize: 10,
    extractors: {
      closing: (r) => Number(r.statement_closing),
      difference: (r) => Number(r.difference),
    },
  });

  return (
    <div className="min-w-0 space-y-3">
      <PageHeader
        icon={Scale}
        title={t("cb.rec.title")}
        description={t("cb.rec.description")}
        actions={
          <>
            <Can permission="cb.statement.import">
              <Button size="sm" variant="outline" asChild>
                <AppLink href={`/cash-bank/reconciliations/import${filters.account ? `?account=${filters.account}` : ""}`}><FileUp aria-hidden />{t("cb.rec.import")}</AppLink>
              </Button>
            </Can>
            <Can permission="cb.reconcile">
              <Button size="sm" onClick={() => setStarting(true)} data-testid="start-rec"><Plus aria-hidden />{t("cb.rec.start.button")}</Button>
            </Can>
          </>
        }
      />
      <div data-print="hide">
        <NativeSelect className="w-auto" aria-label={t("cb.rec.col.account")} value={filters.account} onChange={(e) => setFilters({ account: e.target.value })}>
          <option value="">{t("cb.tx.allAccounts")}</option>
          {banks.map((a) => <option key={a.id} value={a.id}>{label(a)}</option>)}
        </NativeSelect>
      </div>
      <div className="relative overflow-x-auto rounded-xl border border-border bg-card shadow-[0_1px_2px_0_rgb(0_0_0/0.04)]">
        {query.isPending ? (
          <TableSkeleton columns={6} />
        ) : query.isError ? (
          <ErrorState error={query.error} onRetry={() => query.refetch()} />
        ) : query.data.data.length === 0 ? (
          <EmptyState title={t("cb.rec.empty")} />
        ) : (
          <table className="w-full min-w-[40rem] border-collapse text-sm">
            <caption className="sr-only">{t("cb.rec.title")}</caption>
            <thead className="border-b border-border bg-muted/45">
              <tr>
                <SortableTh sortKey="bank_account_name" pager={pager}>{t("cb.rec.col.account")}</SortableTh>
                <SortableTh sortKey="statement_date" pager={pager}>{t("cb.rec.col.date")}</SortableTh>
                <SortableTh sortKey="closing" pager={pager} align="right">{t("cb.rec.col.closing")}</SortableTh>
                <SortableTh sortKey="difference" pager={pager} align="right">{t("cb.rec.col.difference")}</SortableTh>
                <SortableTh sortKey="status" pager={pager}>{t("cb.rec.col.status")}</SortableTh>
                <SortableTh sortKey="completed_by" pager={pager}>{t("cb.rec.col.completedBy")}</SortableTh>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {pager.pagedItems.map((r) => (
                <tr key={r.id} className="cursor-pointer transition-colors hover:bg-accent/35" onClick={() => router.push(`/cash-bank/reconciliations/${r.id}`)} data-testid={`rec-row-${r.id}`}>
                  <td className="px-3.5 py-2.5"><AppLink href={`/cash-bank/reconciliations/${r.id}`} className="font-medium text-primary hover:underline" onClick={(e) => e.stopPropagation()}>{r.bank_account_name}</AppLink></td>
                  <td className="px-3.5 py-2.5 tabular-nums">{format.date(r.statement_date)}</td>
                  <td className="px-3.5 py-2.5"><AmountText value={r.statement_closing} currency={r.currency} withCode /></td>
                  <td className="px-3.5 py-2.5"><AmountText value={r.difference} currency={r.currency} /></td>
                  <td className="px-3.5 py-2.5"><StatusBadge status={r.status} /></td>
                  <td className="px-3.5 py-2.5">{r.completed_by ? `${r.completed_by} · ${format.dateTime(r.completed_at)}` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {query.isSuccess && query.data.data.length > 0 && (
        <PaginationBar page={pager.page} totalPages={pager.totalPages} totalItems={pager.totalItems} pageSize={pager.pageSize} onPageChange={pager.setPage} onPageSizeChange={pager.setPageSize} />
      )}
      {starting && <StartDialog defaultAccount={filters.account || banks[0]?.id || ""} onClose={() => setStarting(false)} />}
    </div>
  );
}

function StartDialog({ defaultAccount, onClose }: { defaultAccount: string; onClose: () => void }) {
  const t = useTranslations();
  const router = useAppRouter();
  const label = useAccountLabel();
  const describe = useDescribeError();
  const queryClient = useQueryClient();
  const { accounts } = useCashBankAccounts();
  const banks = accounts.filter((a) => a.kind === "BANK");
  const [value, setValue] = useState({ bank_account_id: defaultAccount, statement_date: "", statement_closing: "" });
  const [error, setError] = useState<string | null>(null);
  const currency = banks.find((b) => b.id === value.bank_account_id)?.currency ?? "USD";
  const start = useMutation({
    mutationFn: () => cashBankApi.startReconciliation(value),
    onSuccess: (rec) => {
      void queryClient.invalidateQueries({ queryKey: ["reconciliations"] });
      router.push(`/cash-bank/reconciliations/${rec.id}`);
    },
    onError: (e) => setError(isApiError(e) && e.details[0]?.message ? e.details[0].message : isApiError(e) && e.code === "INVALID_STATE_TRANSITION" ? e.message : describe(e).message),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("cb.rec.start.title")}</DialogTitle>
          <DialogDescription>{t("cb.rec.description")}</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <FormField id="rec-account" label={t("cb.rec.start.account")} required>
            <NativeSelect id="rec-account" value={value.bank_account_id} onChange={(e) => setValue((v) => ({ ...v, bank_account_id: e.target.value }))}>
              {banks.map((a) => <option key={a.id} value={a.id}>{label(a)}</option>)}
            </NativeSelect>
          </FormField>
          <FormField id="rec-date" label={t("cb.rec.start.date")} required>
            <DateInput id="rec-date" value={value.statement_date} onValueChange={(statement_date) => setValue((v) => ({ ...v, statement_date }))} />
          </FormField>
          <FormField id="rec-closing" label={`${t("cb.rec.start.closing")} (${currency})`} required error={error ?? undefined}>
            <AmountInput id="rec-closing" currency={currency} allowNegative value={value.statement_closing} onValueChange={(statement_closing) => setValue((v) => ({ ...v, statement_closing }))} aria-describedby={describedBy("rec-closing", error ?? undefined)} />
          </FormField>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{t("common.cancel")}</Button>
          <Button onClick={() => start.mutate()} disabled={start.isPending || !value.bank_account_id || !value.statement_date || !value.statement_closing}>{t("cb.rec.start.submit")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
