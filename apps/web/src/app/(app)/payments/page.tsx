"use client";

import { FilterInput } from "@/components/FilterInput";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useMutation, keepPreviousData, useQuery } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Chip } from "@heroui/chip";
import { Drawer, DrawerBody, DrawerContent, DrawerFooter, DrawerHeader } from "@heroui/drawer";
import { SheetHandle } from "@/components/SheetHandle";
import clsx from "clsx";


import { ConfirmModal } from "@/components/ConfirmModal";
import { ContactButtons } from "@/components/ContactButtons";
import { ExportButton } from "@/components/ExportButton";
import { Icon } from "@/components/Icon";
import { MonthStates } from "@/components/MonthStates";
import { LoadingButton } from "@/components/LoadingButton";
import { PageHeader } from "@/components/PageHeader";
import { Pager } from "@/components/Pager";
import { EmptyState, QueryState } from "@/components/QueryState";
import { RowMenu } from "@/components/RowMenu";
import { Segmented } from "@/components/Segmented";
import { SelectField } from "@/components/SelectField";
import { Bone, ListSkeleton } from "@/components/Skeletons";
import { StatCards, StatCardsSkeleton } from "@/components/StatCards";
import { useCanConfirmPayment, useCanPay, useRefreshMoney, useSeesPayments } from "@/hooks/money";
import { useBranches, useMe } from "@/hooks/queries";
import { api } from "@/lib/api";
import { useBrowserValue } from "@/lib/client-store";
import { useUrlState } from "@/hooks/url-state";
import { blocks, COHORT_STATES, debtorParams, debtorsSummary, firstUnpaidMonth, followupChip, groupTitle, WORK_FILTERS } from "@/lib/debtors";
import { formatPrice, fullDate, todayIso } from "@/lib/education";
import { telHref } from "@/lib/format";
import { cohortChoices, methodLabel, monthOf, monthOptions, PAYMENT_METHODS, PAYMENT_STATUSES, paymentTone } from "@/lib/money";
import type { DebtorRow, DebtorsPage, PaymentRow, PaymentsPage } from "@/lib/money-types";
import type { DueMonth } from "@/lib/payment-month";
import { debtLines, discountText } from "@/lib/payment-month";
import { useSubmit } from "@/lib/submit";
import { notify, notifyError } from "@/lib/toast";
import { useOverlayMotion } from "@/lib/motion";
import { lazyModal } from "@/lib/lazy-modal";

const FollowupModal = lazyModal(() => import("./FollowupModal").then((m) => m.FollowupModal));
const PaymentFormModal = lazyModal(() => import("./PaymentFormModal").then((m) => m.PaymentFormModal));

const PAGE_SIZE = 25;
// the debtors are grouped by cohort: a bigger page keeps a group in one piece
const DEBTOR_PAGE_SIZE = 100;
type Tab = "payments" | "debtors";
type Filters = {
  q: string;
  status: string | null;
  method: string | null;
  month: string | null;
  branch: string | null;
  cohort: string | null;
  /** debtors: which cohorts (active by default) and what the manager did about the debt */
  state: string;
  work: string;
};
const NO_FILTERS: Filters = { q: "", status: null, method: null, month: null, branch: null, cohort: null, state: "active", work: "all" };
// the debtors filters live in the address (like the other list filters)
const DEBTOR_URL: { cohort: string | null; state: string; work: string } = { cohort: null, state: "active", work: "all" };

function FilterFields({ filters, set, debtors }: { filters: Filters; set: (f: Filters) => void; debtors: boolean }) {
  const { data: me } = useMe();
  const { data: branches = [] } = useBranches();
  const { data: cohorts = [] } = useQuery({
    queryKey: ["debtor-cohorts", filters.branch],
    queryFn: () =>
      api<{ id: string; code: string; course_name: string }[]>("/api/v1/payments/debtors/cohort-options", {
        params: { branch_id: filters.branch ?? undefined },
      }),
    enabled: debtors,
  });

  return (
    <>
      {!debtors && (
        <>
          <SelectField filter
            allLabel="Любой статус"
            className="md:w-44"
            label="Статус"
            options={PAYMENT_STATUSES.map((s) => ({ key: s, label: s }))}
            value={filters.status}
            onChange={(status) => set({ ...filters, status })}
          />
          <SelectField filter
            allLabel="Любой способ"
            className="md:w-44"
            label="Способ"
            options={PAYMENT_METHODS.map((m) => ({ key: m.key, label: m.label }))}
            value={filters.method}
            onChange={(method) => set({ ...filters, method })}
          />
          <SelectField filter
            allLabel="Любой месяц"
            className="md:w-48"
            label="Месяц оплаты"
            options={monthOptions(monthOf(todayIso()), 12, 0)}
            value={filters.month}
            onChange={(month) => set({ ...filters, month })}
          />
        </>
      )}
      {!me?.branch && (
        <SelectField filter
          allLabel="Все филиалы"
          className="md:w-48"
          label="Филиал"
          options={branches.map((b) => ({ key: b.id, label: b.name }))}
          value={filters.branch}
          onChange={(branch) => set({ ...filters, branch, cohort: null })}
        />
      )}
      {debtors && (
        <SelectField filter
          className="md:w-44"
          label="Потоки"
          options={COHORT_STATES.map((s) => ({ key: s.key, label: s.label }))}
          value={filters.state}
          onChange={(state) => set({ ...filters, state: state ?? "active" })}
        />
      )}
      {debtors && (
        <SelectField filter
          allLabel="Все"
          className="md:w-52"
          label="Статус работы"
          options={WORK_FILTERS.map((s) => ({ key: s.key, label: s.label }))}
          value={filters.work === "all" ? null : filters.work}
          onChange={(work) => set({ ...filters, work: work ?? "all" })}
        />
      )}
      {debtors && (
        <SelectField filter
          allLabel="Все потоки"
          className="md:w-56"
          label="Поток"
          options={cohortChoices(cohorts)}
          value={filters.cohort}
          onChange={(cohort) => set({ ...filters, cohort })}
        />
      )}
    </>
  );
}

function StatusChip({ status }: { status: string }) {
  return (
    <Chip color={paymentTone(status)} size="sm" variant="flat">
      {status}
    </Chip>
  );
}

function Phone({ value }: { value: string | null }) {
  return value ? (
    <a className="text-brand-text" href={telHref(value)}>
      {value}
    </a>
  ) : null;
}

type Actions = {
  busy: string | null;
  canConfirm: boolean;
  confirm: (p: PaymentRow) => void;
  unconfirm: (p: PaymentRow) => void;
  edit: (p: PaymentRow) => void;
  remove: (p: PaymentRow) => void;
};

function RowActions({ p, canPay, a }: { p: PaymentRow; canPay: boolean; a: Actions }) {
  const pending = p.status === "ожидает";
  // without the right to confirm, a pending payment waits for someone who has it (the «Сверка»)
  const waits = pending && !a.canConfirm && <span className="whitespace-nowrap text-xs text-default-500">ждёт подтверждения</span>;

  if (!canPay) return waits ? <div className="flex justify-end">{waits}</div> : null;

  // a confirmed payment has one action, taking the confirmation back
  if (!pending && !a.canConfirm) return null;

  return (
    <div className="flex items-center justify-end gap-1">
      {waits}
      {pending && a.canConfirm && (
        <LoadingButton
          color="primary"
          isLoading={a.busy === p.id}
          size="sm"
          startContent={<Icon name="check" size={16} />}
          variant="flat"
          onPress={() => a.confirm(p)}
        >
          Подтвердить
        </LoadingButton>
      )}
      <RowMenu
        actions={
          pending
            ? [
                { key: "edit", label: "Изменить", icon: "edit" },
                { key: "delete", label: "Удалить", icon: "trash", danger: true },
              ]
            : [{ key: "unconfirm", label: "Снять подтверждение", icon: "ban" }]
        }
        label={`Действия с оплатой: ${p.student_name}`}
        onAction={(k) => (k === "edit" ? a.edit(p) : k === "delete" ? a.remove(p) : a.unconfirm(p))}
      />
    </div>
  );
}

function PaymentsList({ rows, canPay, a }: { rows: PaymentRow[]; canPay: boolean; a: Actions }) {
  return (
    <>
      <div className="hidden overflow-x-auto rounded-2xl bg-content1 md:block">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-divider text-xs text-default-500">
            <tr>
              <th className="px-4 py-3 font-medium">Дата</th>
              <th className="px-4 py-3 font-medium">Студент</th>
              <th className="px-4 py-3 font-medium">Поток</th>
              <th className="px-4 py-3 font-medium">Месяц</th>
              <th className="px-4 py-3 font-medium">Сумма</th>
              <th className="px-4 py-3 font-medium">Скидка</th>
              <th className="px-4 py-3 font-medium">Способ</th>
              <th className="px-4 py-3 font-medium">Статус</th>
              <th className="px-4 py-3 text-right font-medium" />
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => (
              <tr key={p.id} className="border-b border-divider last:border-0 hover:bg-default-50">
                <td className="whitespace-nowrap px-4 py-3 text-default-600">{fullDate(p.paid_at)}</td>
                <td className="px-4 py-3 font-medium">
                  <Link className="hover:text-brand-text" href={`/students/${p.student_id}`}>
                    {p.student_name}
                  </Link>
                </td>
                <td className="px-4 py-3">
                  <Link className="text-brand-text" href={`/cohorts/${p.cohort_id}`}>
                    {p.cohort_code}
                  </Link>
                  {p.enrollment_removed && <div className="text-xs text-default-500">студент удалён из потока</div>}
                </td>
                <td className="px-4 py-3">{p.month_no}</td>
                <td className="whitespace-nowrap px-4 py-3 font-medium">{formatPrice(p.amount)}</td>
                <td className="whitespace-nowrap px-4 py-3 text-default-600">{discountText(p) ?? "—"}</td>
                <td className="px-4 py-3">{methodLabel(p.method)}</td>
                <td className="px-4 py-3">
                  <StatusChip status={p.status} />
                </td>
                <td className="px-3 py-2">
                  <RowActions a={a} canPay={canPay} p={p} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul data-rows className="space-y-3 md:hidden">
        {rows.map((p) => (
          <li key={p.id} className="rounded-2xl bg-content1 p-4">
            <div className="flex items-start justify-between gap-2">
              <Link className="min-w-0 truncate font-medium" href={`/students/${p.student_id}`}>
                {p.student_name}
              </Link>
              <StatusChip status={p.status} />
            </div>
            <div className="mt-1 text-sm text-default-500">
              <Link className="text-brand-text" href={`/cohorts/${p.cohort_id}`}>
                {p.cohort_code}
              </Link>{" "}
              · месяц {p.month_no} · {methodLabel(p.method)}
              {p.enrollment_removed && <div className="text-xs">студент удалён из потока</div>}
            </div>
            <div className="mt-2 flex items-center justify-between gap-2">
              <div>
                <div className="font-semibold">{formatPrice(p.amount)}</div>
                <div className="text-xs text-default-500">
                  {fullDate(p.paid_at)}
                  {discountText(p) ? ` · скидка ${discountText(p)}` : ""}
                </div>
              </div>
              <RowActions a={a} canPay={canPay} p={p} />
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

function DebtLines({ due }: { due: DueMonth[] }) {
  return (
    <>
      {debtLines(due).map((line) => (
        <div key={line} className={clsx("mt-0.5 text-xs", line.startsWith("Ожидает") ? "text-warning-700 dark:text-warning" : "text-danger")}>
          {line}
        </div>
      ))}
    </>
  );
}

function RowChip({ d }: { d: DebtorRow }) {
  const chip = followupChip(d.followup, d.work_state);

  if (!chip) return null;

  return (
    <Chip color={chip.tone} size="sm" title={d.followup?.note ?? undefined} variant="flat">
      {chip.text}
    </Chip>
  );
}

type DebtorActions = { canPay: boolean; onPay: (d: DebtorRow) => void; onFollowup: (d: DebtorRow) => void };

function DebtorButtons({ d, a, compact }: { d: DebtorRow; a: DebtorActions; compact?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <ContactButtons compact={compact} phone={d.phone} />
      {a.canPay && (
        <Button size="sm" startContent={<Icon name="check" size={16} />} variant="flat" onPress={() => a.onFollowup(d)}>
          Отметить звонок
        </Button>
      )}
      {a.canPay && (
        <Button color="primary" size="sm" startContent={<Icon name="payments" size={16} />} variant="flat" onPress={() => a.onPay(d)}>
          Внести оплату
        </Button>
      )}
    </div>
  );
}

function DebtorsList({ page, a }: { page: DebtorsPage; a: DebtorActions }) {
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const toggle = (id: string) =>
    setClosed((cur) => {
      const next = new Set(cur);

      if (!next.delete(id)) next.add(id);

      return next;
    });

  return (
    <div className="space-y-4">
      {blocks(page.items, page.groups).map(({ group, rows }) => {
        const open = !closed.has(group.cohort_id);

        return (
          <section key={group.cohort_id} className="overflow-hidden rounded-2xl bg-content1">
            <div className="flex items-center justify-between gap-2 border-b border-divider px-2 py-1">
              <button
                aria-expanded={open}
                className="flex min-h-12 min-w-0 flex-1 items-center gap-2 rounded-xl px-2 text-left text-sm font-medium hover:bg-default-100"
                type="button"
                onClick={() => toggle(group.cohort_id)}
              >
                <Icon className={clsx("shrink-0 transition-transform", !open && "-rotate-90")} name="chevron-down" size={18} />
                <span className="min-w-0">{groupTitle(group)}</span>
              </button>
              <Link className="shrink-0 px-2 text-xs text-brand-text" href={`/cohorts/${group.cohort_id}`}>
                Поток
              </Link>
            </div>
            {open && (
              <>
                <div className="hidden overflow-x-auto md:block">
                  <table className="w-full text-left text-sm">
                    <thead className="border-b border-divider text-xs text-default-500">
                      <tr>
                        <th className="px-4 py-3 font-medium">Студент</th>
                        <th className="px-4 py-3 font-medium">Месяцы</th>
                        <th className="px-4 py-3 font-medium">Должен был</th>
                        <th className="px-4 py-3 font-medium">Оплачено</th>
                        <th className="px-4 py-3 font-medium">Долг</th>
                        <th className="px-4 py-3 font-medium">Работа</th>
                        <th className="px-4 py-3 text-right font-medium" />
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((d) => (
                        <tr key={d.enrollment_id} className="border-b border-divider last:border-0 hover:bg-default-50">
                          <td className="px-4 py-3 font-medium">
                            <Link className="hover:text-brand-text" href={`/students/${d.student_id}`}>
                              {d.student_name}
                            </Link>
                            <div className="text-xs font-normal">
                              <Phone value={d.phone} />
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <MonthStates states={d.month_states ?? []} />
                            <DebtLines due={d.due_months ?? []} />
                          </td>
                          <td className="whitespace-nowrap px-4 py-3">{formatPrice(d.expected)}</td>
                          <td className="whitespace-nowrap px-4 py-3">{formatPrice(d.paid)}</td>
                          <td className="whitespace-nowrap px-4 py-3 font-semibold text-danger">{formatPrice(d.debt)}</td>
                          <td className="px-4 py-3">
                            <RowChip d={d} />
                          </td>
                          <td className="px-3 py-2">
                            <div className="flex justify-end">
                              <DebtorButtons a={a} compact d={d} />
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <ul data-rows className="divide-y divide-divider md:hidden">
                  {rows.map((d) => (
                    <li key={d.enrollment_id} className="p-4">
                      <div className="flex items-start justify-between gap-2">
                        <Link className="min-w-0 truncate font-medium" href={`/students/${d.student_id}`}>
                          {d.student_name}
                        </Link>
                        <span className="shrink-0 font-semibold text-danger">{formatPrice(d.debt)}</span>
                      </div>
                      <MonthStates className="mt-1" states={d.month_states ?? []} />
                      <DebtLines due={d.due_months ?? []} />
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
                        <Phone value={d.phone} />
                        <RowChip d={d} />
                      </div>
                      <div className="mt-3">
                        <DebtorButtons a={a} d={d} />
                      </div>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </section>
        );
      })}
    </div>
  );
}

export default function PaymentsPage() {
  const overlayMotion = useOverlayMotion();
  const sees = useSeesPayments();
  const canPay = useCanPay();
  const canConfirm = useCanConfirmPayment();
  const refresh = useRefreshMoney();
  // the dashboard links here with ?tab=debtors; a pick on the page wins
  const urlTab = useBrowserValue<Tab>(() => (new URLSearchParams(window.location.search).get("tab") === "debtors" ? "debtors" : "payments"), "payments", "ilm-payments-tab");
  const [picked, setTab] = useState<Tab | null>(null);
  const tab = picked ?? urlTab;
  // the dashboard links here with ?status=ожидает; a pick on the page wins
  const urlStatus = useBrowserValue<string | null>(() => new URLSearchParams(window.location.search).get("status"), null, "ilm-payments-status");
  const [pickedFilters, setFilters] = useState<Filters | null>(null);
  const [{ cohort, state, work }, setUrl] = useUrlState(DEBTOR_URL);
  const filters = useMemo<Filters>(
    () => ({ ...(pickedFilters ?? { ...NO_FILTERS, status: PAYMENT_STATUSES.find((s) => s === urlStatus) ?? null }), cohort, state, work }),
    [pickedFilters, urlStatus, cohort, state, work],
  );
  const [page, setPage] = useState(1);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [form, setForm] = useState<{ payment: PaymentRow | null; enrollmentId: string | null; month?: number | null } | null>(null);
  const [following, setFollowing] = useState<DebtorRow | null>(null);
  const [removing, setRemoving] = useState<PaymentRow | null>(null);
  const debtors = tab === "debtors";

  const list = useQuery({
    queryKey: ["payments", filters, page],
    queryFn: () =>
      api<PaymentsPage>("/api/v1/payments", {
        params: {
          q: filters.q.trim() || undefined,
          status: filters.status ?? undefined,
          method: filters.method ?? undefined,
          month: filters.month ?? undefined,
          branch_id: filters.branch ?? undefined,
          page: String(page),
          page_size: String(PAGE_SIZE),
        },
      }),
    placeholderData: keepPreviousData,
    enabled: sees && !debtors,
  });
  const owed = useQuery({
    queryKey: ["debtors", filters.q, filters.branch, filters.cohort, filters.state, filters.work, page],
    queryFn: () =>
      api<DebtorsPage>("/api/v1/payments/debtors", {
        params: { ...debtorParams(filters), page: String(page), page_size: String(DEBTOR_PAGE_SIZE) },
      }),
    placeholderData: keepPreviousData,
    enabled: sees && debtors,
  });

  const [busy, setBusy] = useState<string | null>(null);
  const setStatus = useMutation({
    mutationFn: ({ p, to }: { p: PaymentRow; to: "confirm" | "unconfirm" }) => {
      setBusy(p.id);

      return api(`/api/v1/payments/${p.id}/${to}`, { method: "POST", version: p.version });
    },
    onSuccess: (_, { to }) => notify(to === "confirm" ? "Оплата подтверждена" : "Подтверждение снято"),
    onError: notifyError,
    onSettled: () => {
      setBusy(null);
      void refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (p: PaymentRow) => api(`/api/v1/payments/${p.id}`, { method: "DELETE" }),
    onSuccess: () => {
      notify("Оплата удалена");
      setRemoving(null);
    },
    onError: (e) => {
      setRemoving(null);
      notifyError(e);
    },
    onSettled: () => void refresh(),
  });
  const confirmRemove = useSubmit(() => (removing ? remove.mutateAsync(removing) : Promise.resolve()));

  if (!sees) return <p className="rounded-xl bg-content1 p-6 text-default-600">У вас нет доступа к этому разделу.</p>;

  const set = (next: Filters) => {
    setFilters(next);
    setUrl({ cohort: next.cohort, state: next.state, work: next.work });
    setPage(1);
  };
  const actions: Actions = {
    busy,
    canConfirm,
    confirm: (p) => setStatus.mutate({ p, to: "confirm" }),
    unconfirm: (p) => setStatus.mutate({ p, to: "unconfirm" }),
    edit: (p) => setForm({ payment: p, enrollmentId: null }),
    remove: setRemoving,
  };
  const activeFilters = debtors
    ? [filters.branch, filters.cohort, filters.state !== "active", filters.work !== "all"].filter(Boolean).length
    : [filters.status, filters.method, filters.month, filters.branch].filter(Boolean).length;
  const filtered = activeFilters > 0 || !!filters.q.trim();
  const summary = list.data?.summary;
  const addButton = canPay && (
    <Button color="primary" startContent={<Icon name="plus" size={18} />} onPress={() => setForm({ payment: null, enrollmentId: null })}>
      Оплата
    </Button>
  );

  return (
    <>
      <PageHeader
        actions={
          <>
            <ExportButton
              params={debtors ? debtorParams(filters) : {
                q: filters.q.trim(),
                status: filters.status,
                method: filters.method,
                month: filters.month,
                branch_id: filters.branch,
              }}
              path={debtors ? "/api/v1/payments/debtors/export" : "/api/v1/payments/export"}
            />
            <ExportButton
              alwaysLabel
              label="По потокам"
              params={{
                branch_id: filters.branch ?? undefined,
                cohort_id: filters.cohort ?? undefined,
                state: filters.state === "active" ? undefined : filters.state,
              }}
              path="/api/v1/payments/by-cohort/export"
            />
            {canConfirm && (
              <Button as={Link} color="warning" href="/payments/reconcile" startContent={<Icon name="check" size={18} />} variant="flat">
                Сверка
              </Button>
            )}
            {addButton}
          </>
        }
        title="Оплаты"
      />

      {debtors ? (
        owed.data ? (
          <p className="mb-4 rounded-2xl bg-content1 px-4 py-3 text-sm font-semibold" data-summary>
            {debtorsSummary(owed.data.total, owed.data.total_debt, owed.data.groups.length)}
          </p>
        ) : (
          <Bone className="mb-4 h-11 w-full rounded-2xl md:w-96" />
        )
      ) : summary ? (
        <StatCards
          stats={[
            {
              label: "Подтверждено",
              value: formatPrice(summary.confirmed),
              hint: `оплат: ${summary.confirmed_count}${Number(summary.confirmed_discount) > 0 ? ` · скидки ${formatPrice(summary.confirmed_discount)}` : ""}`,
              tone: "success",
            },
            { label: "Ожидает подтверждения", value: formatPrice(summary.pending), hint: `оплат: ${summary.pending_count}`, tone: "warning" },
            { label: "Транзакций", value: String(summary.count) },
          ]}
        />
      ) : (
        <StatCardsSkeleton count={3} />
      )}

      <Segmented
        className="mb-4"
        label="Раздел оплат"
        options={[
          { key: "payments", label: "Оплаты" },
          { key: "debtors", label: "Должники" },
        ]}
        value={tab}
        onChange={(t) => {
          setTab(t);
          setPage(1);
        }}
      />

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <FilterInput
          className="flex-1 md:max-w-xs md:flex-none"
          isClearable
          placeholder="Поиск: студент, телефон, поток"
          startContent={<Icon name="search" size={18} />}
          value={filters.q}
          onClear={() => set({ ...filters, q: "" })}
          onValueChange={(q) => set({ ...filters, q })}
        />
        <div className="hidden flex-wrap gap-3 md:flex">
          <FilterFields debtors={debtors} filters={filters} set={set} />
        </div>
        <Button className="h-12 md:hidden" startContent={<Icon name="filter" size={18} />} color="primary" variant="flat" onPress={() => setFiltersOpen(true)}>
          Фильтры{activeFilters ? ` · ${activeFilters}` : ""}
        </Button>
      </div>

      {debtors ? (
        <QueryState
          empty={
            <EmptyState
              hint={filtered ? "Измените поиск или фильтры." : undefined}
              title={filtered ? "Должников не найдено" : "Должников нет"}
            />
          }
          isEmpty={(d) => d.items.length === 0}
          query={owed}
          skeleton={<ListSkeleton cols={7} />}
        >
          {(d) => (
            <>
              <DebtorsList
                a={{
                  canPay,
                  onPay: (x) => setForm({ payment: null, enrollmentId: x.enrollment_id, month: firstUnpaidMonth(x.due_months) }),
                  onFollowup: setFollowing,
                }}
                page={d}
              />
              <Pager page={page} pageSize={DEBTOR_PAGE_SIZE} total={d.total} onChange={setPage} />
            </>
          )}
        </QueryState>
      ) : (
        <QueryState
          empty={
            <EmptyState
              action={canPay && !filtered ? addButton : undefined}
              hint={filtered ? "Измените поиск или фильтры." : undefined}
              title={filtered ? "Оплат не найдено" : "Оплат пока нет"}
            />
          }
          isEmpty={(d) => d.items.length === 0}
          query={list}
          skeleton={<ListSkeleton cols={8} />}
        >
          {(d) => (
            <>
              <PaymentsList a={actions} canPay={canPay} rows={d.items} />
              <Pager page={page} pageSize={PAGE_SIZE} total={d.total} onChange={setPage} />
            </>
          )}
        </QueryState>
      )}

      <Drawer isOpen={filtersOpen} motionProps={overlayMotion} placement="bottom" onOpenChange={setFiltersOpen}>
        <DrawerContent>
          {(close) => (
            <>
              <SheetHandle onBackdrop={close} onClose={close} />
              <DrawerHeader>Фильтры</DrawerHeader>
              <DrawerBody className="gap-3">
                <FilterFields debtors={debtors} filters={filters} set={set} />
              </DrawerBody>
              <DrawerFooter>
                <Button variant="light" onPress={() => set({ ...NO_FILTERS, q: filters.q })}>
                  Сбросить
                </Button>
                <Button color="primary" onPress={close}>
                  Показать
                </Button>
              </DrawerFooter>
            </>
          )}
        </DrawerContent>
      </Drawer>

      {form && <PaymentFormModal enrollmentId={form.enrollmentId} month={form.month} payment={form.payment} onClose={() => setForm(null)} />}
      {following && <FollowupModal row={following} onClose={() => setFollowing(null)} />}
      {removing && (
        <ConfirmModal
          confirmLabel="Удалить"
          danger
          isLoading={remove.isPending}
          isOpen
          title="Удалить оплату"
          onClose={() => setRemoving(null)}
          onConfirm={() => confirmRemove()}
        >
          Оплата {removing.student_name} за месяц {removing.month_no} на {formatPrice(removing.amount)} будет удалена. Подтверждённую
          оплату удалить нельзя.
        </ConfirmModal>
      )}
    </>
  );
}
