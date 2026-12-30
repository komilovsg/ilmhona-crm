"use client";

import { Textarea } from "@heroui/input";
import { Radio, RadioGroup } from "@heroui/radio";

const REASONS = [
  { key: "duplicate", label: "Дубликат" },
  { key: "stopped", label: "Больше не ходит" },
  { key: "mistake", label: "Добавлен по ошибке" },
  { key: "moved", label: "Перевёлся в другой поток" },
  { key: "other", label: "Другое" },
];

export type Why = { reason: string; note: string };

export const NO_WHY: Why = { reason: "", note: "" };

/** A reason is picked, and «Другое» says what exactly. */
export const whyReady = (w: Why) => !!w.reason && (w.reason !== "other" || !!w.note.trim());

export const whyBody = (w: Why) => ({ reason: w.reason, note: w.note.trim() || undefined });

/** Why the student leaves the cohort: kept in the audit log. */
export function RemoveReason({ value, onChange }: { value: Why; onChange: (why: Why) => void }) {
  return (
    <div className="mt-4 space-y-3">
      <RadioGroup isRequired label="Причина" value={value.reason} onValueChange={(reason) => onChange({ ...value, reason })}>
        {REASONS.map((r) => (
          <Radio key={r.key} value={r.key}>
            {r.label}
          </Radio>
        ))}
      </RadioGroup>
      <Textarea
        isRequired={value.reason === "other"}
        label="Комментарий"
        maxLength={500}
        minRows={2}
        value={value.note}
        onValueChange={(note) => onChange({ ...value, note })}
      />
    </div>
  );
}
