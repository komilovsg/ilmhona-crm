"use client";

import { Fragment, useState } from "react";
import Link from "next/link";
import clsx from "clsx";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Checkbox } from "@heroui/checkbox";
import { Chip } from "@heroui/chip";
import { Tooltip } from "@heroui/tooltip";
import { Dropdown, DropdownItem, DropdownMenu, DropdownTrigger } from "@heroui/dropdown";
import { useMenu } from "@/components/useMenu";



import { AppModal } from "@/components/AppModal";
import { ConfirmModal } from "@/components/ConfirmModal";
import { ExpelRejectModal, type RejectTarget } from "@/components/ExpelRequestsPanel";
import { ExportButton } from "@/components/ExportButton";
import { Icon } from "@/components/Icon";
import { MonthStates } from "@/components/MonthStates";
import { EmptyState, QueryState } from "@/components/QueryState";
import { ListSkeleton } from "@/components/Skeletons";
import { ReviewChip } from "@/components/ReviewChip";
import { PersonStatus } from "@/components/StatusChip";
import { useExpelDecision, useIsInstructor, useRefreshEducation } from "@/hooks/education";
import { useCanPay, useSeesPayments } from "@/hooks/money";
import { api } from "@/lib/api";
import { errorText } from "@/lib/api-errors";
import { telHref } from "@/lib/format";
import { ENROLLMENT_STATUSES, EXPELLED, expelledLast, formatPrice, fullDate, todayIso } from "@/lib/education";
import type { CohortPayments } from "@/lib/money-types";
import { NOT_PAYING, NOT_PAYING_LABEL, payerBody, payerKey, priced, studentFunding, withDonors } from "@/lib/funding";
import { useSubmit } from "@/lib/submit";
import { notify, notifyError } from "@/lib/toast";
import type { CohortRow, EnrollmentRow } from "@/lib/types";
import { useOverlayMotion } from "@/lib/motion";
import { lazyModal } from "@/lib/lazy-modal";
import { NO_WHY, RemoveReason, whyBody, whyReady } from "./RemoveReason";
import { RemovedList } from "./RemovedList";

const EnrollModal = lazyModal(() => import("./modals").then((m) => m.EnrollModal));
const NewStudentModal = lazyModal(() => import("@/components/NewStudentModal").then((m) => m.NewStudentModal));
const EnrollDateModal = lazyModal(() => import("@/components/EnrollDateModal").then((m) => m.EnrollDateModal));
const BulkEnrollDateModal = lazyModal(() => import("./BulkEnrollDateModal").then((m) => m.BulkEnrollDateModal));
const PaymentFormModal =lazyModal(() => import("../../payments/PaymentFormModal").then((m) => m.PaymentFormModal));

function StatusMenu({ row, onPick }: { row: EnrollmentRow; onPick: (status: string) => void }) {
  const overlayMotion = useOverlayMotion();
  const menu = useMenu(onPick);

  return (
    <Dropdown {...menu.dropdown} motionProps={overlayMotion} placement="bottom-end">
      <DropdownTrigger>
        <Button aria-label={`Статус: ${row.student_name}`} endContent={<Icon name="chevron-right" size={14} className="rotate-90" />} size="sm" color="primary" variant="flat">
          {row.status}
        </Button>
      </DropdownTrigger>
      <DropdownMenu
        aria-label="Статус зачисления"
        disabledKeys={[row.status]}
        onAction={menu.onAction}
      >
        {ENROLLMENT_STATUSES.map((s) => (
          <DropdownItem key={s}>{s}</DropdownItem>
        ))}
      </DropdownMenu>
    </Dropdown>
  );
}

const SELF = "__self__";

type Skipped = { id: string; student_name: string; code: string };

// why the bulk removal left a row, in fewer words than the single removal's error
const SKIP_WHY: Record<string, string> = {
  already_removed: "уже убран из потока",
  enrollment_not_yours: "добавлен не вами",
  enrollment_has_records: "есть оплаты, отметки или статус от менеджера — обратитесь к менеджеру",
};

/** «Платит сам» ↔ «Не платит» ↔ «Донор: X» of one student (a paid cohort: the first two; a mixed
 * one: all; a donor cohort: another donor only). */
function FundingMenu({ row, cohort, onPick }: { row: EnrollmentRow; cohort: CohortRow; onPick: (payer: string | null) => void }) {
  const overlayMotion = useOverlayMotion();
  const menu = useMenu((key: string) => onPick(key === SELF ? null : key));
  const options = [
    ...(priced(cohort.funding)
      ? [
          { key: SELF, label: "Платит сам" },
          { key: NOT_PAYING, label: NOT_PAYING_LABEL },
        ]
      : []),
    ...(withDonors(cohort.funding)
      ? cohort.donors.filter((d) => !d.archived || d.id === row.donor_id).map((d) => ({ key: d.id, label: `Донор: ${d.name}` }))
      : []),
  ];
  const label = studentFunding(cohort.funding, row.donor_id, cohort.donors, row.not_paying);

  return (
    <Dropdown {...menu.dropdown} motionProps={overlayMotion} placement="bottom-end">
      <DropdownTrigger>
        <Button aria-label={`Кто платит: ${row.student_name}`} className="max-w-full" size="sm" variant="light">
          <span className="truncate">{label}</span>
        </Button>
      </DropdownTrigger>
      <DropdownMenu aria-label="Кто платит" disabledKeys={[payerKey(row.donor_id, row.not_paying) ?? SELF]} items={options} onAction={menu.onAction}>
        {(o) => <DropdownItem key={o.key}>{o.label}</DropdownItem>}
      </DropdownMenu>
    </Dropdown>
  );
}

export function StudentsTab({ cohort, canChange }: { cohort: CohortRow; canChange: boolean }) {
  const refresh = useRefreshEducation();
  const [enrolling, setEnrolling] = useState(false);
  const [removing, setRemoving] = useState<EnrollmentRow | null>(null);
  // an instructor expels an active student of their cohort the row of which they may not delete
  const [expelling, setExpelling] = useState<EnrollmentRow | null>(null);
  const [rejecting, setRejecting] = useState<RejectTarget | null>(null);
  const [paying, setPaying] = useState<string | null>(null);
  const [dating, setDating] = useState<EnrollmentRow | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [bulkDating, setBulkDating] = useState(false);
  const [bulkRemoving, setBulkRemoving] = useState(false);
  const [why, setWhy] = useState(NO_WHY);
  const [skipped, setSkipped] = useState<Skipped[]>([]);
  const seesMoney = useSeesPayments();
  const canPay = useCanPay();
  const open = cohort.status === "набор" || cohort.status === "активный";
  // an instructor adds new students to their own cohort (the only cohorts they see)
  const instructor = useIsInstructor();
  const canAdd = (canChange || instructor) && open;

  const list = useQuery({
    queryKey: ["enrollments", cohort.id],
    queryFn: () => api<EnrollmentRow[]>(`/api/v1/cohorts/${cohort.id}/enrollments`),
  });

  const money = useQuery({
    queryKey: ["cohort-payments", cohort.id],
    queryFn: () => api<CohortPayments>(`/api/v1/payments/by-cohort/${cohort.id}`),
    enabled: seesMoney,
  });
  const moneyOf = new Map(money.data?.items.map((m) => [m.enrollment_id, m]));

  const setStatus = useMutation({
    mutationFn: ({ id, status, version }: { id: string; status: string; version: number }) =>
      api(`/api/v1/enrollments/${id}`, { method: "PATCH", body: { status }, version }),
    onSuccess: () => void refresh(),
    onError: (e) => {
      void refresh(); // a 409 means somebody changed it first: show what is there now
      notifyError(e);
    },
  });

  const { approve } = useExpelDecision();

  const setFunding = useMutation({
    mutationFn: ({ r, payer }: { r: EnrollmentRow; payer: string | null }) =>
      api(`/api/v1/enrollments/${r.id}/funding`, { method: "PATCH", body: payerBody(payer), version: r.version }),
    onSuccess: () => {
      void refresh();
      void money.refetch();
      notify("Финансирование изменено");
    },
    onError: (e) => {
      void refresh();
      notifyError(e);
    },
  });

  const clear = useMutation({
    mutationFn: (r: EnrollmentRow) =>
      api(`/api/v1/enrollments/${r.id}/review`, { method: "PATCH", body: { needs_review: false }, version: r.version }),
    onSuccess: () => {
      void refresh();
      notify("Отметка снята");
    },
    onError: (e) => {
      void refresh();
      notifyError(e);
    },
  });

  const remove = useMutation({
    mutationFn: (id: string) => api(`/api/v1/enrollments/${id}`, { method: "DELETE", params: whyBody(why) }),
    onSuccess: () => {
      void refresh();
      if (seesMoney) void money.refetch();
      notify(instructor ? "Студент удалён" : "Студент убран из потока");
      setRemoving(null);
    },
    onError: (e) => {
      setRemoving(null);
      notifyError(e);
    },
  });
  const confirm = useSubmit(() => removing ? remove.mutateAsync(removing.id) : Promise.resolve(), !whyReady(why));

  const rows = expelledLast(list.data ?? []);
  // ticking rows to move the enrollment day at once: the same people as the single edit (admin and manager)
  const canBulk = canChange && !instructor;
  // who the user may remove: the same rows that have the remove button
  const removable = (r: EnrollmentRow) => canChange || (instructor && !!r.deletable);
  const pickable = rows.filter(removable);
  const pickedRows = pickable.filter((r) => picked.has(r.id));
  const pickedIds = pickedRows.map((r) => r.id);
  const allPicked = pickable.length > 0 && pickedIds.length === pickable.length;
  const bulkRemove = useMutation({
    mutationFn: () =>
      api<{ removed: number; skipped: Skipped[] }>(`/api/v1/cohorts/${cohort.id}/enrollments/remove`, {
        method: "POST",
        body: { ids: pickedIds, ...whyBody(why) },
      }),
    onSuccess: (done) => {
      void refresh();
      if (seesMoney) void money.refetch();
      setPicked(new Set());
      setBulkRemoving(false);
      setSkipped(done.skipped);
      notify(`Убрано: ${done.removed}`);
    },
    onError: (e) => {
      void refresh();
      setBulkRemoving(false);
      notifyError(e);
    },
  });
  const confirmBulk = useSubmit(() => bulkRemove.mutateAsync(), !whyReady(why) || pickedIds.length === 0);
  // removal keeps the money: say how many of the picked students have paid
  const paidCount = (rs: EnrollmentRow[]) => rs.filter((r) => Number(moneyOf.get(r.id)?.paid ?? 0) > 0).length;
  const keepsPayments = (n: number) =>
    n > 0 && <p className="mt-2 text-sm text-default-600">{`У ${n} ${n === 1 ? "студента" : "студентов"} есть оплаты — они сохранятся.`}</p>;
  const toggle = (id: string, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);

      if (on) next.add(id);
      else next.delete(id);

      return next;
    });
  const tick = (r: EnrollmentRow) =>
    removable(r) && (
      <Checkbox
        aria-label={`Выбрать: ${r.student_name}`}
        className="m-0 p-0"
        isSelected={picked.has(r.id)}
        size="sm"
        onValueChange={(on) => toggle(r.id, on)}
      />
    );
  const firstExpelled = rows.findIndex((r) => r.status === EXPELLED);
  const expelledTitle = `Отчисленные (${firstExpelled < 0 ? 0 : rows.length - firstExpelled})`;
  const expelState = (r: EnrollmentRow) => {
    if (r.expel_requested_at) {
      return (
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <Chip color="warning" size="sm" variant="flat">
            Ожидает отчисления
          </Chip>
          {canChange && !instructor && (
            <>
              <Button
                aria-label={`Подтвердить отчисление: ${r.student_name}`}
                color="danger"
                isLoading={approve.isPending && approve.variables?.id === r.id}
                size="sm"
                variant="flat"
                onPress={() => approve.mutate({ id: r.id, version: r.version })}
              >
                Подтвердить
              </Button>
              <Button
                aria-label={`Отклонить отчисление: ${r.student_name}`}
                size="sm"
                variant="light"
                onPress={() => setRejecting(r)}
              >
                Отклонить
              </Button>
            </>
          )}
        </div>
      );
    }

    if (!r.expel_rejected_at) return null;
    const chip = (
      <Chip color="default" size="sm" variant="flat">
        Отчисление отклонено
      </Chip>
    );

    return (
      <div className="mt-1">
        {r.expel_reject_reason ? <Tooltip content={r.expel_reject_reason}>{chip}</Tooltip> : chip}
      </div>
    );
  };
  const flag = (r: EnrollmentRow) => (
    <>
      {r.needs_review && (
        <div className="mt-1">
          <ReviewChip
            clearing={clear.isPending && clear.variables?.id === r.id}
            reason={r.review_reason}
            onClear={canChange ? () => clear.mutate(r) : undefined}
          />
        </div>
      )}
      {expelState(r)}
    </>
  );
  const phone = (r: EnrollmentRow) =>
    r.phone ? (
      <a className="text-brand-text" href={telHref(r.phone)}>
        {r.phone}
      </a>
    ) : (
      "—"
    );
  // the enrollment day (Dushanbe): lessons before it take no marks; only admin and manager move it (an instructor sees it read-only)
  const enrolledOn = (r: EnrollmentRow) => todayIso(new Date(r.enrolled_at));
  const enrolled = (r: EnrollmentRow) => (
    <span className="inline-flex items-center gap-1 whitespace-nowrap tabular-nums">
      {fullDate(enrolledOn(r))}
      {canChange && !instructor && (
        <Button
          isIconOnly
          aria-label={`Изменить дату зачисления: ${r.student_name}`}
          className="size-8 min-w-8"
          size="sm"
          variant="light"
          onPress={() => setDating(r)}
        >
          <Icon name="pen" size={14} />
        </Button>
      )}
    </span>
  );
  const statusOnly = (r: EnrollmentRow) =>
    canChange ? <StatusMenu row={r} onPick={(s) => setStatus.mutate({ id: r.id, status: s, version: r.version })} /> : <PersonStatus status={r.status} />;
  // a paid cohort shows who pays only to who may change it (or for a «не платит» student)
  const funding = (r: EnrollmentRow) =>
    (withDonors(cohort.funding) || (priced(cohort.funding) && (canChange || r.not_paying))) &&
    (canChange ? (
      <FundingMenu cohort={cohort} row={r} onPick={(payer) => setFunding.mutate({ r, payer })} />
    ) : (
      <span className="text-xs text-default-500">{studentFunding(cohort.funding, r.donor_id, cohort.donors, r.not_paying)}</span>
    ));
  const free = (r: EnrollmentRow) =>
    r.not_paying && (
      <Chip className="ml-2 shrink-0 align-middle" size="sm" variant="flat">
        {NOT_PAYING_LABEL}
      </Chip>
    );
  const status = (r: EnrollmentRow) => (
    <div className="flex min-w-0 flex-col items-start gap-1">
      {statusOnly(r)}
      {funding(r)}
    </div>
  );
  const paid = (r: EnrollmentRow) => {
    const m = moneyOf.get(r.id);

    return m ? (
      <>
        <span className="font-medium">{formatPrice(m.paid)}</span>
        <MonthStates className="mt-1" states={m.month_states ?? []} />
      </>
    ) : (
      "—"
    );
  };
  const debt = (r: EnrollmentRow) => {
    const m = moneyOf.get(r.id);

    return m && Number(m.debt) > 0 ? <span className="font-semibold text-danger">{formatPrice(m.debt)}</span> : m ? "—" : "";
  };
  const payButton = (r: EnrollmentRow) =>
    canPay &&
    !r.donor_id &&
    !r.not_paying &&
    r.status !== "отчислен" &&
    cohort.status !== "отменён" && (
      <Button
        aria-label={`Оплата: ${r.student_name}`}
        color="primary"
        size="sm"
        startContent={<Icon name="payments" size={16} />}
        variant="flat"
        onPress={() => setPaying(r.id)}
      >
        Оплата
      </Button>
    );
  const trash = (r: EnrollmentRow) =>
    (canChange || (instructor && r.deletable)) ? (
      <Button isIconOnly aria-label={`${instructor ? "Удалить" : "Убрать"}: ${r.student_name}`} color="danger" size="sm" variant="light" onPress={() => { setWhy(NO_WHY); setRemoving(r); }}>
        <Icon name="trash" size={16} />
      </Button>
    ) : (
      instructor &&
      r.status === ENROLLMENT_STATUSES[0] &&
      !r.expel_requested_at && (
        <Button isIconOnly aria-label={`Отчислить: ${r.student_name}`} color="danger" size="sm" variant="light" onPress={() => setExpelling(r)}>
          <Icon name="trash" size={16} />
        </Button>
      )
    );

  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-default-600">
          Студентов: <b>{cohort.fill.enrolled}</b> из {cohort.fill.capacity}
          {withDonors(cohort.funding) && (
            <>
              {" "}
              · за счёт доноров: <b>{cohort.seats.donor}</b>
            </>
          )}
          {priced(cohort.funding) && cohort.seats.free > 0 && (
            <>
              {" "}
              · не платят: <b>{cohort.seats.free}</b>
            </>
          )}
          {money.data && (
            <>
              {" "}
              · оплатили: <b>{money.data.payers}</b> из {money.data.enrolled}
            </>
          )}
        </p>
        <div className="flex items-center gap-2">
          <ExportButton path={`/api/v1/cohorts/${cohort.id}/enrollments/export`} />
          {canAdd && (
            <Button color="primary" startContent={<Icon name="user-plus" size={18} />} onPress={() => setEnrolling(true)}>
              Добавить студента
            </Button>
          )}
        </div>
      </div>

      {pickable.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl bg-content1 px-4 py-2">
          <Checkbox
            isIndeterminate={pickedIds.length > 0 && !allPicked}
            isSelected={allPicked}
            size="sm"
            onValueChange={(on) => setPicked(on ? new Set(pickable.map((r) => r.id)) : new Set())}
          >
            Выбрать всех
          </Checkbox>
          {canBulk && pickedIds.length > 0 && (
            <Button color="primary" size="sm" startContent={<Icon name="pen" size={14} />} variant="flat" onPress={() => setBulkDating(true)}>
              Изменить дату зачисления ({pickedIds.length})
            </Button>
          )}
          {pickedIds.length > 0 && (
            <Button
              color="danger"
              size="sm"
              startContent={<Icon name="trash" size={14} />}
              variant="flat"
              onPress={() => {
                setWhy(NO_WHY);
                setBulkRemoving(true);
              }}
            >
              Убрать из потока ({pickedIds.length})
            </Button>
          )}
        </div>
      )}

      <QueryState
        empty={
          <EmptyState
            action={
              canAdd ? (
                <Button color="primary" startContent={<Icon name="user-plus" size={18} />} onPress={() => setEnrolling(true)}>
                  Добавить студента
                </Button>
              ) : undefined
            }
            title="В потоке пока нет студентов"
          />
        }
        isEmpty={(d) => d.length === 0}
        query={list}
        skeleton={<ListSkeleton cols={4} rows={5} />}
      >
        <>
          <div className="hidden overflow-x-auto rounded-2xl bg-content1 md:block">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-divider text-xs text-default-500">
                <tr>
                  {pickable.length > 0 && <th className="w-12 pl-4 pr-2" />}
                  <th className="w-10 px-2 py-3 text-center font-medium">№</th>
                  <th className="px-4 py-3 font-medium">Студент</th>
                  <th className="px-4 py-3 font-medium">Телефон</th>
                  <th className="px-4 py-3 font-medium">Зачислен</th>
                  <th className="px-4 py-3 font-medium">Статус</th>
                  {seesMoney && (
                    <>
                      <th className="px-4 py-3 font-medium">Оплачено</th>
                      <th className="px-4 py-3 font-medium">Долг</th>
                      <th className="px-4 py-3 text-right font-medium" />
                    </>
                  )}
                  <th className="w-12" />
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <Fragment key={r.id}>
                  {i === firstExpelled && (
                    <tr className="border-y-2 border-divider bg-default-50 text-xs text-default-500">
                      <th className="px-4 py-2 text-left font-medium" colSpan={(seesMoney ? 9 : 6) + (pickable.length > 0 ? 1 : 0)} scope="colgroup">
                        {expelledTitle}
                      </th>
                    </tr>
                  )}
                  <tr className={clsx("border-b border-divider last:border-0 hover:bg-default-50", r.status === EXPELLED && "text-default-500")}>
                    {pickable.length > 0 && <td className="pl-4 pr-2 py-3">{tick(r)}</td>}
                    <td className="px-2 py-3 text-center text-xs tabular-nums text-default-500">{i + 1}</td>
                    <td className="px-4 py-3 font-medium">
                      <Link className="hover:text-brand-text" href={`/students/${r.student_id}`}>
                        {r.student_name}
                      </Link>
                      {free(r)}
                      {flag(r)}
                    </td>
                    <td className="px-4 py-3">{phone(r)}</td>
                    <td className="px-4 py-1">{enrolled(r)}</td>
                    <td className="px-4 py-2">{status(r)}</td>
                    {seesMoney && (
                      <>
                        <td className="px-4 py-3">{paid(r)}</td>
                        <td className="whitespace-nowrap px-4 py-3">{debt(r)}</td>
                        <td className="px-2 py-2 text-right">{payButton(r)}</td>
                      </>
                    )}
                    <td className="px-2">{trash(r)}</td>
                  </tr>
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <ul data-rows className="space-y-3 md:hidden">
            {rows.map((r, i) => (
              <Fragment key={r.id}>
              {i === firstExpelled && (
                <li className="border-t-2 border-divider px-1 pt-3 text-xs font-medium text-default-500">{expelledTitle}</li>
              )}
              <li className={clsx("rounded-2xl bg-content1 p-4", r.status === EXPELLED && "text-default-500")}>
                <div className="flex items-start justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    {tick(r)}
                    <Link className="min-w-0 truncate font-medium" href={`/students/${r.student_id}`}>
                      <span className="mr-2 text-xs font-normal tabular-nums text-default-500">{i + 1}.</span>
                      {r.student_name}
                    </Link>
                    {free(r)}
                  </div>
                  {trash(r)}
                </div>
                {flag(r)}
                <div className="mt-1 text-sm">{phone(r)}</div>
                <div className="text-sm text-default-600">Зачислен {enrolled(r)}</div>
                <div className="mt-2">{status(r)}</div>
                {seesMoney && (
                  <div className="mt-3 flex items-end justify-between gap-2 border-t border-divider pt-3 text-sm">
                    <div>
                      <div>{paid(r)}</div>
                      <div>Долг: {debt(r)}</div>
                    </div>
                    {payButton(r)}
                  </div>
                )}
              </li>
              </Fragment>
            ))}
          </ul>
        </>
      </QueryState>
      <RemovedList canRestore={canChange && !instructor && cohort.status !== "отменён" && cohort.status !== "завершён"} cohort={cohort} />

      {dating && (
        <EnrollDateModal
          cohortStart={cohort.start_date}
          enrollment={{ ...dating, enrolled_on: enrolledOn(dating) }}
          onClose={() => setDating(null)}
        />
      )}
      {bulkDating && (
        <BulkEnrollDateModal
          cohortId={cohort.id}
          cohortStart={cohort.start_date}
          ids={pickedIds}
          onClose={() => setBulkDating(false)}
          onDone={() => {
            setBulkDating(false);
            setPicked(new Set());
          }}
        />
      )}
      {rejecting && <ExpelRejectModal target={rejecting} onClose={() => setRejecting(null)} />}
      {paying && <PaymentFormModal enrollmentId={paying} payment={null} onClose={() => setPaying(null)} />}
      {enrolling &&
        (instructor ? (
          <NewStudentModal cohortCode={cohort.code} cohortId={cohort.id} onClose={() => setEnrolling(false)} />
        ) : (
          <EnrollModal cohort={cohort} onClose={() => setEnrolling(false)} />
        ))}
      {removing && (
        <ConfirmModal
          confirmLabel={instructor ? "Удалить" : "Убрать"}
          danger
          isDisabled={!whyReady(why)}
          isLoading={remove.isPending}
          isOpen
          title={instructor ? "Удалить студента" : "Убрать студента из потока"}
          onClose={() => setRemoving(null)}
          onConfirm={() => confirm()}
        >
          {instructor
            ? `${removing.student_name} будет удалён из потока ${cohort.code}. Если он больше нигде не учится, его карточка тоже удалится.`
            : `${removing.student_name} будет убран из потока ${cohort.code}. Вернуть его можно из списка «Удалённые».`}
          {!instructor && keepsPayments(paidCount([removing]))}
          <RemoveReason value={why} onChange={setWhy} />
        </ConfirmModal>
      )}
      {bulkRemoving && (
        <ConfirmModal
          confirmLabel={`Убрать (${pickedIds.length})`}
          danger
          isDisabled={!whyReady(why) || pickedIds.length === 0}
          isLoading={bulkRemove.isPending}
          isOpen
          title="Убрать из потока"
          onClose={() => setBulkRemoving(false)}
          onConfirm={() => confirmBulk()}
        >
          <p>
            {instructor
              ? `Будут удалены из потока ${cohort.code}. Карточка студента, который больше нигде не учится, тоже удалится.`
              : `Будут убраны из потока ${cohort.code}. Вернуть их можно из списка «Удалённые».`}
          </p>
          {!instructor && keepsPayments(paidCount(pickedRows))}
          <ul className="mt-2 max-h-40 list-disc overflow-y-auto break-words pl-5 text-sm">
            {pickedRows.map((r) => (
              <li key={r.id}>{r.student_name}</li>
            ))}
          </ul>
          <RemoveReason value={why} onChange={setWhy} />
        </ConfirmModal>
      )}
      {skipped.length > 0 && (
        <AppModal
          footer={<Button color="primary" onPress={() => setSkipped([])}>Понятно</Button>}
          guard={false}
          isOpen
          size="md"
          title={`Не убраны: ${skipped.length}`}
          onClose={() => setSkipped([])}
        >
          <ul className="space-y-2 break-words text-sm">
            {skipped.map((s) => (
              <li key={s.id}>
                <b>{s.student_name}</b>: {SKIP_WHY[s.code] ?? errorText(s.code)}
              </li>
            ))}
          </ul>
        </AppModal>
      )}
      {expelling && (
        <ConfirmModal
          confirmLabel={expelling.has_debt ? "Отправить менеджеру" : "Отчислить"}
          danger
          isLoading={setStatus.isPending}
          isOpen
          title={expelling.has_debt ? "Студент не оплатил обучение" : "Отчислить студента"}
          onClose={() => setExpelling(null)}
          onConfirm={() =>
            setStatus.mutate(
              { id: expelling.id, status: EXPELLED, version: expelling.version },
              {
                onSuccess: () => {
                  if (expelling.has_debt) notify("Запрос на отчисление отправлен менеджеру");
                },
                onSettled: () => setExpelling(null),
              },
            )
          }
        >
          {expelling.has_debt
            ? `У ${expelling.student_name} есть неоплаченный долг. Отчисление уйдёт менеджеру на подтверждение, а до этого студент остаётся в потоке ${cohort.code}.`
            : `${expelling.student_name} будет отчислен из потока ${cohort.code}. Оплаты, отметки и оценки сохранятся; вернуть студента может только менеджер.`}
        </ConfirmModal>
      )}
    </>
  );
}
