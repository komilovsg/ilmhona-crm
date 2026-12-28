from app.core.errors import NOT_FOUND, VALIDATION_FAILED, errors

ROOM_NAME_TAKEN = errors.define("room_name_taken", 409, "Room name already used in the branch")
COURSE_NAME_TAKEN = errors.define("course_name_taken", 409, "Course name already used")
COURSE_NAME_HAS_DATE = errors.define(
    "course_name_has_date", 422, "A course name holds no date: the cohort shows it"
)
ROOM_IN_USE = errors.define("room_in_use", 409, "Room has cohorts or lessons")
ROOM_ARCHIVED = errors.define("room_archived", 422, "An archived room cannot be chosen")
# params: count (live lessons ahead in the room)
ROOM_HAS_FUTURE_LESSONS = errors.define(
    "room_has_future_lessons", 409, "Room has lessons ahead: move them before archiving"
)
COURSE_IN_USE = errors.define("course_in_use", 409, "Course has cohorts")
COURSE_GLOBAL_ONLY = errors.define(
    "course_global_only", 403, "Courses are shared: only users without a branch change them"
)
COHORT_IN_USE = errors.define("cohort_in_use", 409, "Cohort has enrollments")
STUDENT_IN_USE = errors.define("student_in_use", 409, "Student has enrollments")
ENROLLMENT_NOT_YOURS = errors.define(
    "enrollment_not_yours", 403, "An instructor removes only the enrollments they added"
)
ENROLLMENT_HAS_RECORDS = errors.define(
    "enrollment_has_records",
    409,
    "The enrollment has payments, marks, grades, a job or a status set by a manager",
)
RESTORE_COHORT_CLOSED = errors.define(
    "restore_cohort_closed", 409, "A finished or cancelled cohort takes no removed student back"
)
# params: cohort (code of the cohort that holds the room), date, start, end
ROOM_BUSY = errors.define("room_busy", 409, "Room is busy at that time (#7)")
# params: cohort (code, or «другого филиала» for a cohort the user's branch does not hold), date,
# start, end
INSTRUCTOR_BUSY = errors.define(
    "instructor_busy", 409, "Instructor has another lesson at that time"
)
ALREADY_ENROLLED = errors.define("already_enrolled", 409, "Student is already in the cohort (#4)")
COHORT_CLOSED = errors.define("cohort_closed", 409, "Cohort is finished or cancelled")
LESSON_CANCELLED = errors.define("lesson_cancelled", 409, "Lesson is cancelled")
LESSON_NOT_HELD = errors.define("lesson_not_held", 409, "Lesson is on a later day")
# params: enrolled (the enrollment day as «дд.мм»)
ENROLLED_AFTER_LESSON = errors.define(
    "enrolled_after_lesson", 422, "The student was enrolled after that lesson"
)
ENROLLED_ON_FUTURE = errors.define(
    "enrolled_on_future", 422, "The enrollment day cannot be after today"
)
# params: first_mark (the earliest lesson with a mark before the new day)
ENROLLED_ON_HAS_MARKS = errors.define(
    "enrolled_on_has_marks", 422, "The student has marks before the new enrollment day"
)
COHORT_NOT_ACTIVE = errors.define("cohort_not_active", 409, "Only an active cohort can be finished")
COHORT_NOT_DONE = errors.define("cohort_not_done", 409, "Cohort is not finished")
# params: preview (the fresh numbers and lists)
FINISH_CHANGED = errors.define(
    "finish_changed", 409, "Who graduates changed since the preview was shown"
)
COHORT_NOT_CANCELLED = errors.define("cohort_not_cancelled", 409, "Cohort is not cancelled")
INSTRUCTOR_INVALID = errors.define(
    "instructor_invalid", 422, "Instructor must be an active instructor of the cohort's branch"
)
ROOM_BRANCH_MISMATCH = errors.define("room_branch_mismatch", 422, "Room is in another branch")
STUDENT_BRANCH_MISMATCH = errors.define(
    "student_branch_mismatch", 422, "Student is in another branch than the cohort"
)

errors.on_constraint("grade_score_points_check", VALIDATION_FAILED)
errors.on_constraint("room_branch_name_key", ROOM_NAME_TAKEN)
errors.on_constraint("course_name_key", COURSE_NAME_TAKEN)
errors.on_constraint("lesson_room_no_overlap", ROOM_BUSY)
errors.on_constraint("lesson_instructor_no_overlap", INSTRUCTOR_BUSY)
errors.on_constraint("enrollment_cohort_student_key", ALREADY_ENROLLED)
errors.on_constraint("cohort_room_branch_fkey", ROOM_BRANCH_MISMATCH)
# a mark or grade whose enrollment was removed after the checks (these FKs cascade on delete,
# so only such an insert can break them)
errors.on_constraint("attendance_enrollment_id_fkey", NOT_FOUND)
errors.on_constraint("grade_enrollment_id_fkey", NOT_FOUND)
# Pydantic rejects these first; the database is the last line when something bypasses the API.
for _check in (
    "room_capacity_check",
    "course_price_check",
    "course_duration_check",
    "cohort_dates_order_check",
    "cohort_dates_range_check",
    "cohort_weekdays_check",
    "cohort_time_range_check",
    "cohort_duration_check",
    "cohort_capacity_check",
    "cohort_price_check",
    "lesson_date_check",
    "lesson_same_day_check",
    "lesson_dates_range_check",
    "lesson_time_range_check",
    "lesson_duration_check",
):
    errors.on_constraint(_check, VALIDATION_FAILED)

EXPEL_ALREADY_REQUESTED = errors.define(
    "expel_already_requested", 409, "The expel is already waiting for a manager"
)
EXPEL_NOT_REQUESTED = errors.define(
    "expel_not_requested", 409, "There is no expel request for this student"
)
