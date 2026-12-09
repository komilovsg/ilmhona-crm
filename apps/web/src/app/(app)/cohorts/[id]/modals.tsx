"use client";

import { DateField } from "@/components/DateField";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@heroui/button";
import { Input } from "@heroui/input";
import { Spinner } from "@heroui/spinner";

import { AppModal } from "@/components/AppModal";
import { ConflictDialog } from "@/components/ConflictDialog";
import { Segmented } from "@/components/Segmented";
import { SelectField } from "@/components/SelectField";
import { OverCapacityNotice } from "@/components/OverCapacityNotice";
import { PersonStatus } from "@/components/StatusChip";
import { useRefreshEducation, useRooms } from "@/hooks/education";
import { useMe } from "@/hooks/queries";
import { useFieldErrors } from "@/hooks/useFieldErrors";
import { useVersionedSave } from "@/hooks/useVersionedSave";
import { api } from "@/lib/api";
import { overToast, wouldExceed } from "@/lib/capacity";
import { MAX_DATE, MIN_DATE, timeProblem, todayIso } from "@/lib/education";
import { DISCOUNT, discountBody, payerBody, payerOptions, priced, type StudentDiscount } from "@/lib/funding";
import { discountedPrice, studentDiscountText } from "@/lib/payment-month";
import { StudentDiscountModal } from "@/components/StudentDiscountModal";
import { can } from "@/lib/permissions";
import { useSubmit } from "@/lib/submit";
import { notify } from "@/lib/toast";
import type { CohortRow, EnrollmentRow, LessonRow, Paged, StudentRow } from "@/lib/types";
import { LoadingButton } from "@/components/LoadingButton";

/** Add a lesson by hand (no `lesson`) or move one (with `lesson`). A busy room answers 409 with the other cohort's name. */
export function LessonFormModal({
  cohort,
  lesson,
  preset,
  onClose,
}: {
  cohort: CohortRow;
  lesson: LessonRow | null;
  /** a free cell of the room board: the new lesson starts there */
  preset?: { date: string; start: string; end: string; room_id: string };
  onClose: () => void;
}) {
  const refresh = useRefreshEducation();
  const { data: rooms = [] } = useRooms(cohort.branch_id);
  const [date, setDate] = useState(lesson?.date ?? preset?.date ?? "");
  const [start, setStart] = useState(lesson?.start ?? preset?.start ?? cohort.start_time);
  const [end, setEnd] = useState(lesson?.end ?? preset?.end ?? cohort.end_time);
  const [roomId, setRoomId] = useState<string | null>(lesson?.room_id ?? preset?.room_id ?? cohort.room_id);
  // a lesson held in a room archived since keeps it as an option (the select never holds an unknown key)
  const roomOptions = rooms.map((r) => ({ key: r.id, label: r.name }));

  if (lesson?.room_id && !rooms.some((r) => r.id === lesson.room_id))
    roomOptions.unshift({ key: lesson.room_id, label: lesson.room_name });
  const problem = timeProblem(start, end);
  const valid = !!date && !!roomId && !problem && date >= MIN_DATE && date <= MAX_DATE;

  const values = { date, start_time: start, end_time: end, room_id: roomId };
  const done = () => {
    void refresh();
    notify(lesson ? "Урок перенесён" : "Урок добавлен");
    onClose();
  };
  const create = useMutation({
    mutationFn: () => api(`/api/v1/cohorts/${cohort.id}/lessons`, { method: "POST", body: values }),
    onSuccess: done,
  });
  const edit = useVersionedSave({
    record: lesson,
    values,
    toValues: (l) => ({ date: l.date, start_time: l.start, end_time: l.end, room_id: l.room_id as string | null }),
    apply: (v) => {
      setDate(v.date);
      setStart(v.start_time);
      setEnd(v.end_time);
      setRoomId(v.room_id);
    },
    request: (changed, version) => api(`/api/v1/lessons/${lesson?.id}`, { method: "PATCH", body: changed, version }),
    labels: { date: "Дата", start_time: "Начало", end_time: "Конец", room_id: "Аудитория" },
    show: { room_id: (id: string | null) => roomOptions.find((r) => r.key === id)?.label ?? "—" },
    onSaved: done,
  });
  const fe = useFieldErrors(lesson ? edit.failure : create.error, ["date", "start_time", "end_time", "room_id"]);
  const submit = useSubmit(() => (lesson ? edit.save(values) : create.mutateAsync()), !valid);

  return (
    <AppModal
      footer={
        <>
          <Button variant="light" onPress={onClose}>
            Отмена
          </Button>
          <LoadingButton color="primary" isDisabled={!valid} isLoading={create.isPending || edit.pending} onPress={() => submit()}>
            {lesson ? "Перенести" : "Добавить"}
          </LoadingButton>
        </>
      }
      isOpen
      size="md"
      title={lesson ? "Перенести урок" : "Добавить урок"}
      onClose={onClose}
    >
      <form
        className="space-y-4"
        onSubmit={submit}
      >
        <DateField isRequired label="Дата" max={MAX_DATE} min={MIN_DATE} value={date} {...fe.field("date", setDate)} />
        <div className="grid grid-cols-2 gap-3">
          <Input isRequired label="Начало" placeholder=" " type="time" value={start} {...fe.field("start_time", setStart)} />
          <Input isRequired label="Конец" placeholder=" " type="time" value={end} {...fe.field("end_time", setEnd)} />
        </div>
        <SelectField
          isRequired
          label="Аудитория"
          options={roomOptions}
          value={roomId}
          {...fe.hint("room_id")}
          onChange={(v) => {
            fe.clear("room_id");
            setRoomId(v);
          }}
        />
        {problem && (
          <p className="text-sm text-warning-600 dark:text-warning" role="status">
            {problem}
          </p>
        )}
        {fe.message && (
          <p className="text-sm text-danger" role="alert">
            {fe.message}
          </p>
        )}
      </form>
      <ConflictDialog save={edit} />
    </AppModal>
  );
}

type Mode = "existing" | "new";

/** Enrol an existing student (search) or create one and enrol them in one step. */
export function EnrollModal({ cohort, onClose }: { cohort: CohortRow; onClose: () => void }) {
  const refresh = useRefreshEducation();
  const { data: me } = useMe();
  const canSearch = can(me?.permissions, "students", "view");
  const canCreate = can(me?.permissions, "students", "change");
  const [mode, setMode] = useState<Mode>(canSearch ? "existing" : "new");
  const [q, setQ] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [gender, setGender] = useState<string | null>(null);
  const activeDonors = cohort.donors.filter((d) => !d.archived);
  // who pays: the one donor of a donor cohort is the default; a paid or mixed cohort starts with
  // «платит сам» and offers «со скидкой», «бесплатно» (and the donors of a mixed one)
  const [payer, setPayer] = useState<string | null>(
    cohort.funding === "донор" && activeDonors.length === 1 ? activeDonors[0].id : null,
  );
  // «Со скидкой…» is chosen only together with its percent and reason (the small form)
  const [discount, setDiscount] = useState<StudentDiscount | null>(null);
  const [discounting, setDiscounting] = useState(false);
  const payers = payerOptions(cohort.funding, activeDonors, true);
  const funded = { ...payerBody(payer), ...(payer === DISCOUNT ? discountBody(payer, discount) : {}) };
  // a running cohort: the day the student really started (lessons before it take no marks)
  const today = todayIso();
  const running = cohort.start_date < today;
  const [enrolledOn, setEnrolledOn] = useState(today);
  const dated = running && enrolledOn && enrolledOn !== today ? { enrolled_on: enrolledOn } : {};
  const term = q.trim();

  const found = useQuery({
    queryKey: ["students", "pick", term],
    queryFn: () => api<Paged<StudentRow>>("/api/v1/students", { params: { q: term, page_size: "20" } }),
    enabled: mode === "existing" && canSearch && term.length >= 2,
  });

  const enroll = useMutation({
    mutationFn: (body: { student_id: string } | { new_student: { full_name: string; phone: string | null; gender: string | null } }) =>
      api<EnrollmentRow>(`/api/v1/cohorts/${cohort.id}/enrollments`, { method: "POST", body: { ...body, ...funded, ...dated } }),
    onSuccess: (row) => {
      void refresh();
      notify(`Студент зачислен${overToast(row.over_capacity)}`);
      onClose();
    },
  });

  const exceeds = wouldExceed(cohort.fill);
  const newBody = { new_student: { full_name: name, phone: phone.trim() || null, gender } };
  const fe = useFieldErrors(enroll.error, ["full_name", "phone", "gender", "donor_id", "not_paying", "discount_percent", "discount_note", "enrolled_on"]);
  const payerField = (["not_paying", "discount_percent", "discount_note"] as const).find((k) => fe.hint(k).errorMessage) ?? "donor_id";
  const submitNew = useSubmit(() => enroll.mutateAsync(newBody), !name.trim());

  const modes = [
    ...(canSearch ? [{ key: "existing" as const, label: "Найти студента" }] : []),
    ...(canCreate ? [{ key: "new" as const, label: "Новый студент" }] : []),
  ];

  return (
    <AppModal
      footer={
        mode === "new" ? (
          <>
            <Button variant="light" onPress={onClose}>
              Отмена
            </Button>
            <LoadingButton
              color="primary"
              isDisabled={!name.trim()}
              isLoading={enroll.isPending}
              onPress={() => submitNew()}
            >
              {exceeds ? "Создать и зачислить всё равно" : "Создать и зачислить"}
            </LoadingButton>
          </>
        ) : (
          <Button variant="light" onPress={onClose}>
            Закрыть
          </Button>
        )
      }
      isOpen
      size="md"
      title={`Зачислить в ${cohort.code}`}
      onClose={onClose}
    >
      <div className="space-y-4">
        <OverCapacityNotice fill={cohort.fill} />
        {/* a donor cohort with one donor sets it itself: no field to fill */}
        {payers.length > 0 && !(cohort.funding === "донор" && activeDonors.length === 1) && (
          <SelectField
            allLabel={priced(cohort.funding) ? "Платит сам" : undefined}
            isRequired={cohort.funding === "донор"}
            label={cohort.funding === "донор" ? "Донор" : "Кто платит"}
            options={payers}
            value={payer}
            {...fe.hint(payerField)}
            onChange={(v) => {
              fe.clear("donor_id");
              fe.clear("not_paying");
              fe.clear("discount_percent");
              fe.clear("discount_note");
              // the choice lands once the discount form is saved
              if (v === DISCOUNT) setDiscounting(true);
              else setPayer(v);
            }}
          />
        )}
        {payer === DISCOUNT && discount && (
          <p className="-mt-2 flex flex-wrap items-center gap-x-3 text-sm text-default-600">
            {studentDiscountText(discount.percent, discountedPrice(cohort.price_month, discount.percent))}
            <button className="text-brand-text" type="button" onClick={() => setDiscounting(true)}>
              Изменить
            </button>
          </p>
        )}
        {running && (
          <DateField
            isRequired
            description="Уроки до этой даты нельзя отметить"
            label="Дата зачисления"
            max={today}
            min={cohort.start_date}
            value={enrolledOn}
            {...fe.field("enrolled_on", setEnrolledOn)}
          />
        )}
        {modes.length > 1 && <Segmented label="Способ" options={modes} value={mode} onChange={setMode} />}
        {mode === "existing" ? (
          <>
            <Input
              autoFocus
              isClearable
              label="Имя или телефон"
              value={q}
              onClear={() => setQ("")}
              onValueChange={setQ}
            />
            {term.length < 2 ? (
              <p className="text-sm text-default-500">Введите хотя бы 2 символа.</p>
            ) : found.isPending ? (
              <Spinner className="flex justify-center py-4" />
            ) : found.data?.items.length === 0 ? (
              <p className="text-sm text-default-500">Никого не найдено.</p>
            ) : (
              <ul className="divide-y divide-divider rounded-xl border border-divider">
                {found.data?.items.map((s) => (
                  <li key={s.id} className="flex items-center justify-between gap-3 p-3">
                    <div className="min-w-0">
                      <div className="truncate font-medium">{s.full_name}</div>
                      <div className="text-xs text-default-500">{s.phone ?? "без телефона"}</div>
                    </div>
                    <div className="flex items-center gap-2">
                      <PersonStatus status={s.status} />
                      <LoadingButton color="primary" isDisabled={enroll.isPending} isLoading={enroll.isPending} size="sm" onPress={() => enroll.mutate({ student_id: s.id })}>
                        {exceeds ? "Всё равно" : "Зачислить"}
                      </LoadingButton>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          <form
            className="space-y-4"
            onSubmit={submitNew}
          >
            <Input isRequired label="ФИО" value={name} {...fe.field("full_name", setName)} />
            <Input inputMode="tel" label="Телефон" placeholder="+992 90 123 45 67" type="tel" value={phone} {...fe.field("phone", setPhone)} />
            <SelectField
              allLabel="Не указан"
              label="Пол"
              options={[
                { key: "male", label: "Мужской" },
                { key: "female", label: "Женский" },
              ]}
              value={gender}
              {...fe.hint("gender")}
              onChange={(v) => {
                fe.clear("gender");
                setGender(v);
              }}
            />
          </form>
        )}
        {fe.message && (
          <p className="text-sm text-danger" role="alert">
            {fe.message}
          </p>
        )}
      </div>
      {discounting && (
        <StudentDiscountModal
          initial={discount}
          price={cohort.price_month}
          onClose={() => setDiscounting(false)}
          onSave={(d) => {
            setDiscount(d);
            setPayer(DISCOUNT);
            setDiscounting(false);
          }}
        />
      )}
    </AppModal>
  );
}
