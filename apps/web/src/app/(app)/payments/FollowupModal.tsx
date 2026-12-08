"use client";

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Textarea } from "@heroui/input";

import { AppModal } from "@/components/AppModal";
import { DateField } from "@/components/DateField";
import { LoadingButton } from "@/components/LoadingButton";
import { SelectField } from "@/components/SelectField";
import { useRefreshMoney } from "@/hooks/money";
import { useFieldErrors } from "@/hooks/useFieldErrors";
import { api } from "@/lib/api";
import { FOLLOWUP_RESULTS } from "@/lib/debtors";
import { formatPrice, MAX_DATE, todayIso } from "@/lib/education";
import type { DebtorRow, FollowupResult } from "@/lib/money-types";
import { useSubmit } from "@/lib/submit";
import { notify } from "@/lib/toast";

const PROMISE: FollowupResult = "обещал оплатить";

/** «Отметить звонок»: what came of a contact with a debtor; a promise needs its date. */
export function FollowupModal({ row, onClose }: { row: DebtorRow; onClose: () => void }) {
  const refresh = useRefreshMoney();
  const [result, setResult] = useState<FollowupResult>("дозвонился");
  const [promised, setPromised] = useState("");
  const [note, setNote] = useState("");
  const promise = result === PROMISE;
  const valid = !promise || !!promised;
  const save = useMutation({
    mutationFn: () =>
      api(`/api/v1/payments/debtors/${row.enrollment_id}/followups`, {
        method: "POST",
        body: { result, promised_date: promise ? promised : null, note: note.trim() || null },
      }),
    onSuccess: () => {
      notify("Звонок отмечен");
      void refresh();
      onClose();
    },
  });
  const fe = useFieldErrors(save.error, ["result", "promised_date", "note"]);
  const submit = useSubmit(() => save.mutateAsync(), !valid);

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton color="primary" isDisabled={!valid} isLoading={save.isPending} onPress={() => submit()}>
            Отметить
          </LoadingButton>
        </>
      }
      isOpen
      size="md"
      title="Отметить звонок"
      onClose={onClose}
    >
      <form className="space-y-4" onSubmit={submit}>
        <p className="text-sm text-default-600">
          {row.student_name} · {row.cohort_code} · долг {formatPrice(row.debt)}
        </p>
        <SelectField label="Результат" options={FOLLOWUP_RESULTS.map((r) => ({ key: r, label: r }))} value={result} onChange={(r) => r && setResult(r as FollowupResult)} />
        {promise && (
          <DateField
            isRequired
            label="Обещал оплатить до"
            max={MAX_DATE}
            min={todayIso()}
            value={promised}
            onValueChange={(v) => {
              fe.clear("promised_date");
              setPromised(v);
            }}
            {...fe.hint("promised_date")}
          />
        )}
        <Textarea label="Заметка" maxLength={500} minRows={2} value={note} {...fe.field("note", setNote)} />
        {fe.message && (
          <p className="text-sm text-danger" role="alert">
            {fe.message}
          </p>
        )}
      </form>
    </AppModal>
  );
}
