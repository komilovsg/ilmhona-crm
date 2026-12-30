"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@heroui/button";

import { ConfirmModal } from "@/components/ConfirmModal";
import { useRefreshEducation } from "@/hooks/education";
import { api } from "@/lib/api";
import { formatPrice, fullDate, todayIso } from "@/lib/education";
import { notify, notifyError } from "@/lib/toast";
import type { CohortRow } from "@/lib/types";

type Removed = {
  id: string;
  student_id: string;
  student_name: string;
  removed_at: string;
  removed_by_name: string | null;
  reason_label: string;
  note: string | null;
  paid?: string;
};

/** Students removed from the cohort: kept with their payments and marks, back with one press. */
export function RemovedList({ cohort, canRestore }: { cohort: CohortRow; canRestore: boolean }) {
  const refresh = useRefreshEducation();
  const queryClient = useQueryClient();
  const [restoring, setRestoring] = useState<Removed | null>(null);
  const list = useQuery({
    // under «enrollments»: every education refresh refetches it too
    queryKey: ["enrollments", cohort.id, "removed"],
    queryFn: () => api<Removed[]>(`/api/v1/cohorts/${cohort.id}/enrollments/removed`),
  });
  const restore = useMutation({
    mutationFn: (id: string) => api(`/api/v1/enrollments/${id}/restore`, { method: "POST" }),
    onSuccess: () => notify("Студент возвращён в поток"),
    onError: notifyError,
    onSettled: () => {
      setRestoring(null);
      void refresh();
      void queryClient.invalidateQueries({ queryKey: ["cohort-payments", cohort.id] });
    },
  });
  const rows = list.data ?? [];

  if (rows.length === 0) return null;

  return (
    <section className="mt-6">
      <h3 className="mb-2 border-t-2 border-divider px-1 pt-3 text-xs font-medium text-default-500">Удалённые ({rows.length})</h3>
      <ul className="space-y-2">
        {rows.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-content1 px-4 py-3 text-sm text-default-500">
            <div className="min-w-0">
              <Link className="font-medium hover:text-brand-text" href={`/students/${r.student_id}`}>
                {r.student_name}
              </Link>
              <div className="break-words text-xs">
                {fullDate(todayIso(new Date(r.removed_at)))}
                {r.removed_by_name && ` · ${r.removed_by_name}`} · {r.reason_label}
                {r.note && ` («${r.note}»)`}
                {r.paid && Number(r.paid) > 0 && ` · оплачено ${formatPrice(r.paid)}`}
              </div>
            </div>
            {canRestore && (
              <Button aria-label={`Вернуть: ${r.student_name}`} size="sm" variant="flat" onPress={() => setRestoring(r)}>
                Вернуть
              </Button>
            )}
          </li>
        ))}
      </ul>
      {restoring && (
        <ConfirmModal
          confirmLabel="Вернуть"
          isLoading={restore.isPending}
          isOpen
          title="Вернуть студента в поток"
          onClose={() => setRestoring(null)}
          onConfirm={() => restore.mutate(restoring.id)}
        >
          {`${restoring.student_name} снова появится в потоке ${cohort.code} вместе с оплатами, отметками и оценками.`}
        </ConfirmModal>
      )}
    </section>
  );
}
