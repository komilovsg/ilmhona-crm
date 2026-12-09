"use client";

import { DateField } from "@/components/DateField";
import { useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Input } from "@heroui/input";
import { Switch } from "@heroui/switch";
import clsx from "clsx";

import { AppModal } from "@/components/AppModal";
import { ConflictDialog } from "@/components/ConflictDialog";
import { Icon } from "@/components/Icon";
import { LoadingButton } from "@/components/LoadingButton";
import { Segmented } from "@/components/Segmented";
import { Bone } from "@/components/Skeletons";
import { SelectField } from "@/components/SelectField";
import { useRefreshMoney } from "@/hooks/money";
import { usePaymentMonth } from "@/hooks/payment-month";
import { useFieldErrors } from "@/hooks/useFieldErrors";
import { useVersionedSave } from "@/hooks/useVersionedSave";
import { api } from "@/lib/api";
import { formatPrice, MAX_DATE, MIN_DATE, todayIso } from "@/lib/education";
import { amountText, methodLabel, newKey, PAYMENT_METHODS, validAmount } from "@/lib/money";
import type { EnrollmentOption, PaymentRow } from "@/lib/money-types";
import {
  cappedDiscount,
  defaultMonth,
  discountLine,
  discountOf,
  discountText,
  holdText,
  monthConflictText,
  monthOptionLabel,
  nextOpenMonth,
  paidCountLabel,
  paidText,
  monthAllowed,
  monthChoices,
  partialAmountOk,
  percentOf,
  statusText,
  studentDiscountLine,
  tjs,
  type MonthStatus,
  whenText,
} from "@/lib/payment-month";
import { useSubmit } from "@/lib/submit";
import { notify } from "@/lib/toast";

/** One student of the picker: who, which cohort, what is owed. */
function OptionButton({
  option: o,
  selected,
  onPick,
}: {
  option: EnrollmentOption;
  selected?: boolean;
  onPick?: () => void;
}) {
  const body = (
    <>
      <span className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate font-medium">{o.student_name}</span>
        <span className="shrink-0 text-xs font-medium text-brand-text">{o.cohort_code}</span>
      </span>
      <span className="mt-0.5 block text-xs text-default-500">
        {o.course_name} · {formatPrice(o.price_month)}/мес · оплачено: {paidCountLabel(o.month_states ?? [], o.months)}
        {Number(o.debt) > 0 ? ` · долг ${formatPrice(o.debt)}` : ""}
      </span>
    </>
  );

  if (!onPick) return <div className="rounded-xl bg-content2 px-3 py-2 text-sm">{body}</div>;

  return (
    <button
      aria-pressed={selected}
      className={clsx(
        "block w-full rounded-xl px-3 py-2 text-left text-sm transition-colors",
        selected ? "bg-primary/10 ring-1 ring-primary" : "bg-content2 hover:bg-default-200",
      )}
      type="button"
      onClick={onPick}
    >
      {body}
    </button>
  );
}

function Banner({ tone, children }: { tone: "warning" | "danger" | "default"; children: ReactNode }) {
  return (
    <div
      className={clsx(
        "rounded-xl px-3 py-2 text-sm",
        tone === "danger" && "bg-danger/10 text-danger-700 dark:text-danger",
        tone === "warning" && "bg-warning/20 text-warning-700 dark:text-warning",
        tone === "default" && "bg-content2 text-default-600",
      )}
      role="status"
    >
      {children}
    </div>
  );
}

/** «Частично»: the month's price, what is entered (by whom) and what is left. */
function MonthHistory({ status: s }: { status: MonthStatus }) {
  return (
    <div className="space-y-2 rounded-xl bg-content2 px-3 py-2 text-sm">
      <div className="flex justify-between gap-2">
        <span className="text-default-500">Цена месяца</span>
        <span className="font-medium">{tjs(s.price)}</span>
      </div>
      {s.payments.length > 0 && (
        <ul aria-label="Оплаты за месяц" className="space-y-1 border-t border-divider pt-2">
          {s.payments.map((p) => (
            <li key={p.id} className="flex justify-between gap-2">
              <span className="min-w-0 text-default-600">
                {whenText(p.created_at)} · {methodLabel(p.method)} · {p.created_by ?? "импорт"} ·{" "}
                <span className={p.status === "ожидает" ? "text-warning-700 dark:text-warning" : "text-success-700 dark:text-success"}>
                  {statusText(p.status)}
                </span>
              </span>
              <span className="shrink-0 text-right font-medium">
                {tjs(p.amount)}
                {discountText(p) && <span className="block text-xs font-normal text-default-500">скидка {discountText(p)}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex justify-between gap-2 border-t border-divider pt-2">
        <span className="text-default-500">Осталось</span>
        <span className="font-semibold">{tjs(s.remaining)}</span>
      </div>
    </div>
  );
}

/**
 * Create a payment (pick the student's enrollment, the month, the amount prefilled from the cohort's
 * price) or edit a pending one. The create form carries one `idempotency_key` for its whole life:
 * a double click or a retry after a lost answer never makes a second payment.
 */
export function PaymentFormModal({
  payment,
  enrollmentId = null,
  month: monthProp = null,
  query = "",
  onClose,
}: {
  payment: PaymentRow | null;
  /** Open the create form with this enrollment already chosen (the cohort's «Оплата» button). */
  enrollmentId?: string | null;
  /** With `enrollmentId`: the month to pay (a tapped month chip); default is the first open one. */
  month?: number | null;
  /** Without an enrollment: the picker's search text (the student's name). */
  query?: string;
  onClose: () => void;
}) {
  const refresh = useRefreshMoney();
  const [key] = useState(newKey);
  const [q, setQ] = useState(query);
  const [eid, setEid] = useState<string | null>(payment?.enrollment_id ?? enrollmentId);
  // what the user typed; until then the month and the amount follow the chosen enrollment
  const [monthChoice, setMonthChoice] = useState<number | null>(payment?.month_no ?? (enrollmentId ? monthProp : null));
  const [amountChoice, setAmountChoice] = useState<string | null>(payment ? amountText(payment.amount) : null);
  const [method, setMethod] = useState<string>(payment?.method ?? "наличные");
  const [paidAt, setPaidAt] = useState(payment?.paid_at ?? todayIso());
  const [note, setNote] = useState(payment?.note ?? "");
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"full" | "partial">("full");
  // «Со скидкой»: null = follow the default (the payment's own, or the student's previous payment)
  const [discountChoice, setDiscountChoice] = useState<boolean | null>(payment ? payment.discount_percent !== null : null);
  const [percentChoice, setPercentChoice] = useState<string | null>(payment?.discount_percent ? String(payment.discount_percent) : null);
  const creating = !payment;

  const options = useQuery({
    queryKey: ["pay-options", eid ? { enrollment: eid } : { q: q.trim() }],
    queryFn: () =>
      api<EnrollmentOption[]>("/api/v1/payments/options", {
        params: eid ? { enrollment_id: eid } : { q: q.trim() || undefined },
      }),
  });
  const option = eid ? (options.data?.find((o) => o.enrollment_id === eid) ?? null) : null;
  const fullMonths = option?.full_months ?? [];
  // a new payment starts on the first month that still takes one (null: every month is paid)
  const autoMonth = option ? defaultMonth(option.months, fullMonths) : null;
  const month = monthChoice ?? (payment ? payment.month_no : autoMonth);
  const live = usePaymentMonth(eid, month, creating && !!option && month !== null);
  const st = live.status;
  const capped = !!st && Number(st.price) > 0; // a cohort without a price has no «Полностью»
  const price = st?.price ?? option?.price_month ?? 0;
  // one discount per month: a month that has one takes the rest of its payments without
  const monthDiscounted = creating && !!st && Number(st.discount ?? 0) > 0;
  // an edit keeps showing the payment's own discount while the price loads
  const canDiscount = creating ? Number(price) > 0 && !monthDiscounted : Number(price) > 0 || payment.discount_percent !== null;
  const lastPercent = option?.last_discount_percent ?? null;
  const discountOn = canDiscount && (discountChoice ?? lastPercent !== null);
  const percentText = percentChoice ?? (lastPercent !== null ? String(lastPercent) : "");
  const percent = discountOn ? percentOf(percentText) : null;
  // the server's rule: never more than what is left of the month (100 % with 1 TJS entered = the rest)
  const discount = percent === null ? 0 : creating && st ? cappedDiscount(price, st.remaining, percent) : discountOf(price, percent);
  const left = st ? Math.max(Number(st.remaining) - discount, 0) : 0;
  // the student's standing discount: the month price above is already the discounted one
  const standing = studentDiscountLine(st?.student_discount_percent ?? option?.discount_percent, price);
  const amount = creating
    ? st && capped && mode === "full"
      ? amountText(left)
      : (amountChoice ?? "")
    : (amountChoice ?? (payment ? amountText(payment.amount) : ""));
  const dateOk = paidAt >= MIN_DATE && paidAt <= MAX_DATE;
  // an edited payment may keep a month past the cohort's count («вне графика»)
  const monthOk = option ? monthAllowed(month, option.months, payment?.month_no ?? null) : month !== null && month >= 1;
  const allPaid = creating && !!option && month === null;
  const heldBy = st && !st.full ? st.held_by : null;
  // no money is a payment only when the discount covers the rest of the month
  const zeroOk =
    discount > 0 && (!creating || !st || left === 0) && amount.trim() !== "" && Number(amountText(amount)) === 0 && amountText(amount) !== "";
  const amountValid = validAmount(amount) || zeroOk;
  const amountOk = amountValid && (!creating || !st || !capped || zeroOk || partialAmountOk(amountText(amount), String(left)));
  const discountOk = !discountOn || (percent !== null && note.trim() !== "");
  const valid = creating
    ? !!eid && !!option && !!st && !st.full && !heldBy && amountOk && discountOk && dateOk && monthOk
    : !!eid && amountValid && discountOk && dateOk && monthOk;
  const suggestion = st?.full && option && month !== null ? nextOpenMonth(option.months, fullMonths, month) : null;

  const pick = (o: EnrollmentOption | null) => {
    setEid(o?.enrollment_id ?? null);
    setMonthChoice(null);
    setAmountChoice(null);
    setError(null);
  };
  const chooseMonth = (m: number) => {
    setMonthChoice(m);
    setAmountChoice(null);
    setError(null);
  };

  const values = {
    month_no: month ?? 1,
    amount: amountText(amount),
    method,
    paid_at: paidAt,
    note: note.trim() || null,
    discount_percent: discountOn ? percent : null,
  };
  const done = () => {
    void refresh();
    notify(payment ? "Оплата сохранена" : "Оплата добавлена");
    onClose();
  };
  const create = useMutation({
    mutationFn: () =>
      api("/api/v1/payments", {
        method: "POST",
        body: { ...values, idempotency_key: key, enrollment_id: eid, partial: capped && mode === "partial" },
      }),
    onSuccess: done,
    onError: (e) => {
      // somebody paid the month meanwhile: say who, not a generic error
      setError(monthConflictText(e));
      live.refresh();
      void refresh();
    },
  });
  const edit = useVersionedSave({
    record: payment,
    values,
    toValues: (p) => ({
      month_no: p.month_no,
      amount: amountText(p.amount),
      method: p.method,
      paid_at: p.paid_at,
      note: p.note ?? null,
      discount_percent: p.discount_percent ?? null,
    }),
    apply: (v) => {
      setMonthChoice(v.month_no);
      setAmountChoice(v.amount);
      setMethod(v.method);
      setPaidAt(v.paid_at);
      setNote(v.note ?? "");
      setDiscountChoice(v.discount_percent !== null);
      setPercentChoice(v.discount_percent === null ? "" : String(v.discount_percent));
    },
    request: (changed, version) => api(`/api/v1/payments/${payment?.id}`, { method: "PATCH", body: changed, version }),
    labels: { month_no: "Месяц", amount: "Сумма", method: "Способ", paid_at: "Дата", note: "Заметка", discount_percent: "Скидка, %" },
    show: {
      amount: (a: string) => formatPrice(a),
      method: (m: string) => methodLabel(m),
      note: (n: string | null) => n || "—",
      discount_percent: (d: number | null) => (d === null ? "нет" : `${d}%`),
    },
    onSaved: done,
  });
  const fe = useFieldErrors(payment ? edit.failure : create.error, ["month_no", "amount", "method", "paid_at", "note", "discount_percent"]);
  const submit = useSubmit(() => (payment ? edit.save(values) : create.mutateAsync()), !valid);

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton
            color="primary"
            isDisabled={!valid}
            isLoading={create.isPending || edit.pending || !!heldBy}
            onPress={() => submit()}
          >
            {payment ? "Сохранить" : "Добавить"}
          </LoadingButton>
        </>
      }
      isOpen
      size="md"
      title={payment ? "Оплата" : "Новая оплата"}
      onClose={onClose}
    >
      <form className="space-y-4" onSubmit={submit}>
        {payment ? (
          <div className="rounded-xl bg-content2 px-3 py-2 text-sm">
            <div className="font-medium">{payment.student_name}</div>
            <div className="text-xs text-default-500">
              {payment.cohort_code} · {payment.course_name}
            </div>
          </div>
        ) : eid && option ? (
          <div className="space-y-2">
            <OptionButton option={option} />
            <button className="text-sm text-brand-text" type="button" onClick={() => pick(null)}>
              Выбрать другого студента
            </button>
          </div>
        ) : (
          <div className="space-y-2">
            <Input
              autoFocus
              isClearable
              label="Студент или поток"
              placeholder="Имя, телефон или код потока"
              startContent={<Icon name="search" size={18} />}
              value={q}
              onClear={() => setQ("")}
              onValueChange={setQ}
            />
            <div className="h-60 space-y-1.5 overflow-y-auto" role="group" aria-label="Студенты">
              {options.isPending && !options.isError && (
                <>
                  <Bone className="h-[52px] w-full rounded-xl" />
                  <Bone className="h-[52px] w-full rounded-xl" />
                  <Bone className="h-[52px] w-full rounded-xl" />
                </>
              )}
              {options.isError && (
                <p className="text-sm text-danger" role="alert">
                  Не удалось загрузить студентов.{" "}
                  <button className="underline" type="button" onClick={() => void options.refetch()}>
                    Повторить
                  </button>
                </p>
              )}
              {options.data?.length === 0 && <p className="py-6 text-center text-sm text-default-500">Студент не найден</p>}
              {options.data?.map((o) => (
                <OptionButton key={o.enrollment_id} option={o} onPick={() => pick(o)} />
              ))}
            </div>
          </div>
        )}

        {standing && (payment || option) && <p className="text-sm text-default-600">{standing}</p>}
        {allPaid && <Banner tone="default">Все месяцы оплачены</Banner>}

        {(payment || (option && !allPaid)) && (
          <>
            {creating && capped && !st.full && (
              <Segmented
                label="Сумма оплаты"
                options={[
                  { key: "full", label: "Полностью" },
                  { key: "partial", label: "Частично" },
                ]}
                value={mode}
                onChange={(m) => {
                  setMode(m);
                  setAmountChoice(null);
                }}
              />
            )}
            {st?.full && month !== null && (
              <Banner tone="danger">
                {paidText(st)}
                {suggestion !== null && (
                  <button className="mt-1 block font-medium underline" type="button" onClick={() => chooseMonth(suggestion)}>
                    Перейти к месяцу {suggestion}
                  </button>
                )}
              </Banner>
            )}
            {heldBy && month !== null && <Banner tone="warning">{holdText(heldBy.name, month)}</Banner>}
            <div className="grid grid-cols-2 gap-3">
              {option ? (
                <SelectField
                  isRequired
                  className="col-span-2"
                  label="Месяц"
                  options={monthChoices(option.months, payment?.month_no ?? null).map((m) => ({
                    key: String(m),
                    label: monthOptionLabel(m, option.month_states?.find((s) => s.month_no === m), option.months),
                  }))}
                  value={month === null ? "" : String(month)}
                  onChange={(m) => {
                    if (m) chooseMonth(Number(m));
                  }}
                />
              ) : (
                <Input
                  isRequired
                  label="Месяц"
                  min={1}
                  type="number"
                  value={String(month ?? "")}
                  {...fe.hint("month_no")}
                  onValueChange={(m) => {
                    fe.clear("month_no");
                    setMonthChoice(Number(m));
                  }}
                />
              )}
              <Input
                isRequired
                className={option ? "col-span-2" : undefined}
                description={creating && st && capped && mode === "full" && (Number(st.paid) > 0 || discount > 0) ? "К оплате" : undefined}
                endContent={<span className="text-xs text-default-500">TJS</span>}
                errorMessage={fe.hint("amount").errorMessage ?? (creating && st && capped ? `Не больше ${tjs(left)}` : undefined)}
                inputMode="decimal"
                isInvalid={(amount !== "" && !amountOk) || fe.hint("amount").isInvalid}
                isReadOnly={creating && capped && mode === "full"}
                label="Сумма"
                value={amount}
                onValueChange={(v) => {
                  fe.clear("amount");
                  setAmountChoice(v);
                }}
              />
            </div>
            {creating && st && capped && mode === "partial" && !st.full && (
              <>
                <MonthHistory status={st} />
                <button
                  className="rounded-full bg-primary/10 px-3 py-1 text-sm font-medium text-brand-text"
                  type="button"
                  onClick={() => setAmountChoice(amountText(left))}
                >
                  Остаток {tjs(left)}
                </button>
              </>
            )}
            {monthDiscounted && st && (
              <Banner tone="default">
                Скидка за месяц уже учтена: {st.discount_percent}% ({tjs(st.discount ?? 0)})
              </Banner>
            )}
            {canDiscount && (
              <div className="space-y-2 rounded-xl bg-content2 px-3 py-2">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <Switch
                    isSelected={discountOn}
                    size="sm"
                    onValueChange={(on) => {
                      setDiscountChoice(on);
                      setAmountChoice(null);
                      fe.clear("discount_percent");
                    }}
                  >
                    Со скидкой
                  </Switch>
                  {discountOn && (
                    <Input
                      isRequired
                      aria-label="Скидка, %"
                      className="w-28"
                      endContent={<span className="text-xs text-default-500">%</span>}
                      errorMessage={fe.hint("discount_percent").errorMessage ?? "От 1 до 100"}
                      inputMode="numeric"
                      isInvalid={(percentText !== "" && percent === null) || fe.hint("discount_percent").isInvalid}
                      placeholder="%"
                      size="sm"
                      value={percentText}
                      onValueChange={(v) => {
                        fe.clear("discount_percent");
                        setPercentChoice(v);
                        setAmountChoice(null);
                      }}
                    />
                  )}
                </div>
                {discountOn && percent !== null && (
                  <p aria-live="polite" className="text-sm text-default-600">
                    {discountLine(price, creating && st ? st.remaining : price, percent)}
                  </p>
                )}
              </div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <SelectField
                isRequired
                label="Способ"
                options={PAYMENT_METHODS.map((m) => ({ key: m.key, label: m.label }))}
                value={method}
                {...fe.hint("method")}
                onChange={(m) => {
                  fe.clear("method");
                  setMethod(m ?? "наличные");
                }}
              />
              <DateField
                isRequired
                label="Дата оплаты"
                max={MAX_DATE}
                min={MIN_DATE}
                value={paidAt}
                {...fe.field("paid_at", setPaidAt)}
              />
            </div>
            <Input
              description={discountOn ? "Причина скидки — обязательно" : undefined}
              isRequired={discountOn}
              label={discountOn ? "Заметка (причина скидки)" : "Заметка"}
              maxLength={500}
              value={note}
              {...fe.field("note", setNote)}
            />
          </>
        )}
        {(error ?? fe.message) && !st?.full && (
          <p className="text-sm text-danger" role="alert">
            {error ?? fe.message}
          </p>
        )}
      </form>
      <ConflictDialog save={edit} />
    </AppModal>
  );
}
