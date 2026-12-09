"use client";

import { useState } from "react";
import { Button } from "@heroui/button";
import { Input } from "@heroui/input";

import { AppModal } from "@/components/AppModal";
import { LoadingButton } from "@/components/LoadingButton";
import { useFieldErrors } from "@/hooks/useFieldErrors";
import { discountProblem, studentPercentOf, type StudentDiscount } from "@/lib/funding";
import { discountedPrice, tjs } from "@/lib/payment-month";
import { useSubmit } from "@/lib/submit";

/**
 * «Со скидкой…»: the standing discount of one student, a percent (1–99) and its reason. Every month
 * of the student then costs the cohort's price minus the percent. `onSave` either stores it (the
 * students list: `error` is the failed request) or just hands the values back (the enroll form).
 */
export function StudentDiscountModal({
  studentName,
  price,
  initial,
  pending = false,
  error = null,
  onSave,
  onClose,
}: {
  studentName?: string;
  /** the cohort's month price */
  price: string | number;
  initial: StudentDiscount | null;
  pending?: boolean;
  error?: unknown;
  onSave: (discount: StudentDiscount) => Promise<unknown> | void;
  onClose: () => void;
}) {
  const [percentText, setPercentText] = useState(initial ? String(initial.percent) : "");
  const [note, setNote] = useState(initial?.note ?? "");
  const percent = studentPercentOf(percentText);
  const problem = discountProblem(percentText, note);
  const percentProblem = percentText.trim() !== "" && percent === null ? problem : null;
  const valid = percent !== null && note.trim() !== "";
  const fe = useFieldErrors(error, ["discount_percent", "discount_note"]);
  const submit = useSubmit(async () => {
    if (percent !== null) await onSave({ percent, note: note.trim() });
  }, !valid);

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton color="primary" isDisabled={!valid} isLoading={pending} onPress={() => submit()}>
            Сохранить
          </LoadingButton>
        </>
      }
      isOpen
      size="md"
      title={studentName ? `Скидка: ${studentName}` : "Скидка студента"}
      onClose={onClose}
    >
      <form className="space-y-4" onSubmit={submit}>
        <Input
          autoFocus
          isRequired
          description="От 1 до 99. Действует на каждый месяц"
          endContent={<span className="text-xs text-default-500">%</span>}
          errorMessage={fe.hint("discount_percent").errorMessage ?? percentProblem ?? undefined}
          inputMode="numeric"
          isInvalid={percentProblem !== null || fe.hint("discount_percent").isInvalid}
          label="Скидка, %"
          value={percentText}
          onValueChange={(v) => {
            fe.clear("discount_percent");
            setPercentText(v);
          }}
        />
        <Input isRequired label="Причина скидки" maxLength={500} value={note} {...fe.field("discount_note", setNote)} />
        <p aria-live="polite" className="rounded-xl bg-content2 px-3 py-2 text-sm text-default-600">
          {percent !== null ? (
            <>
              Цена месяца {tjs(price)} − {percent} % = <b className="text-foreground">{tjs(discountedPrice(price, percent))}/мес</b>
            </>
          ) : (
            <>Цена месяца {tjs(price)}</>
          )}
        </p>
        {fe.message && (
          <p className="text-sm text-danger" role="alert">
            {fe.message}
          </p>
        )}
      </form>
    </AppModal>
  );
}
