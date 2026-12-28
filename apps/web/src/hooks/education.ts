"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useMe } from "./queries";

import { api } from "@/lib/api";
import { notify, notifyError } from "@/lib/toast";
import { can } from "@/lib/permissions";
import type { Course, EducationSummary, ExpelRequest, Room } from "@/lib/types";

export type InstructorOption = { id: string; full_name: string; branch_id: string | null };

/**
 * May the user create / edit in `section`? The instructor role never writes (the API says 403
 * anyway; the controls are hidden so nobody meets the error).
 */
export function useCanChange(section: string): boolean {
  const { data: me } = useMe();

  return !!me && me.role.code !== "instructor" && can(me.permissions, section, "change");
}

/**
 * The instructor role: besides marks and grades it adds new students to its own cohorts and removes
 * the ones it added (no payments, marks or grades yet). The API decides every case.
 */
export function useIsInstructor(): boolean {
  const { data: me } = useMe();

  return me?.role.code === "instructor";
}

/** May move a student's enrollment day: admin and manager (cohorts change), never an instructor. */
export function useCanEnroll(): boolean {
  const canChange = useCanChange("cohorts");

  return !useIsInstructor() && canChange;
}

/** Active rooms (the pickers); `includeArchived` adds the archived ones, listed last. */
export function useRooms(branchId?: string | null, includeArchived = false) {
  return useQuery({
    queryKey: ["rooms", branchId ?? null, includeArchived],
    queryFn: () =>
      api<Room[]>("/api/v1/rooms", {
        params: { branch_id: branchId ?? undefined, include_archived: includeArchived ? "true" : undefined },
      }),
  });
}

export function useCourses() {
  return useQuery({ queryKey: ["courses"], queryFn: () => api<Course[]>("/api/v1/courses") });
}

export function useInstructors(branchId?: string | null) {
  return useQuery({
    queryKey: ["instructors", branchId ?? null],
    queryFn: () =>
      api<InstructorOption[]>("/api/v1/cohorts/instructors", { params: { branch_id: branchId ?? undefined } }),
  });
}

/** «Месяцев к оплате» the API counts from the dates (the hint of the cohort form's empty field). */
export function useAutoMonths(start: string, end: string) {
  return useQuery({
    queryKey: ["cohort-billing-months", start, end],
    enabled: !!start && !!end && start <= end,
    staleTime: Infinity,
    queryFn: () => api<{ months: number }>("/api/v1/cohorts/billing-months", { params: { start_date: start, end_date: end } }),
    select: (d) => d.months,
  });
}

export function useEducationSummary() {
  return useQuery({
    queryKey: ["summary"],
    queryFn: () => api<EducationSummary>("/api/v1/metrics/education"),
  });
}

const EDUCATION_KEYS = [
  "rooms",
  "courses",
  "instructors",
  "summary",
  "schedule",
  "cohorts",
  "cohort",
  "lessons",
  "enrollments",
  "expel-requests",
  "students",
  "student",
  "today",
  "grid",
];

/** Any write may change the lists, the cards and the numbers: refetch all of them. */
export function useRefreshEducation() {
  const queryClient = useQueryClient();

  return () =>
    queryClient.invalidateQueries({
      predicate: (q) => EDUCATION_KEYS.includes(String(q.queryKey[0])),
    });
}

/** Expels that instructors asked for and a manager has not answered yet (cohorts change only). */
export function useExpelRequests() {
  const allowed = useCanChange("cohorts");

  return useQuery({
    queryKey: ["expel-requests"],
    queryFn: () => api<ExpelRequest[]>("/api/v1/enrollments/expel-requests"),
    enabled: allowed,
  });
}

/** A manager's answer to an expel request: approve, or reject with an optional reason. */
export function useExpelDecision() {
  const refresh = useRefreshEducation();
  const done = (text: string) => () => {
    void refresh();
    notify(text);
  };
  const failed = (e: unknown) => {
    void refresh(); // a 409 means it was answered meanwhile: show what is there now
    notifyError(e);
  };
  const approve = useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      api(`/api/v1/enrollments/${id}/expel-request/approve`, { method: "POST", version }),
    onSuccess: done("Студент отчислен"),
    onError: failed,
  });
  const reject = useMutation({
    mutationFn: ({ id, version, reason }: { id: string; version: number; reason: string }) =>
      api(`/api/v1/enrollments/${id}/expel-request/reject`, {
        method: "POST",
        body: { reason: reason.trim() || null },
        version,
      }),
    onSuccess: done("Отчисление отклонено"),
    onError: failed,
  });

  return { approve, reject };
}
