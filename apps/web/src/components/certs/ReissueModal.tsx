"use client";

import { useState } from "react";
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Input, Textarea } from "@heroui/input";

import { AppModal } from "@/components/AppModal";
import { DateField } from "@/components/DateField";
import { LoadingButton } from "@/components/LoadingButton";
import { ErrorState } from "@/components/QueryState";
import { SelectField } from "@/components/SelectField";
import { Segmented } from "@/components/Segmented";
import { Bone } from "@/components/Skeletons";
import { toastNotReady, useRefreshIssued } from "@/hooks/certs";
import { api } from "@/lib/api";
import { reissueCustom, type CertLang, type CertRow, type ReissueForm } from "@/lib/certs";
import { notify, notifyError } from "@/lib/toast";

const LANGS: { key: CertLang; label: string }[] = [
  { key: "ru", label: "RU" },
  { key: "en", label: "EN" },
  { key: "tg", label: "TJ" },
];

/** «Перевыпустить»: the printed values, the template and the language, all editable. */
export function ReissueModal({ cert, onClose }: { cert: CertRow; onClose: () => void }) {
  const refresh = useRefreshIssued();
  const [template, setTemplate] = useState<string | null>(null);
  const [lang, setLang] = useState<CertLang>(cert.lang);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [comment, setComment] = useState("");

  const templates = useQuery({
    queryKey: ["cert-issue-templates"],
    queryFn: () => api<{ items: { id: string; name: string }[] }>("/api/v1/certificates/bulk/templates"),
  });
  const options = (templates.data?.items ?? []).map((t) => ({ key: t.id, label: t.name }));
  // the certificate's own template may be archived by now: then the first active one
  const chosen = template ?? (options.some((o) => o.key === cert.template_id) ? cert.template_id : (options[0]?.key ?? null));
  const form = useQuery({
    queryKey: ["cert-reissue-form", cert.id, chosen, lang],
    queryFn: () => api<ReissueForm>(`/api/v1/certificates/${cert.id}/reissue-form`, { params: { template_id: chosen!, lang } }),
    enabled: chosen !== null,
    placeholderData: keepPreviousData,
    staleTime: 0,
  });

  const run = useMutation({
    mutationFn: () =>
      api(`/api/v1/certificates/${cert.id}/reissue`, {
        method: "POST",
        body: { comment: comment.trim(), template_id: chosen, lang, custom: reissueCustom(form.data!, edits) },
      }),
    onSuccess: () => {
      void refresh();
      notify("Сертификат перевыпущен");
      onClose();
    },
    // the dialog stays open, so what was typed is not lost
    onError: (e) => {
      void refresh();
      if (!toastNotReady(e)) notifyError(e);
    },
  });

  const error = templates.isError ? templates : form.isError ? form : null;
  const noTemplates = templates.data && options.length === 0;

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton color="primary" isDisabled={!form.data || form.isPlaceholderData || !comment.trim()} isLoading={run.isPending} onPress={() => run.mutate()}>
            Перевыпустить
          </LoadingButton>
        </>
      }
      isOpen
      size="lg"
      title="Перевыпустить сертификат"
      onClose={onClose}
    >
      <div className="space-y-3">
        <p className="text-sm text-default-600">
          Сертификат {cert.number} станет «Заменён», выдастся новый с тем же номером. Поля, которые вы не меняли, берутся из актуальных данных.
        </p>
        <SelectField label="Шаблон" options={options} value={chosen} onChange={setTemplate} />
        <Segmented label="Язык сертификата" options={LANGS} value={lang} onChange={setLang} />
        {noTemplates && <p className="text-sm text-danger">Нет опубликованных шаблонов.</p>}
        {error ? (
          <ErrorState bare onRetry={() => void error.refetch()} retrying={error.isFetching} text="Не удалось загрузить данные сертификата" />
        ) : !form.data && !noTemplates ? (
          <Bone className="h-32 w-full rounded-xl" />
        ) : (
          form.data?.fields.map((f) =>
            f.type === "date" ? (
              <DateField key={f.key} isRequired label={f.label} value={edits[f.key] ?? f.value} onValueChange={(v) => setEdits({ ...edits, [f.key]: v })} />
            ) : (
              <Input key={f.key} label={f.label} maxLength={200} value={edits[f.key] ?? f.value} onValueChange={(v) => setEdits({ ...edits, [f.key]: v })} />
            ),
          )
        )}
        <Textarea isRequired label="Комментарий" maxLength={500} minRows={2} value={comment} onValueChange={setComment} />
      </div>
    </AppModal>
  );
}
