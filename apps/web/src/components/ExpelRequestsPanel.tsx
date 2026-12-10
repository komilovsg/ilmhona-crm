"use client";

import { useState } from "react";
import Link from "next/link";
import { Button } from "@heroui/button";
import { Textarea } from "@heroui/input";

import { AppModal } from "./AppModal";
import { LoadingButton } from "./LoadingButton";

import { useExpelDecision, useExpelRequests } from "@/hooks/education";
import { fullDate, formatPrice, todayIso } from "@/lib/education";
import { useSubmit } from "@/lib/submit";
import type { ExpelRequest } from "@/lib/types";

/** What a manager rejects: the student's name only; `version` goes with the request. */
export type RejectTarget = { id: string; version: number; student_name: string };

/** The manager's «Отклонить»: an optional reason the instructor sees in the student's row. */
export function ExpelRejectModal({ target, onClose }: { target: RejectTarget; onClose: () => void }) {
  const { reject } = useExpelDecision();
  const [reason, setReason] = useState("");
  const submit = useSubmit(() =>
    reject.mutateAsync({ id: target.id, version: target.version, reason }).then(
      () => onClose(),
      () => onClose(),
    ),
  );

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton color="primary" isLoading={reject.isPending} onPress={() => submit()}>
            Отклонить
          </LoadingButton>
        </>
      }
      isOpen
      size="md"
      title="Отклонить отчисление"
      onClose={onClose}
    >
      <form className="space-y-3" onSubmit={submit}>
        <p className="text-sm text-default-600">
          {target.student_name} останется в потоке. Инструктор увидит, что отчисление отклонено.
        </p>
        <Textarea label="Причина (необязательно)" maxLength={500} minRows={2} value={reason} onValueChange={setReason} />
      </form>
    </AppModal>
  );
}

function Item({ item, onReject }: { item: ExpelRequest; onReject: (t: RejectTarget) => void }) {
  const { approve } = useExpelDecision();

  return (
    <li className="flex flex-wrap items-center justify-between gap-3 rounded-xl px-3 py-2 hover:bg-default-50">
      <div className="min-w-0">
        <div className="truncate text-sm font-medium">{item.student_name}</div>
        <div className="text-xs text-default-500">
          <Link className="hover:text-brand-text" href={`/cohorts/${item.cohort_id}`}>
            {item.cohort_code}
          </Link>
          {item.instructor_name ? ` · ${item.instructor_name}` : ""} · {fullDate(todayIso(new Date(item.requested_at)))}
          {item.debt !== undefined && (
            <>
              {" · долг "}
              <span className="font-medium text-danger">{formatPrice(item.debt)}</span>
            </>
          )}
        </div>
      </div>
      <div className="flex shrink-0 gap-2">
        <LoadingButton
          aria-label={`Подтвердить отчисление: ${item.student_name}`}
          color="danger"
          isLoading={approve.isPending && approve.variables?.id === item.id}
          size="sm"
          variant="flat"
          onPress={() => approve.mutate({ id: item.id, version: item.version })}
        >
          Подтвердить
        </LoadingButton>
        <Button aria-label={`Отклонить отчисление: ${item.student_name}`} size="sm" variant="light" onPress={() => onReject(item)}>
          Отклонить
        </Button>
      </div>
    </li>
  );
}

/**
 * «Запросы на отчисление»: expels an instructor asked for a student who owes money. A manager
 * confirms (the student leaves the cohort) or rejects. Hidden when nothing waits or the user
 * cannot change cohorts.
 */
export function ExpelRequestsPanel() {
  const requests = useExpelRequests();
  const [rejecting, setRejecting] = useState<RejectTarget | null>(null);

  const items = requests.data;

  if (!items?.length) return null;

  return (
    <section aria-labelledby="expel-requests-title" className="mb-6 rounded-2xl bg-content1 p-4">
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 className="text-lg font-semibold" id="expel-requests-title">
          Запросы на отчисление
        </h2>
        <span className="rounded-full bg-warning/20 px-2.5 py-0.5 text-xs font-medium text-warning-700 dark:text-warning">
          {items.length}
        </span>
      </div>
      <ul>
        {items.map((i) => (
          <Item key={i.id} item={i} onReject={setRejecting} />
        ))}
      </ul>
      {rejecting && <ExpelRejectModal target={rejecting} onClose={() => setRejecting(null)} />}
    </section>
  );
}
