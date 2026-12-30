"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Checkbox } from "@heroui/checkbox";
import clsx from "clsx";

import { ConfirmModal } from "@/components/ConfirmModal";
import { Icon } from "@/components/Icon";
import { PageHeader } from "@/components/PageHeader";
import { EmptyState, QueryState } from "@/components/QueryState";
import { ListSkeleton } from "@/components/Skeletons";
import { StatCards, StatCardsSkeleton } from "@/components/StatCards";
import { useCanConfirmPayment, useRefreshMoney } from "@/hooks/money";
import { api } from "@/lib/api";
import { formatPrice, fullDate } from "@/lib/education";
import { methodLabel } from "@/lib/money";
import { discountText } from "@/lib/payment-month";
import {
  type BatchResult,
  type ReconcileGroup,
  type ReconcileItem,
  type ReconcilePage,
  paymentsCount,
  pickedItems,
  skipReason,
  sumAmounts,
} from "@/lib/reconcile";
import { notify, notifyError } from "@/lib/toast";

const KEY = ["payments", "reconcile"];
// the API takes at most this many payments in one batch
const MAX_BATCH = 500;

type Skipped = { id: string; name: string; reason: string }[];

function groupKey(g: ReconcileGroup): string {
  return g.user_id ?? "unknown";
}

function Row({ item, picked, onPick }: { item: ReconcileItem; picked: boolean; onPick: (on: boolean) => void }) {
  const discount = discountText(item);

  return (
    <li className={clsx("flex items-start gap-3 px-4 py-3 transition-colors", picked && "bg-primary-50/60 dark:bg-primary-50/20")}>
      <Checkbox aria-label={`Выбрать: ${item.student_name}`} className="m-0 mt-0.5 p-0" isSelected={picked} size="md" onValueChange={onPick} />
      <div className="min-w-0 flex-1">
        <div className="flex items-start justify-between gap-3">
          <span className="min-w-0 truncate font-medium">{item.student_name}</span>
          <span className="shrink-0 whitespace-nowrap font-semibold tabular-nums">{formatPrice(item.amount)}</span>
        </div>
        <div className="mt-0.5 text-sm text-default-500">
          {item.cohort_code} · месяц {item.month_no} · {methodLabel(item.method)} · {fullDate(item.paid_at)}
          {discount ? ` · скидка ${discount}` : ""}
        </div>
        {item.note && <div className="mt-0.5 line-clamp-2 text-xs text-default-500">{item.note}</div>}
      </div>
    </li>
  );
}

function Group({
  group,
  open,
  toggle,
  picked,
  pick,
}: {
  group: ReconcileGroup;
  open: boolean;
  toggle: () => void;
  picked: Set<string>;
  pick: (ids: string[], on: boolean) => void;
}) {
  const ids = group.items.map((i) => i.id);
  const chosen = ids.filter((id) => picked.has(id)).length;
  const all = chosen === ids.length;

  return (
    <section className="overflow-hidden rounded-2xl bg-content1">
      <div className="flex items-center gap-1 border-b border-divider px-2 py-1">
        <Checkbox
          aria-label={`Выбрать все оплаты: ${group.user_name}`}
          className="m-0 shrink-0 p-2"
          isIndeterminate={chosen > 0 && !all}
          isSelected={all}
          onValueChange={() => pick(ids, !all)}
        />
        <button
          aria-expanded={open}
          className="flex min-h-12 min-w-0 flex-1 items-center gap-2 rounded-xl px-2 text-left hover:bg-default-100"
          type="button"
          onClick={toggle}
        >
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">{group.user_name}</span>
            <span className="block text-sm text-default-500">
              {paymentsCount(group.count)} · {formatPrice(group.sum)}
              {chosen > 0 && <span className="text-brand-text"> · выбрано {chosen}</span>}
            </span>
          </span>
          <Icon className={clsx("shrink-0 transition-transform", !open && "-rotate-90")} name="chevron-down" size={18} />
        </button>
      </div>
      {open && (
        <ul className="divide-y divide-divider">
          {group.items.map((item) => (
            <Row key={item.id} item={item} picked={picked.has(item.id)} onPick={(on) => pick([item.id], on)} />
          ))}
        </ul>
      )}
    </section>
  );
}

function SkippedPanel({ skipped, onClose }: { skipped: Skipped; onClose: () => void }) {
  return (
    <div className="mb-4 rounded-2xl border border-warning-200 bg-warning-50 p-4 dark:border-warning-100" role="status">
      <div className="flex items-start justify-between gap-3">
        <p className="font-medium text-warning-800 dark:text-warning">Не подтверждено: {paymentsCount(skipped.length)}</p>
        <Button isIconOnly aria-label="Скрыть" size="sm" variant="light" onPress={onClose}>
          <Icon name="x" size={16} />
        </Button>
      </div>
      <ul className="mt-2 space-y-1 text-sm">
        {skipped.map((s) => (
          <li key={s.id}>
            <span className="font-medium">{s.name}</span> <span className="text-default-600">— {s.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function ReconcilePage() {
  const canConfirm = useCanConfirmPayment();
  const refreshMoney = useRefreshMoney();
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [toggled, setToggled] = useState<Set<string>>(new Set());
  const [asking, setAsking] = useState(false);
  const [skipped, setSkipped] = useState<Skipped>([]);

  const query = useQuery({
    queryKey: KEY,
    queryFn: () => api<ReconcilePage>("/api/v1/payments/reconcile"),
    enabled: canConfirm,
  });
  const groups = useMemo(() => query.data?.groups ?? [], [query.data]);
  // a row confirmed or gone after a refetch drops out of the selection
  const chosen = useMemo(() => pickedItems(groups, picked), [groups, picked]);
  const chosenSum = sumAmounts(chosen.map((i) => i.amount));
  const tooMany = chosen.length > MAX_BATCH;

  const confirm = useMutation({
    mutationFn: (items: ReconcileItem[]) =>
      api<BatchResult>("/api/v1/payments/confirm-batch", {
        method: "POST",
        body: { items: items.map((i) => ({ id: i.id, version: i.version })) },
      }),
    onSuccess: (res, items) => {
      const names = new Map(items.map((i) => [i.id, i.student_name]));

      notify(res.confirmed.length ? `Подтверждено: ${paymentsCount(res.confirmed.length)} · ${formatPrice(res.confirmed_sum)}` : "Ничего не подтверждено");
      setSkipped(res.skipped.map((s) => ({ id: s.id, name: names.get(s.id) ?? "Оплата", reason: skipReason(s.reason) })));
      setPicked(new Set());
      setAsking(false);
    },
    onError: (e) => {
      setAsking(false);
      notifyError(e);
    },
    onSettled: () => {
      void refreshMoney();
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });

  if (!canConfirm) return <p className="rounded-xl bg-content1 p-6 text-default-600">У вас нет доступа к этому разделу.</p>;

  const pick = (ids: string[], on: boolean) =>
    setPicked((cur) => {
      const next = new Set(cur);

      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }

      return next;
    });
  // one group opens by itself; with several, each opens on a tap
  const isOpen = (g: ReconcileGroup) => (groups.length === 1) !== toggled.has(groupKey(g));
  const toggle = (g: ReconcileGroup) =>
    setToggled((cur) => {
      const next = new Set(cur);

      if (!next.delete(groupKey(g))) next.add(groupKey(g));

      return next;
    });
  const label = `Подтвердить выбранные (${chosen.length}) · ${formatPrice(chosenSum)}`;

  return (
    <>
      <PageHeader
        actions={
          <Button as={Link} href="/payments" startContent={<Icon name="chevron-left" size={18} />} variant="flat">
            К оплатам
          </Button>
        }
        title="Сверка"
      />
      <p className="-mt-2 mb-4 max-w-2xl text-sm text-default-500">
        Оплаты, которые ждут подтверждения, по сотрудникам, принявшим их. Сверьте с чеками и подтвердите — после этого оплата идёт в доход.
      </p>

      {query.data ? (
        <StatCards
          stats={[
            { label: "Ждут подтверждения", value: formatPrice(query.data.sum), hint: paymentsCount(query.data.count), tone: "warning" },
            { label: "Сотрудников", value: String(groups.length), hint: query.data.truncated ? "показаны первые 2000 оплат" : undefined },
          ]}
        />
      ) : (
        <StatCardsSkeleton count={2} />
      )}

      {skipped.length > 0 && <SkippedPanel skipped={skipped} onClose={() => setSkipped([])} />}

      <QueryState
        empty={<EmptyState hint="Новые оплаты появятся здесь, когда их внесут." title="Все оплаты подтверждены" />}
        isEmpty={(d) => d.groups.length === 0}
        query={query}
        skeleton={<ListSkeleton cols={4} />}
      >
        {() => (
          <>
            <div className="space-y-4">
              {groups.map((g) => (
                <Group key={groupKey(g)} group={g} open={isOpen(g)} picked={picked} pick={pick} toggle={() => toggle(g)} />
              ))}
            </div>
            <div className="sticky bottom-[calc(4.75rem+env(safe-area-inset-bottom))] z-20 mt-4 md:bottom-4">
              <div className="flex flex-col gap-2 rounded-2xl border border-[var(--hairline)] bg-content1/90 p-3 shadow-lg backdrop-blur-xl sm:flex-row sm:items-center sm:justify-between">
                <span className="px-1 text-sm text-default-500">
                  {tooMany ? `За раз — не больше ${MAX_BATCH} оплат` : chosen.length ? `Выбрано: ${paymentsCount(chosen.length)}` : "Отметьте оплаты, чеки которых проверили"}
                </span>
                <Button
                  className="w-full sm:w-auto"
                  color="primary"
                  isDisabled={chosen.length === 0 || tooMany}
                  startContent={<Icon name="check" size={18} />}
                  onPress={() => setAsking(true)}
                >
                  {label}
                </Button>
              </div>
            </div>
          </>
        )}
      </QueryState>

      {asking && (
        <ConfirmModal
          confirmLabel="Подтвердить"
          isLoading={confirm.isPending}
          isOpen
          title="Подтвердить оплаты"
          onClose={() => setAsking(false)}
          onConfirm={() => confirm.mutate(chosen)}
        >
          {paymentsCount(chosen.length)} на {formatPrice(chosenSum)} станут подтверждёнными и пойдут в доход. Снять подтверждение можно потом по одной оплате.
        </ConfirmModal>
      )}
    </>
  );
}
